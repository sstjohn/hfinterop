# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""staged-sample/1 pipe for one sample-clocked hfkernel running PACTOR-1.

usage: staged.py <hfkernel> <call> <remote>

The kernel advances in 64-sample native fragments, FRAGMENT bus samples at
48 kHz. Its TX for a fragment is fixed once the previous fragment's RX is in,
so every barrier names the next fragment edge and TX is read one fragment
ahead. A host command reaches the kernel at the first fragment edge at or after
its stamp; a SEND stamped between edges stays reserved until then.

PACTOR-STATE, FLOWJSON and ADMISSIONS follow the Shrike pipe, so the shared
runners drive either implementation through one PACTOR endpoint. hfkernel
reports no queue depths; the flow ledger is kept from what it does report: every
SEND is taken whole into its transmit queue, each packet's monitor line names
the characters framed, and DATA_SEND names the characters acknowledged.
"""
import json
import math
from pathlib import Path
import re
import struct
import sys
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from single_impl.audio import Convert, pcm16
from hf.hfapp import Kernel, NAMES, ERRORS, FRAGMENT as NATIVE_FRAGMENT

RATIO = 6
FRAGMENT = NATIVE_FRAGMENT * RATIO
NATIVE_US = 125
MAX_REQUEST = 2 * 65536 + 256
MAX_INTERVAL = 48000
# Bit 1 on 1400 Hz and bit 0 on 1600 Hz, the PACTOR-1 tone pair and sense the
# hfmodem implementation keys. hfkernel's SET_FSKPAR takes (bit 0, bit 1).
TONES = (1600, 1400)
# Full-scale sine to the 0.12 RMS level every staged kit keys at.
GAIN = .12 * math.sqrt(2) * 32768 / 32767
CALLER_CONNECT, ANSWERER_CONNECT, DISCONNECT = 550, 551, 552
ISS, IRS = 555, 556
DATA_SEND, DATA_RECEIVE, DATA_MONITOR = 3, 4, 5
# hfkernel's KBDBUFSZ ring keeps one slot free and drops input when full.
QUEUE = 1023
FRAMED = re.compile(r'PACTOR: TX: C:\d (?:BRK )?DATA: "(.*)"\n\Z', re.S)
SETTING_IDENTITY = 'hf-p1-sampleclock-v1'


class PipeOwner:
    def __init__(self, binary, call, remote, workdir='.', kernel=None):
        self.call, self.remote = call, remote
        workdir = Path(workdir)
        self.kernel = kernel or Kernel(binary, workdir/'hfapp', open(workdir/'hfkernel.log', 'wb'))
        k = self.kernel
        k.set_pactor(remote, call, txdelay_ms=0)
        k.pactor_standby()
        # Starting a mode resets the tones; set them, then restart standby so
        # its receive requests are made with them.
        k.set_fsk(*TONES)
        k.pactor_standby()
        self.down, self.up = Convert(), Convert()
        self.rx = np.zeros(0, dtype=np.int16)
        self.sample = self.pulled = 0
        self.completed = 0
        self.tx = self.up.up(np.zeros(NATIVE_FRAGMENT)) * GAIN
        self.keyed, self.burst = False, None
        self.seen = len(k.events)
        self.initiated = self.connected = self.disconnected = False
        self.phase = -1
        self.state, self.reported, self.holding = 'LISTENING', None, False
        self.closing = self.goodbye_acked = False
        # The calling kernel queues "1<call>\r" ahead of host data at call start.
        self.ident = self.admitted = self.confirmed = self.framed = 0
        self.admissions, self.deferred, self.reserved = [], [], 0

    def edge(self):
        return (self.sample // FRAGMENT + 1) * FRAGMENT

    def announce(self, at):
        keyed, after, pcm = self.kernel.ahead
        self.tx = self.up.up(pcm / 32768) * GAIN
        events = []
        if keyed and not self.keyed:
            start = at + RATIO * -(-max(after, 0) // NATIVE_US)
            self.burst = dict(key=at, start=start)
            events.append('HFTX-KEY ' + json.dumps(self.burst, sort_keys=True))
        if self.keyed and not keyed:
            self.burst['unkey'] = at
            events.append('TX-COMPLETE ' + json.dumps(self.burst, sort_keys=True))
            self.burst = None
        self.keyed = keyed
        return events

    def drain(self):
        events = [self.report()]
        for native, kind, err, payload in self.kernel.events[self.seen:]:
            name = NAMES.get(kind, str(kind))
            if kind == DATA_RECEIVE:
                events.append('DATA:' + payload.hex())
                continue
            events.append('HF-EVENT ' + json.dumps(dict(sample=native * RATIO, type=name,
                                                         err=ERRORS.get(err, err),
                                                         text=payload.decode('latin-1')), sort_keys=True))
            self.account(kind, payload)
            if kind in (CALLER_CONNECT, ANSWERER_CONNECT) and err == 0 and not self.connected:
                self.state, self.holding = 'CONNECTED', kind == CALLER_CONNECT
                # The answering kernel reports no caller identity; calls are the configured fixture.
                caller, callee = (self.call, self.remote) if kind == CALLER_CONNECT else (self.remote, self.call)
                events.append(self.report())
                events.append(f'CONNECTED {caller} {callee} 500')
                self.connected = True
            elif kind in (ISS, IRS):
                self.holding = kind == ISS
            elif kind == DISCONNECT and self.state != 'LISTENING':
                # Only a QRT this station sent while holding the link ends in an acknowledged close.
                self.goodbye_acked = self.closing and self.holding and err == 0
                self.state = 'LISTENING'
                events.append(self.report())
                if self.connected and not self.disconnected:
                    events.append('DISCONNECTED')
                    self.disconnected = True
        self.seen = len(self.kernel.events)
        return events

    def account(self, kind, payload):
        if kind == DATA_SEND:
            ident = min(self.ident, len(payload))
            self.ident -= ident
            self.confirmed += len(payload) - ident
            self.framed = 0
            if self.confirmed > self.admitted:
                raise ValueError('hfkernel acknowledged bytes never admitted')
        elif kind == DATA_MONITOR and (m := FRAMED.match(payload.decode('latin-1'))):
            self.framed = len(m[1])

    def report(self):
        state = dict(state=self.state, protocol='PACTOR-1', goodbye_acked=self.goodbye_acked,
                     goodbye_unplaceable=False, setting_identity=SETTING_IDENTITY)
        if state == self.reported:
            return None
        self.reported = state
        return 'PACTOR-STATE ' + json.dumps(state, sort_keys=True)

    def flow(self):
        unconfirmed = self.admitted - self.confirmed
        arq = min(unconfirmed, max(0, self.framed - self.ident))
        stored = self.ident + unconfirmed + self.reserved
        return dict(sample=self.sample, host_pending=unconfirmed - arq + self.reserved, native_arq=arq,
                    native_free=QUEUE - stored, admitted=self.admitted, encoded_storage=2 * stored,
                    host_reserved=self.reserved, confirmed=self.confirmed)

    def receive(self, bus):
        events = []
        if not len(bus):
            return events
        rx, clipped = pcm16(self.down.down(bus))
        if clipped:
            raise ValueError('hfkernel RX clips')
        self.rx = np.concatenate([self.rx, rx])
        self.sample += len(bus)
        # Decimation emits at the first bus sample of each group; L1 must still
        # wait for the fragment's end before publishing its next TX fragment.
        while self.completed + FRAGMENT <= self.sample:
            if len(self.rx) < NATIVE_FRAGMENT:
                raise ValueError('incomplete native fragment at its bus edge')
            fragment, self.rx = self.rx[:NATIVE_FRAGMENT], self.rx[NATIVE_FRAGMENT:]
            self.kernel.step(fragment)
            self.completed += FRAGMENT
            events.extend(self.drain())
            events.extend(self.announce(self.completed))
        return events

    def admit(self, sequence, command, args):
        if command == 'SEND' and len(args) == 1:
            data = bytes.fromhex(args[0])
            # A call start empties the transmit queue; earlier input would vanish.
            if not self.connected:
                raise ValueError('hf takes data only on a connected link')
            if len(data) > self.flow()['native_free']:
                raise ValueError('offer exceeds native free capacity')
            args = [data]
        elif command not in ('CONNECT', 'OVER', 'BREAKIN', 'DISCONNECT') or args:
            raise ValueError('unsupported core-session command')
        if self.sample % FRAGMENT:
            self.reserved += len(args[0]) if args else 0
            self.deferred.append((sequence, command, args))
            return []
        return self.flush() + self.host(sequence, command, args)

    def flush(self):
        events, (deferred, self.deferred) = [], (self.deferred, [])
        for sequence, command, args in deferred:
            self.reserved -= len(args[0]) if args else 0
            events += self.host(sequence, command, args)
        return events

    def host(self, sequence, command, args):
        k = self.kernel
        if command == 'CONNECT':
            self.initiated = True
            self.state = 'CONNECTING'
            self.ident = len(self.call) + 2
            k.pactor_arq()
        elif command == 'SEND':
            k.transmit(args[0])
            self.admitted += len(args[0])
            self.admissions.append(dict(sample=self.sample, bytes=len(args[0]), sequence=sequence))
        elif command == 'OVER':
            k.irs()
        elif command == 'BREAKIN':
            k.iss()
        else:
            self.closing = True
            k.qrt()
        # An empty STEP returns once the kernel has run the command and
        # published what it answered.
        k.step(np.zeros(0, dtype=np.int16))
        return self.drain()

    def request(self, line, stream):
        fields = line.split()
        if not fields:
            raise ValueError('empty request')
        events, pcm = [], b''
        if fields[0] == 'STAGE' and len(fields) == 4:
            sample, stage, count = int(fields[1]), fields[2], int(fields[3])
            order = ('COMPLETE', 'TX-COMPLETE', 'RX', 'HOST', 'TIMERS')
            if stage not in order or not 0 <= count <= MAX_INTERVAL or (stage != 'RX' and count):
                raise ValueError('invalid stage')
            rank = order.index(stage)
            if stage == 'COMPLETE':
                if sample != self.pulled:
                    raise ValueError('COMPLETE must follow consumed interval')
            elif rank < self.phase:
                raise ValueError('out-of-order admission')
            self.phase = rank
            if stage == 'RX':
                bus = np.frombuffer(read_exact(stream, count * 8), '<f8')
                if sample != self.sample + count:
                    raise ValueError('RX does not end at the stage sample')
                events.extend(self.receive(bus))
            elif stage in ('HOST', 'TIMERS') and not sample % FRAGMENT:
                events.extend(self.flush())
            events.append(f'STAGE-ACK {sample} {stage}')
        elif fields[0] == 'HOST' and len(fields) >= 4:
            sample, sequence, command, args = int(fields[1]), int(fields[2]), fields[3], fields[4:]
            if sample != self.sample or not 2 <= self.phase <= 3:
                raise ValueError('HOST outside admission boundary')
            self.phase = 3
            events.extend(self.admit(sequence, command, args))
            events.append(f'HOST-ACK {sample} {sequence}')
        elif fields[0] == 'BARRIER' and len(fields) == 2:
            sample = int(fields[1])
            if self.phase < 4 or sample != self.sample:
                raise ValueError('barrier before stage completion')
            self.phase = 5
            events.append(f'BARRIER-ACK {sample} {self.edge()}')
        elif fields[0] in ('FLOWJSON', 'ADMISSIONS') and len(fields) == 2:
            if int(fields[1]) != self.sample:
                raise ValueError('stale observation coordinate')
            if fields[0] == 'FLOWJSON':
                events.append('FLOWJSON ' + json.dumps(self.flow(), sort_keys=True))
            else:
                events.append('ADMISSIONS ' + json.dumps(self.admissions, sort_keys=True))
                self.admissions = []
        elif fields[0] == 'TX' and len(fields) == 3:
            sample, count = int(fields[1]), int(fields[2])
            if (sample != self.pulled or sample != self.sample or self.phase != 5 or
                    not 0 < count <= self.edge() - sample):
                raise ValueError('TX must read within the fragment already fixed')
            offset = sample % FRAGMENT
            pcm = np.ascontiguousarray(self.tx[offset:offset + count], '<f8').tobytes()
            self.pulled += count
        else:
            raise ValueError('unknown request')
        events = [e for e in events if e]
        return ('\n'.join(events) + ('\n' if events else '')).encode(), pcm

    def close(self):
        return self.kernel.close()


def read_exact(stream, count):
    data = bytearray()
    while len(data) < count:
        part = stream.read(count - len(data))
        if not part:
            raise EOFError('truncated PCM input')
        data.extend(part)
    return data


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 3:
        raise SystemExit(__doc__)
    output = sys.stdout.buffer
    sys.stdout = sys.stderr
    owner = PipeOwner(*argv)
    line = b'<stdin>'
    try:
        while line := sys.stdin.buffer.readline(MAX_REQUEST + 1):
            if len(line) > MAX_REQUEST or not line.endswith(b'\n'):
                raise ValueError('invalid request framing')
            events, pcm = owner.request(line.decode('ascii').strip(), sys.stdin.buffer)
            output.write(struct.pack('<I', len(events)) + events + pcm)
            output.flush()
    except BaseException as exc:
        print(f'hf adapter failed at {line[:160]!r}: {type(exc).__name__}: {exc}', file=sys.stderr, flush=True)
        raise
    finally:
        owner.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
