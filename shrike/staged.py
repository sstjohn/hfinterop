# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded device-free pipe for hfmodem's native staged PACTOR owner."""
import argparse
from dataclasses import replace
import faulthandler
import json
from pathlib import Path
import struct
import sys
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shrike.contracts import RIG, setting
from shrike.flow import NativeFlow

MAX_REQUEST = 2 * 65536 + 256


def read_exact(stream, count):
    data = bytearray()
    while len(data) < count:
        part = stream.read(count - len(data))
        if not part:
            raise EOFError('truncated PCM input')
        data.extend(part)
    return data


def sweep_pcm(pcm):
    x = np.asarray(pcm, dtype=np.float64)
    active = np.count_nonzero(x)
    if not active or not np.isfinite(x).all():
        raise ValueError('invalid native waveform')
    gain = .12 / np.sqrt(np.dot(x, x) / active)
    result = np.frombuffer((x * gain).tobytes(), dtype=np.float64)
    if np.max(np.abs(result)) >= 1:
        raise ValueError('calibrated native waveform clips')
    return result


class PipeOwner:
    def __init__(self, protocol, bandwidth, call, remote, registered='true', compression='OFF', *, runtime=None,
                 configuration=None):
        cfg = setting(protocol) if configuration is None else configuration
        if int(bandwidth) != cfg['bandwidth_hz'] or compression != 'OFF':
            raise ValueError('unsupported setting or compression')
        if runtime is None:
            from hfmodem.shrike.staged_runtime import StagedPactorRuntime
            runtime = StagedPactorRuntime(mycall=call, level=cfg['level'], **RIG)
        self.runtime, self.cfg = runtime, cfg
        self.call, self.remote = call, remote
        self.transmissions = []
        self.flow = NativeFlow()
        self.consumed = 0
        self.initiated = self.connected = self.disconnected = False
        self.last_state = None
        self.admissions = []
        self.native_tokens = {}
        self.started = set()
        self.phase = -1
        if runtime.ptc.settings['MODE'] != '0' or runtime.ptc.settings['MYLEVEL'] != str(cfg['level']):
            raise ValueError('native mode/level readback differs')
        self.p4_cache = None
        if cfg['level'] == 4:
            from shrike.p4 import cache_state
            self.p4_cache = cache_state()

    def collect(self, ack):
        events = []
        for tx in ack.transmissions:
            self.native_tokens[tx.token.sequence] = tx.token
            self.transmissions.append(replace(tx, pcm=sweep_pcm(tx.pcm)))
            events.append('TXFAMILY ' + self.waveform_family(self.runtime._pending[2]))
            events.append('PACTORTX ' + json.dumps(dict(token=tx.token.sequence, key=tx.key_sample,
                start=tx.start_sample, end=tx.end_sample, unkey=tx.unkey_sample), sort_keys=True))
        for observation in ack.observations:
            events.append('PACTOR-EVENT ' + json.dumps(observation, sort_keys=True))
            if observation[0] == 'start':
                self.started.add(observation[1])
            if observation[0] == 'admission':
                _, sequence, accepted, count = observation
                if accepted is not True:
                    raise ValueError('native rejected a reserved original-byte offer')
                self.admissions.append(dict(sample=ack.sample, bytes=count, sequence=sequence))
        arq = self.runtime.ptc.arq
        state = dict(state=arq.state.name, protocol=self.runtime.ptc.protocol.value,
                     goodbye_acked=arq.goodbye_acked, goodbye_unplaceable=arq.goodbye_unplaceable,
                     setting_identity=self.cfg['identity'])
        if self.p4_cache is not None:
            state.update(p4_cache=self.p4_cache,
                         native_round_demand=self.runtime.native_round_demand)
        if state != self.last_state:
            events.append('PACTOR-STATE ' + json.dumps(state, sort_keys=True))
            self.last_state = state
        if state['state'] == 'CONNECTED' and not self.connected:
            # A normal connect burst identifies only the called station. The
            # answering native owner cannot learn the caller's call from PCM.
            if (arq.mycall != self.call or
                (arq.dxcall != self.remote and (self.initiated or arq.dxcall != ''))):
                raise ValueError(f'native connection calls {arq.mycall!r}/{arq.dxcall!r} '
                                 f'differ from configured {self.call!r}/{self.remote!r}')
            caller, callee = (self.call, self.remote) if self.initiated else (self.remote, self.call)
            # The common field is the configured spectral setting, not a level grant.
            # Calls are configured fixture identities; the native answering end
            # has no over-air caller identity. PACTOR-STATE records the protocol.
            events.append(f'CONNECTED {caller} {callee} {self.cfg["bandwidth_hz"]}')
            self.connected = True
        if self.connected and not self.disconnected and state['state'] in ('LISTENING', 'DISCONNECTED'):
            events.append('DISCONNECTED')
            self.disconnected = True
        if ack.delivery:
            events.append('DATA:' + ack.delivery.hex())
        self.flow.snapshot(self.runtime, self.transmissions)
        return events

    def waveform_family(self, label):
        from shrike.fidelity import family
        return family(label)

    def request(self, line, stream):
        fields = line.split()
        if not fields:
            raise ValueError('empty request')
        r, events, pcm = self.runtime, [], b''
        if fields[0] == 'STAGE' and len(fields) == 4:
            sample, stage, count = int(fields[1]), fields[2], int(fields[3])
            order = ('COMPLETE', 'TX-COMPLETE', 'RX', 'HOST', 'TIMERS')
            if stage not in order or not 0 <= count <= 480 or (stage != 'RX' and count):
                raise ValueError('invalid stage')
            rank = order.index(stage)
            if stage == 'COMPLETE':
                if sample != self.consumed:
                    raise ValueError('COMPLETE must follow consumed interval')
                self.phase = 0
                events.extend(self.collect(r.complete(sample)))
            else:
                if sample != r.sample or rank < self.phase:
                    raise ValueError('out-of-order admission')
                self.phase = rank
                if stage == 'TX-COMPLETE':
                    for tx in tuple(self.transmissions):
                        refused = any(e.event_id == 'tx:refused' and e.sample == sample for e in r.events())
                        if tx.end_sample == sample or refused:
                            if not refused and tx.token.sequence not in self.started:
                                raise ValueError('completion without admitted start')
                            self.transmissions.remove(tx)
                            self.started.discard(tx.token.sequence)
                            token = self.native_tokens.pop(tx.token.sequence)
                            events.extend(self.collect(r.complete_tx(token, sample, 'refused' if refused else 'sent')))
                elif stage == 'RX':
                    events.extend(self.collect(r.receive(sample, np.frombuffer(read_exact(stream, count * 8), '<f8'))))
                elif stage == 'HOST':
                    events.extend(self.collect(r.dispatch_host(sample)))
                else:
                    events.extend(self.collect(r.timers(sample)))
            events.append(f'STAGE-ACK {sample} {stage}')
        elif fields[0] == 'HOST' and len(fields) >= 4:
            sample, sequence = int(fields[1]), int(fields[2])
            command, *args = fields[3:]
            if sample != r.sample or not 2 <= self.phase <= 3:
                raise ValueError('HOST outside admission boundary')
            self.phase = 3
            if command == 'CONNECT' and not args:
                self.initiated = True
                name, argument = 'connect', self.remote
            elif command == 'SEND' and len(args) == 1:
                name, argument = 'data', bytes.fromhex(args[0])
                if len(argument) > self.flow.snapshot(r, self.transmissions)['native_free']:
                    raise ValueError('offer exceeds native free capacity')
            elif command in ('DISCONNECT', 'ABORT', 'OVER', 'BREAKIN') and not args:
                name = dict(DISCONNECT='close', ABORT='abort', OVER='over', BREAKIN='breakin')[command]
                argument = None
            else:
                raise ValueError('unsupported core-session command')
            events.extend(self.collect(r.host(sample, sequence, name, argument)))
            events.append(f'HOST-ACK {sample} {sequence}')
        elif fields[0] == 'BARRIER' and len(fields) == 2:
            sample = int(fields[1])
            if self.phase < 4 or sample != r.sample:
                raise ValueError('barrier before stage completion')
            events.extend(self.collect(r.barrier(sample)))
            self.phase = 5
            nxt = r.next_event_sample()
            events.append(f'BARRIER-ACK {sample} {"none" if nxt is None else nxt}')
        elif fields[0] in ('FLOWJSON', 'ADMISSIONS') and len(fields) == 2:
            if int(fields[1]) != r.sample:
                raise ValueError('stale observation coordinate')
            if fields[0] == 'FLOWJSON':
                events.append('FLOWJSON ' + json.dumps(self.flow.snapshot(r, self.transmissions), sort_keys=True))
            else:
                events.append('ADMISSIONS ' + json.dumps(self.admissions, sort_keys=True))
                self.admissions.clear()
        elif fields[0] == 'TX' and len(fields) == 3:
            sample, count = int(fields[1]), int(fields[2])
            nxt = r.next_event_sample()
            if (sample != r.sample or sample != self.consumed or self.phase != 5 or
                not 0 < count <= 480 or (nxt is not None and nxt < sample + count)):
                raise ValueError('TX must read a frozen event-split interval')
            out = np.zeros(count, dtype='<f8')
            for tx in self.transmissions:
                lo, hi = max(sample, tx.start_sample), min(sample + count, tx.end_sample)
                if hi > lo:
                    if tx.token.sequence not in self.started:
                        raise ValueError('PCM before native start admission')
                    out[lo-sample:hi-sample] += tx.pcm[lo-tx.start_sample:hi-tx.start_sample]
            pcm = out.tobytes()
            self.consumed += count
        else:
            raise ValueError('unknown request')
        return ('\n'.join(events) + ('\n' if events else '')).encode(), pcm

    def close(self):
        # Cancellation is cleanup, never counted as an acknowledged close.
        if self.runtime._pending is not None:
            self.runtime.complete(self.runtime.sample)
            self.runtime.complete_tx(self.runtime._pending[0].token, self.runtime.sample, 'cancelled')


