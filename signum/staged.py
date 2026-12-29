# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""One-sample FIFO cadence, upstream 24-sample service cadence, JHOST4 admission."""
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from signum.audio import Convert, Keying, RATIO
from signum.host import frame, response
from hf.staged import read_exact

PERIOD = 120
MAX_REQUEST = 2 * 65536 + 256
EMPTY_PCM = np.empty(0, dtype='<f8')
EMPTY_PCM.setflags(write=False)


class Native:
    def __init__(self, binary, call, level):
        env = os.environ | {'SIGNUM_COMPUTE_THREADS': '0', 'SIGNUM_WORKER_PRIO': '0'}
        self.process = subprocess.Popen([binary, call, str(level)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=sys.stderr, env=env, bufsize=0)

    def request(self, text):
        self.process.stdin.write(text.encode('ascii') + b'\n')
        count, = struct.unpack('<I', read_exact(self.process.stdout, 4))
        if count > 1048576:
            raise ValueError('oversized native reply')
        return json.loads(read_exact(self.process.stdout, count))

    def close(self):
        self.process.stdin.close()
        try:
            code = self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise RuntimeError('native seam did not exit on EOF')
        finally:
            self.process.stdout.close()
        if code:
            raise RuntimeError(f'native seam exited {code}')


def link_mode(state):
    if not state['level']:
        return None
    return 'GQTor' if state.get('gqtor') else f'PACTOR-{state["level"]}'


def gqtor_peers(env):
    """Where Signum remembers GQTor stations; a remembered peer is called on GQTor directly, with no P3 phase."""
    for key, tail in (('SIGNUM_KEY_DIR', ''), ('XDG_CONFIG_HOME', 'signum'), ('HOME', '.config/signum')):
        if env.get(key):
            return Path(env[key], tail, 'gqtor-peers')
    return None


class PipeOwner:
    def __init__(self, binary, protocol, call, remote, *, native=None, capture_directory=None):
        from signum.paths import setting
        self.cfg = setting(protocol)
        self.call, self.remote = call, remote
        if protocol == 'gqtor' and (peers := gqtor_peers(os.environ)) and peers.exists():
            raise ValueError(f'{peers} would make the call a direct GQTor call; each station starts without it')
        self.native = native or Native(binary, call, self.cfg['level'])
        self.down, self.up, self.key = Convert(), Convert(), Keying()
        self.sample = self.pulled = self.generated = self.sequence = self.toggle = 0
        self.phase = -1
        self.tx = np.zeros(RATIO)
        self.rx = []
        self.last_rx = 0
        self.prepared = -1
        self.deferred, self.admissions = [], []
        self.reserved = 0
        self.flow_enabled = False
        self.events, self.reported = [], None
        self.connected = self.disconnected = self.initiated = False
        self.native_rx = self.native_tx = None
        self.native.request('H ' + b'JHOST4\r'.hex())
        for command in self.cfg['native_commands'][1:]:
            code, _ = self.exchange(command.encode())
            if code != 0:
                raise ValueError('native refused initial host setting')
        settings = self.native.request('Q')
        if (settings.get('mode'), settings.get('listen'), settings.get('mylevel')) != (0, 0, self.cfg['level']):
            raise ValueError('native setting readback differs')
        self.events.append('SIGNUM-SETTINGS ' + json.dumps(settings, sort_keys=True))
        if native is None or capture_directory is not None:
            capture = Path(capture_directory or '.')
            self.native_rx = (capture / 'native-rx.s16le').open('xb')
            try:
                self.native_tx = (capture / 'native-tx.s16le').open('xb')
            except BaseException:
                self.native_rx.close()
                raise


    def exchange(self, payload, *, command=True):
        request = frame(4, command, self.toggle, payload)
        self.toggle ^= 1
        raw = bytes.fromhex(self.native.request('H ' + request.hex())['host'])
        channel, code, data = response(raw)
        # Empty queue polls carry no protocol information; retain every other wire exchange.
        if payload != b'G' or code != 0:
            self.events.append('SIGNUM-HOST ' + json.dumps(dict(tx=request.hex(), rx=raw.hex()), sort_keys=True))
        if channel != 4:
            raise ValueError('native replied on another host channel')
        if code == 2:
            self.events.append('HOST-REJECTED ' + data.hex())
        return code, data

    def service(self):
        state = self.native.request('S')
        # The native state is an observation; no inferred ACK or negotiated mode is supplied.
        if state != self.reported:
            self.events.append('SIGNUM-STATE ' + json.dumps(state, sort_keys=True))
            self.events.append('PACTOR-STATE ' + json.dumps(dict(
                state=('LISTENING', 'CONNECTING', 'CONNECTED')[state['state']],
                protocol=link_mode(state),
                speed=state['speed'], sending=state['sending'], goodbye_acked=None), sort_keys=True))
            self.reported = state
        for _ in range(4096):
            code, data = self.exchange(b'G')
            if code == 0:
                break
            if code == 7:
                self.events.append('DATA:' + data.hex())
            elif code == 3:
                if b' CONNECTED to ' in data and not self.connected:
                    self.connected = True
                    caller, answerer = (self.call, self.remote) if self.initiated else (self.remote, self.call)
                    self.events.append(f'CONNECTED {caller} {answerer} {self.cfg["bandwidth_hz"]}')
                elif b' DISCONNECTED fm ' in data and not self.disconnected:
                    self.disconnected = True
                    self.events.append('DISCONNECTED')
            elif code == 2:
                raise ValueError('native queue poll rejected')
        else:
            raise ValueError('native host queue did not drain')

    def host(self, sequence, command, args):
        if command == 'SEND':
            data = bytes.fromhex(args[0])
            before = self.native.request('F')['admitted'] if self.flow_enabled else None
            for i in range(0, len(data), 256):
                code, _ = self.exchange(data[i:i + 256], command=False)
                if code == 0:
                    self.admissions.append(dict(sample=self.sample, sequence=sequence,
                                                bytes=len(data[i:i + 256])))
            if self.flow_enabled:
                after = self.native.request('F')['admitted']
                if after - before != len(data):
                    raise ValueError('native JHOST4 admission differs from host offer')
        else:
            commands = dict(CONNECT=b'C ' + self.remote.encode(), OVER=b'%O', BREAKIN=b'%I', DISCONNECT=b'D')
            self.exchange(commands[command])
            if command == 'CONNECT':
                self.initiated = True

    def flush(self):
        if not self.sample % PERIOD:
            queued, self.deferred = self.deferred, []
            for item in queued:
                if item[1] == 'SEND':
                    self.reserved -= len(bytes.fromhex(item[2][0]))
                self.host(*item)

    def flow(self):
        self.flow_enabled = True
        state = self.native.request('F')
        pending = state['host_pending'] + self.reserved
        free = state['native_free'] - self.reserved
        encoded = state['encoded_storage'] + 2 * self.reserved + self.tx.nbytes
        encoded += self.down.state.nbytes + self.up.state.nbytes + 2 * len(self.rx)
        if min(pending, free, state['native_arq']) < 0 or encoded > 67108864:
            raise ValueError('native flow storage bound exceeded')
        return state | dict(sample=self.sample, host_pending=pending,
                            native_free=free, host_reserved=self.reserved, encoded_storage=encoded)

    def receive(self, bus):
        values = self.down.down(bus)
        if len(values) > 1:
            raise ValueError('native RX cadence differs')
        # The scheduler supplies at most five bus samples, hence at most one
        # native value. Python round and np.rint both round binary64 ties to even.
        if len(values):
            value = float(values[0]) * 32768
            if not math.isfinite(value):
                raise ValueError('nonfinite PCM')
            value = round(value)
            if not -32768 <= value <= 32767:
                raise ValueError('signum RX clips')
            self.rx.append(value)
        self.sample += len(bus)
        if len(bus) and not self.sample % RATIO:
            if len(self.rx) != 1:
                raise ValueError('native RX cadence differs')
            value = self.rx.pop()
            self.last_rx = 0 if self.key.keyed else value
            if self.native_rx:
                self.native_rx.write(struct.pack('<h', self.last_rx))
            if not self.sample % PERIOD:
                self.service()

    def prepare(self):
        if self.sample % RATIO or self.prepared == self.sample:
            return
        value = self.native.request(f'T {self.last_rx}')['tx']
        self.generated += 1
        keyed = self.key.keyed
        self.key.tick(value)
        if self.key.keyed != keyed:
            self.events.append('SIGNUM-KEY ' + json.dumps(dict(sample=self.sample, keyed=self.key.keyed)))
        if self.native_tx:
            self.native_tx.write(struct.pack('<h', value))
        self.tx = self.up.up((value / 32768.,))
        self.prepared = self.sample

    def dispatch(self, line, samples=None, *, stream=None):
        fields, pcm = line.split(), EMPTY_PCM
        if not fields:
            raise ValueError('empty request')
        if fields[0] == 'STAGE' and len(fields) == 4:
            at, stage, count = int(fields[1]), fields[2], int(fields[3])
            order = ('COMPLETE', 'TX-COMPLETE', 'RX', 'HOST', 'TIMERS')
            if stage not in order or not 0 <= count <= RATIO or (stage != 'RX' and count):
                raise ValueError('invalid stage')
            rank = order.index(stage)
            if stage == 'COMPLETE':
                if at != self.pulled:
                    raise ValueError('completion outside consumed interval')
            elif rank < self.phase:
                raise ValueError('out-of-order stage')
            if stage == 'RX':
                if at != self.sample + count or at != self.pulled:
                    raise ValueError('RX outside consumed interval')
                if stream is not None:
                    samples = np.frombuffer(read_exact(stream, count * 8), '<f8')
                elif samples is None and not count:
                    samples = EMPTY_PCM
                if samples is None or len(samples) != count:
                    raise ValueError('RX sample count differs')
                self.receive(samples)
            elif at != (self.pulled if stage in ('COMPLETE', 'TX-COMPLETE') else self.sample):
                raise ValueError('stale stage coordinate')
            self.phase = rank
            if stage == 'HOST':
                self.flush()
            self.events.append(f'STAGE-ACK {at} {stage}')
        elif fields[0] == 'HOST' and len(fields) >= 4:
            at, sequence, command = int(fields[1]), int(fields[2]), fields[3]
            args = fields[4:]
            if at != self.sample or not 2 <= self.phase <= 3 or sequence != self.sequence:
                raise ValueError('HOST outside sequenced admission boundary')
            if command == 'SEND':
                if len(args) != 1 or not 0 < len(bytes.fromhex(args[0])) <= 65536:
                    raise ValueError('invalid SEND')
                count = len(bytes.fromhex(args[0]))
                if self.flow_enabled and count > self.flow()['native_free']:
                    raise ValueError('offer exceeds native free capacity')
                self.reserved += count
            elif command not in ('CONNECT', 'OVER', 'BREAKIN', 'DISCONNECT') or args:
                raise ValueError('unsupported host command')
            self.sequence += 1
            self.phase = 3
            self.deferred.append((sequence, command, args))
            self.flush()
            self.events.append(f'HOST-ACK {at} {sequence}')
        elif fields[0] == 'BARRIER' and len(fields) == 2:
            at = int(fields[1])
            if at != self.sample or self.phase < 4:
                raise ValueError('barrier before timers')
            self.prepare()
            self.phase = 5
            self.events.append(f'BARRIER-ACK {at} {(at // RATIO + 1) * RATIO}')
        elif fields[0] in ('FLOWJSON', 'ADMISSIONS') and len(fields) == 2:
            if int(fields[1]) != self.sample:
                raise ValueError('stale flow coordinate')
            if fields[0] == 'FLOWJSON':
                self.events.append('FLOWJSON ' + json.dumps(self.flow(), sort_keys=True))
            else:
                self.events.append('ADMISSIONS ' + json.dumps(self.admissions, sort_keys=True))
                self.admissions = []
        elif fields[0] == 'TX' and len(fields) == 3:
            at, count = int(fields[1]), int(fields[2])
            if at != self.sample or at != self.pulled or self.phase != 5 or not 0 < count <= RATIO - at % RATIO:
                raise ValueError('TX outside frozen sample')
            pcm = self.tx[at % RATIO:at % RATIO + count]
            self.pulled += count
        else:
            raise ValueError('unknown request')
        events, self.events = self.events, []
        return events, pcm

    def request(self, line, stream):
        events, pcm = self.dispatch(line, stream=stream)
        return ('\n'.join(events) + ('\n' if events else '')).encode(), np.asarray(pcm, '<f8').tobytes()

    def close(self):
        try:
            self.native.close()
        finally:
            for file in (self.native_rx, self.native_tx):
                if file:
                    file.close()


def main():
    output = sys.stdout.buffer
    sys.stdout = sys.stderr
    owner = PipeOwner(*sys.argv[1:])
    try:
        while line := sys.stdin.buffer.readline(MAX_REQUEST + 1):
            if len(line) > MAX_REQUEST or not line.endswith(b'\n'):
                raise ValueError('invalid request framing')
            events, pcm = owner.request(line.decode('ascii').strip(), sys.stdin.buffer)
            output.write(struct.pack('<I', len(events)) + events + pcm)
            output.flush()
    finally:
        owner.close()


if __name__ == '__main__':
    main()
