# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Adapt SPEEDBIRD's unchanged station, TNC and VARA host server for offline tests.

Run in the kit environment: python -I -B adapter.py MODEM_SRC station BW CALL REGISTERED.
The host server binds two system-selected loopback ports.
This adapter is their only client.
Every command, status line and data byte crosses SPEEDBIRD's host server and parser.

stdin contains one request line followed by binary f64le PCM for STEP:
  STEP n         Process n samples and return n samples.
                 n is a multiple of 480 and is at most 4800.
  HOST text      Send "text\\r" on the command port.
  DATA hex       Send bytes on the data port.
stdout returns a u32le byte length and UTF-8 events ("CMD:line" or "DATA:hex").
STEP replies append PCM.
stderr contains SPEEDBIRD's log, including engine traces, timed by the sample clock.
"""
from pathlib import Path
import socket
import struct
import sys
import time

import numpy as np

# The isolated native interpreter imports only this adapter's shared accounting.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from throughput_workload import NativeCredit

BLOCK = 480
SEED = 20261025
SETTLE = 30


def fail(what):
    print(f'kestrel-speedbird-adapter: {what}', file=sys.stderr, flush=True)
    raise SystemExit(2)


def settle(ready, what):
    """Wait for host threads to deliver adapter writes before advancing sample time."""
    end = time.monotonic() + SETTLE
    while not ready():
        if time.monotonic() > end:
            fail(what)
        time.sleep(.0002)


def native_flow(station):
    """Native aggregate includes the station's pre-connect pending bytes.

    The native queue is growable after connection. Limit our admission allowance
    to 64 KiB while retaining its own ARQ prefix/retransmission bookkeeping.
    """
    tx = station.session.tx
    total = station.buffered()
    arq = min(len(tx.buf), max(sum(tx.inflight), tx.resend or 0))
    if not hasattr(station, '_native_credit'):
        station._native_credit = NativeCredit()
    credit = station._native_credit.observe(dict(host_pending=total-arq,
        native_arq=arq, admitted=station.admitted))
    encoded = sum(b.samples.nbytes for b in station.txs.bursts)
    return credit['host_pending'], credit['native_arq'], max(0, 65536-total), encoded


def main(argv):
    if len(argv) != 6 or argv[2] != 'station' or argv[5] not in ('true', 'false'):
        fail('usage: MODEM_SRC station BW CALL REGISTERED(true|false)')
    sys.path.insert(0, argv[1])
    from speedbird_python.arq.session import Config
    from speedbird_python.hostserver import Host
    from speedbird_python.station import Options
    from speedbird_python.station.hf import Station, parse_bandwidth
    from speedbird_python.tnc import Tnc

    from speedbird_python.arq.session import State
    from speedbird_python.station.hf import _busy
    from speedbird_python.station.reports import Ptt
    from speedbird_python.tnc import Response, registered, ALIVE_EVERY

    class StagedStation(Station):
        """Split the pinned native process order; keep native DSP and ARQ calls."""
        def __init__(self, *args):
            super().__init__(*args)
            self.muted = np.empty(0)
            self.completed = []
            self.admitted = 0

        def send(self, data):
            before = self.buffered()
            assert len(data) <= native_flow(self)[2], 'native storage allowance exceeded'
            super().send(data)
            accepted = self.buffered()-before
            assert accepted == len(data), 'native admission differs'
            self.admitted += accepted

        def pull(self, n):
            out, self.muted = self.txs.run(self._now, n, np.ones(n), self.reports,
                                         lambda *event: self.completed.append(event))
            assert all(end == self._now+n for _, _, end in self.completed)
            return out

        def stage(self, name, at, inp):
            if name == 'COMPLETE':
                self._now = at
            elif name == 'TX-COMPLETE':
                for event in self.completed:
                    self._burst_done(*event)
                self.completed.clear()
                u = self.txs.unkey
                if u is not None and u.at <= at:
                    self.txs.unkey = None
                    self.txs._ptt = False
                    self.reports.insert(u.ready, Ptt(False))
            elif name == 'RX':
                assert len(inp) == len(self.muted)
                fed = inp*self.muted
                self.muted = np.empty(0)
                self.busy_det.set_bw(self.session.bandwidth())
                forced = self.txs.ptt() or not self.txs.is_empty() or self.session.state() != State.Listen
                for event in self.busy_det.feed(inp, forced): self.reports.append(_busy(event))
                for event in self.rx.feed(fed): self._on_event(event)
                for event in self.un.rx.feed(fed): self._on_unproto_event(event)
            elif name == 'TIMERS':
                due = self.session.next_deadline()
                if due is not None and due <= at: self.session.poll(at)
                self.drain()
                self._poll_unproto()
            else:
                fail('unknown stage')

        def next_event(self):
            due = [self.session.next_deadline()]
            tx = self.txs
            if tx.unkey is not None: due.append(tx.unkey.at)
            if tx.bursts:
                b = tx.bursts[0]
                due.append(b.earliest if b.pos == 0 and b.earliest > self._now else self._now+len(b.samples)-b.pos)
            return min((d for d in due if d is not None and d > self._now), default=None)

    class Counted(Host):
        """Count the bytes that the TNC sends to each port.
        Read each complete reply before returning it."""
        def __init__(self, *args):
            self.sent = {'cmd': 0, 'data': 0}
            super().__init__(*args)

        def _send(self, port, b):
            with self._lock:
                attached = self._clients[port] is not None
            if attached:
                self.sent[port] += len(b)
            super()._send(port, b)

    bw = parse_bandwidth(argv[3])
    if bw is None:
        fail('bandwidth must be 500, 2300 or 2750')
    cfg = Config.new(bw, argv[4])
    cfg.seed = SEED
    cfg.host.registered = argv[5] == 'true'
    host = Counted.bind('127.0.0.1', 0)
    station = StagedStation(cfg, Options())
    tnc = Tnc(station, host)
    tnc.set_echo(True)

    def inputs():
        with host.input.mutex:
            return list(host.input.queue)

    clients = {}
    for port, address in (('cmd', host.cmd_addr), ('data', host.data_addr)):
        clients[port] = socket.create_connection(address[:2], timeout=SETTLE)
        settle(lambda: len(inputs()) == len(clients), 'host server did not accept the adapter')
    tnc.service()
    got = {'cmd': 0, 'data': 0}
    line = bytearray()

    def drain():
        events = []
        for port, client in clients.items():
            while got[port] < host.sent[port]:
                chunk = client.recv(65536)
                if not chunk:
                    fail(f'{port} port closed')
                got[port] += len(chunk)
                if port == 'data':
                    events.append(f'DATA:{chunk.hex()}')
                    continue
                for b in chunk:
                    if b == 0x0D:
                        events.append('CMD:' + line.decode('utf-8', 'replace'))
                        line.clear()
                    elif b != 0x0A:
                        line.append(b)
        return ''.join(event + '\n' for event in events).encode()

    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    while request := stdin.readline():
        if not request.endswith(b'\n'):
            fail('truncated request')
        verb, _, rest = request[:-1].decode().partition(' ')
        pcm, ack = b'', ''
        if verb == 'HOST' and rest.split(' ', 1)[0].isdigit():
            at, sequence, verb, rest = rest.split(' ', 3)
            assert station._now == int(at)
            ack = f'HOST-ACK {at} {sequence}\n'
        if verb == 'FLOW':
            assert int(rest) == station._now, 'stale flow request'
            pending, arq, free, encoded = native_flow(station)
            ack = f'FLOW {station._now} {pending} {arq} {free} {station.admitted} {encoded}\n'
        elif verb == 'STAGE':
            at, stage, count = rest.split()
            at, count = int(at), int(count)
            assert 0 <= count <= BLOCK
            blob = stdin.read(count*8)
            if len(blob) != count*8: fail('short PCM')
            station.stage(stage, at, np.frombuffer(blob, '<f8'))
            if stage == 'TIMERS':
                if at >= tnc.alive_at:
                    tnc.alive_at += ALIVE_EVERY
                    tnc.say(Response.i_am_alive())
                if tnc.registered_at is not None and at >= tnc.registered_at:
                    tnc.registered_at = None
                    tnc.say(registered(station.config()))
                    tnc.say(Response.encryption_disabled())
                if station.busy() != tnc.busy: tnc.report_busy(station.busy())
                tnc.limit_tune(at)
                if tnc.restart_at is not None and at >= tnc.restart_at:
                    tnc.restart_at = None
                    if tnc.restartable(): tnc.restart = True
            tnc.flush()
            ack = f'STAGE-ACK {at} {stage}\n'
        elif verb == 'BARRIER':
            due = [station.next_event(), tnc.alive_at, tnc.registered_at, tnc.restart_at]
            if tnc.tune is not None: due.append(tnc.tune[1])
            next_at = min((d for d in due if d is not None and d > station._now), default='none')
            ack = f'BARRIER-ACK {rest} {next_at}\n'
        elif verb == 'TX':
            at, count = map(int, rest.split())
            assert at == station._now and 0 < count <= BLOCK
            pcm = station.pull(count).astype('<f8').tobytes()
            tnc.flush()
        elif verb == 'STEP':
            n = int(rest)
            if not 0 < n <= 10 * BLOCK or n % BLOCK:
                fail('STEP takes a multiple of 480 samples, at most 4800')
            blob = stdin.read(8 * n)
            if len(blob) != 8 * n:
                fail('short PCM')
            heard, out = np.frombuffer(blob, '<f8'), np.zeros(n)
            for i in range(0, n, BLOCK):
                tnc.process(heard[i:i + BLOCK], out[i:i + BLOCK])
            pcm = out.astype('<f8').tobytes()
        elif verb == 'HOST':
            clients['cmd'].sendall(rest.encode() + b'\r')
            settle(lambda: inputs(), 'host server did not take the command')
            tnc.service()
        elif verb == 'DATA':
            blob = bytes.fromhex(rest)
            clients['data'].sendall(blob)
            settle(lambda: sum(len(i.value) for i in inputs() if i.kind == 'Data') >= len(blob),
                   'host server did not take the data')
            tnc.service()
        else:
            fail('unknown request')
        # Admission is complete only after every parsed fragment is serviced.
        while inputs(): tnc.service()
        native_flow(station)
        events = ack.encode()+drain()
        stdout.write(struct.pack('<I', len(events)) + events + pcm)
        stdout.flush()
    host.close()


if __name__ == '__main__':
    main(sys.argv)