def main(argv=None):
    faulthandler.enable()
    print('shrike staged adapter starting', file=sys.stderr, flush=True)
    from shrike.paths import imports
    imports()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('protocol', choices=('pactor1', 'pactor3', 'pactor4'))
    parser.add_argument('bandwidth', type=int)
    parser.add_argument('call'); parser.add_argument('remote')
    parser.add_argument('registered', choices=('true', 'false'))
    parser.add_argument('compression', choices=('OFF',))
    args = parser.parse_args(argv)
    if args.protocol == 'pactor4':
        from shrike.paths import validate
        validate()
    # Native diagnostics cannot corrupt the framed stdout pipe.
    output = sys.stdout.buffer
    sys.stdout = sys.stderr
    owner = PipeOwner(**vars(args))
    line = b'<stdin>'
    try:
        while line := sys.stdin.buffer.readline(MAX_REQUEST + 1):
            if len(line) > MAX_REQUEST or not line.endswith(b'\n'):
                raise ValueError('invalid request framing')
            events, pcm = owner.request(line.decode('ascii').strip(), sys.stdin.buffer)
            output.write(struct.pack('<I', len(events)) + events + pcm)
            output.flush()
    except BaseException as exc:
        # Preserve the failed request and cause even if cancellation also fails.
        print(f'shrike adapter failed at {line[:160]!r}: {type(exc).__name__}: {exc}',
              file=sys.stderr, flush=True)
        raise
    finally:
        owner.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
