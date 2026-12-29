# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""PCM-driven Besra reader fixture; no changes to the pinned implementation.

The worker bus is 48 kHz; Besra's radio edge is 12 kHz. Blocks are bus samples,
480 normally and 476 for perturbation (both obey worker's <=480, multiple-of-4).
Connection, turnover, retirement and all measured triggers use adapter verbs.
Only rung/parity, rate history, and long timer/ID preconditions use component setup.
"""
import hashlib
import json
import math
from pathlib import Path
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ardop.besra_demand_support import (reader_lines, reviewed_behaviour, FINAL_ENTRIES, SESSION,
                                      source_audit, audit_complete)
from ardop.demand_capture import OriginalBytes, original_payload
from ardop.besra_demand_trace import Ledger


def native_fingerprint(station):
    """All native data state, including decoder memory and rolling RX buffers.

    References to transports/observers/callbacks and synchronization primitives
    are wiring, not state. Unknown value types fail instead of using addresses.
    """
    import dataclasses
    from collections import deque
    from enum import Enum
    import numpy as np
    excluded = {'_tx', '_obs', '_identify', '_observer', '_session', '_demod',
                '_lock', '_holds_lock', '_rx_q', '_pump', 'audio_out', '_on_frame', '_on_observed',
                '_expect_session', '_rx_epoch'}

    def value(obj):
        if isinstance(obj, Enum):
            return [type(obj).__name__, obj.value]
        if obj is None or isinstance(obj, (str, int, float, bool)):
            return obj
        if isinstance(obj, np.generic):
            return value(obj.item())
        if isinstance(obj, np.ndarray):
            return dict(dtype=obj.dtype.str, shape=list(obj.shape),
                        sha256=hashlib.sha256(obj.tobytes()).hexdigest())
        if isinstance(obj, (bytes, bytearray)):
            return dict(bytes=bytes(obj).hex())
        if isinstance(obj, dict):
            return sorted([[value(k), value(v)] for k, v in obj.items()], key=lambda x: json.dumps(x[0]))
        if isinstance(obj, (list, tuple, deque)):
            return [value(x) for x in obj]
        if isinstance(obj, (set, frozenset)):
            return sorted([value(x) for x in obj], key=json.dumps)
        if callable(obj):
            return '<callback>'
        if dataclasses.is_dataclass(obj):
            return {f.name: value(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
        if hasattr(obj, '__dict__'):
            return {k: value(v) for k, v in sorted(vars(obj).items()) if k not in excluded}
        raise TypeError('unreviewed native fingerprint type: '+str(type(obj)))

    state = dict(session=value(station.modem._session), modem=value(station.modem),
                 decoder=value(station.modem._demod), receiver=value(station.receiver),
                 tx=value(station.tx), admitted=station.admitted, clips=station.clips,
                 rx_epoch=station.modem._session._rx_epoch,
                 rx_queue=[value(x) for x in station.modem._rx_q.queue],
                 host_lines=station.lines)
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


class RecordingTransport:
    """Native Transport protocol wrapper, installed only in the recording run."""
    def __init__(self, bench):
        self.bench = bench
        self.readers = reader_lines()

    def send(self, frame_type, payload, session_id):
        bench = self.bench
        frame = sys._getframe(1)
        if frame.f_code.co_filename != str(bench.root/SESSION):
            raise ValueError('unreviewed Besra transport caller')
        caller = frame.f_code.co_name
        if frame_type in bench.data_types:
            if caller not in self.readers:
                raise ValueError('unreviewed Besra application reader: '+caller)
            bench.read(payload, frame_type, self.readers[caller])
        return bench.station.modem.send(frame_type, payload, session_id)


class Bench:
    def __init__(self, root, bandwidth, bound, pattern, block, recording):
        import numpy as np
        from ardop.besra import Besra, assert_burst_off
        self.np = np
        self.root = Path(root).resolve()
        self.station = Besra(self.root)
        from hfmodem.besra.arq.modem import BesraModem
        from hfmodem.besra.arq.session import _DATA_LADDER
        self.peer = BesraModem(threaded=False, **self.station.options)  # isolated TX state, no station callbacks
        assert_burst_off(self.peer)
        self.data_types = {ft for ladder in _DATA_LADDER.values() for base, _ in ladder for ft in (base, base+1)}
        self.bound, self.pattern, self.block = bound, pattern, block
        if not 0 < block <= 480 or block % 4:
            raise ValueError('invalid 48 kHz worker block')
        self.recording = recording
        self.behaviour = reviewed_behaviour()
        self.differences = []
        self.active = False
        self.final = False
        self.stage = 'HOST'
        self.at = 0
        self.started = False
        self.events = []
        self.meter = OriginalBytes()
        self.setup_meter = OriginalBytes()
        self.ledger = Ledger()
        self.confirmed = self.discarded = 0
        self.pcm = hashlib.sha256()
        self.pulled = hashlib.sha256()
        self.spans = []
        self.tx_count = 0
        self.data_tx_count = 0
        self.reads = 0
        self.total = self.maximum = 0
        self.command_at_host = None
        self.refill = False
        self.rx_seen = []
        self.session = self.station.modem._session
        if self.session.host_buffer_limit != 65536 or not 0 < bound < self.session.host_buffer_limit:
            raise ValueError('reviewed native host capacity differs')
        if recording:
            self.session._tx = RecordingTransport(self)
        # Existing output and RX observation seams; no monkeypatched native method.
        self.station.modem.audio_out = self.emit
        self.station.receiver._on_observed = self.observed_rx
        for command in ('MYCALL N0AAA', f'ARQBW {bandwidth}FORCED', 'ARQCALL N0BBB 10'):
            self.command(command)
        self.drain()
        if self.session._sub.name != 'ISS_CONREQ' or self.session._session < 0:
            raise ValueError('native ARQCALL failed')

    def emit(self, samples):
        self.station.emit(samples)
        start, stop, wave, _ = self.station.tx.frames[-1]
        ft = self.station.ft
        if ft in self.data_types:
            self.data_tx_count += 1
        if self.active:
            self.pcm.update(wave.astype('<f8').tobytes())
            self.spans.append((start, stop))
            self.tx_count += 1
            self.events.append(dict(event='TX', stage=self.stage, at=self.at,
                                    mode=f'0x{ft:02x}', kind='data' if ft in self.data_types else 'control'))

    def observed_rx(self, pos, frame):
        self.rx_seen.append((frame.type, frame.ok))
        if self.active:
            self.events.append(dict(event='rx-frame', stage=self.stage, at=self.at,
                                    mode=f'0x{frame.type:02x}', decoded=bool(frame.ok), position=pos))

    def sync(self, *, tail=False):
        s = self.session
        for kind, count in (('retire', s.confirmed_total-self.confirmed),
                            ('discard', s.discarded_total-self.discarded)):
            if count:
                removed = self.ledger.remove(count, tail=(tail and kind == 'discard'))
                if self.active:
                    self.events.append(dict(event=kind, stage=self.stage, at=self.at,
                                            bytes=count, offset=removed[0][0], ranges=removed,
                                            position='tail' if tail and kind == 'discard' else 'head'))
        self.confirmed, self.discarded = s.confirmed_total, s.discarded_total
        if self.ledger.admitted != s.accepted_total or self.ledger.size != len(s._outbound):
            raise ValueError('native totals differ from original offset ledger')

    def read(self, payload, ft, line):
        self.sync()
        parts = self.ledger.prefix(len(payload))
        expected = b''.join(original_payload(start, count, self.pattern) for start, count in parts)
        if bytes(payload) != expected or bytes(payload) != bytes(self.session._outbound[:len(payload)]):
            raise ValueError('native reader payload/original offsets differ')
        cursor = 0
        for offset, count in parts:
            if self.active:
                fresh = self.meter.read(offset, count)
                self.total += fresh
                self.events.append(dict(event='read', stage=self.stage, at=self.at,
                    reader=f'session.py:{line}', offset=offset, bytes=count, call_bytes=len(payload),
                    fresh_bytes=fresh, payload_hex=bytes(payload[cursor:cursor+count]).hex(),
                    triggered=True, mode=f'0x{ft:02x}'))
            else:
                self.setup_meter.read(offset, count)
            cursor += count
        if self.active:
            self.reads += 1

    def host_stage(self):
        self.stage = 'HOST'
        if self.command_at_host is not None:
            command, self.command_at_host = self.command_at_host, None
            self.station.host(command, self.at)
            self.sync(tail=command == 'PURGEBUFFER')
        flow = self.station.flow()
        usable = flow['native_free'] > 0
        added = self.bound-self.ledger.size if usable and self.refill and not self.final else 0
        if self.active:
            if usable:
                self.maximum = max(self.maximum, self.total)
                self.total = 0
            # This HOST marker precedes inline data() reads: they belong to the
            # new interval. Its queue/admitted fields describe planned admission,
            # checked immediately against native totals after the call.
            self.events.append(dict(event='HOST', stage='HOST', at=self.at, usable=usable,
                native_free=flow['native_free'], added=added,
                admitted=self.ledger.admitted+added, queue=self.ledger.size+added))
        if added:
            payload = original_payload(self.ledger.admitted, added, self.pattern)
            self.ledger.admit(added)
            before = self.station.admitted
            self.station.data(payload, self.at)
            if self.station.admitted-before != added:
                raise ValueError('native host admission differs')
        self.sync()

    def step(self, samples=None, count=None):
        n = self.block if count is None else count
        # Only the initial worker boundary may have zero elapsed samples.
        # Every later cycle pulls at least one native (four bus) samples.
        if not n and self.started:
            n = 4
        self.started = True
        if n:
            begin = self.at
            wave = self.station.output(n//4)
            if self.active:
                for start, stop in self.spans:
                    lo, hi = max(begin, start), min(begin+n, stop)
                    if hi > lo:
                        self.pulled.update(wave[(lo-begin)//4:(hi-begin)//4].astype('<f8').tobytes())
            self.at += n
        self.stage = 'COMPLETE'  # worker COMPLETE advances only its bus clock
        self.stage = 'TX-COMPLETE'
        self.station.complete(self.at)
        self.sync()
        self.stage = 'RX'
        if n:
            self.station.rx(self.np.zeros(n//4) if samples is None else samples, self.at)
            self.sync()
        self.host_stage()
        self.stage = 'TIMERS'
        self.station.timer(self.at)  # adapter itself holds timers through queued TX
        self.sync()

    def command(self, command):
        self.command_at_host = command
        self.step(count=0)
        if any('FAULT' in line for line in self.station.lines):
            raise ValueError('native host command fault: '+command)

    def drain(self):
        deadline = self.at+48000*60
        while self.station.next_event() is not None:
            if self.at >= deadline:
                raise ValueError('native TX did not drain')
            self.step(count=min(self.block, self.station.next_event()-self.at))

    def wait_until(self, seconds):
        target = math.ceil(seconds*12000)*4
        while self.at < target:
            self.step(count=min(self.block, target-self.at))

    def peer_frame(self, ft, payload=b''):
        chunks = []
        self.peer.audio_out = lambda samples: chunks.append(samples.copy())
        self.peer.send(ft, payload, self.session._session)
        # Native peer PCM is normalized to the adapter's 12-kHz rx edge. The
        # worker's down-converter lives upstream of this adapter entry point.
        wave = self.np.concatenate([self.np.zeros(1200), *chunks, self.np.zeros(7200)])/32768
        before = len(self.rx_seen)
        for pos in range(0, len(wave), self.block//4):
            part = wave[pos:pos+self.block//4]
            self.step(part, len(part)*4)
        if (ft, True) not in self.rx_seen[before:]:
            raise ValueError(f'peer PCM did not decode: 0x{ft:02x}; got {self.rx_seen[before:]}')
        self.drain()

    def answer_idle(self):
        # The peer answers every IDLE, as an ARDOP IRS does. A release whose review
        # says IDLE holds bytes keys one as soon as it connects with nothing queued,
        # so wait for that one rather than let later HOST bytes meet the hold.
        held = 'idle-held' in self.behaviour
        deadline = self.at+48000*3
        while held and self.session.state.value != 'IDLE' and self.at < deadline:
            self.step()
        self.drain()
        if self.session.state.value != 'IDLE':
            if held:
                raise ValueError('native ISS keyed no IDLE to answer')
            return
        self.peer_frame(0xe0)
        if held and self.session._idle_unanswered:
            raise ValueError('native IDLE answer was not heard')

    def fill_setup(self):
        self.refill = True
        self.step(count=0)
        self.refill = False
        self.drain()

    def same_rung_nak(self):
        # ARQ.c leaves the outstanding repeat timer armed on a same-rung NAK.
        # Observe that round, whether NAK sends immediately or the timer does,
        # and record a release that does not do what its review declares.
        # Keep the pre-NAK deadline: a missing repeat must not extend the cutoff.
        before = self.data_tx_count
        cutoff = self.session._next_data_repeat
        self.peer_frame(0)
        inline = self.data_tx_count != before
        if inline == ('nak-shift-only' in self.behaviour):
            self.differences.append('same-rung NAK resent '+('at once' if inline else 'only by the repeat timer'))
        if not inline:
            self.wait_until(cutoff)
            self.drain()
        if self.data_tx_count == before:
            raise ValueError('same-rung NAK missing repeat before cutoff')

    def open(self, case):
        self.case = case
        self.final = case['entry'] in FINAL_ENTRIES
        self.active = True
        self.refill = True
        self.initial = dict(queue_origin=self.confirmed+self.discarded,
                            initial_admitted=self.session.accepted_total,
                            available=len(self.session._outbound),
                            retained_ranges=[[a, b-a] for a, b in self.setup_meter.spans])
        self.meter = OriginalBytes(self.initial['retained_ranges'])
        self.step(count=0)
        # HOST-send starts empty, but the trace's initial queue is pre-admission.
        # All windows still prove they filled to their bound at the opening HOST.

    def finish(self):
        self.drain()
        self.step(count=0)
        if self.events[-1]['event'] != 'HOST' or not self.events[-1]['usable']:
            raise ValueError('trace did not close at usable HOST')
        if self.pcm.hexdigest() != self.pulled.hexdigest():
            raise ValueError('queued PCM changed during adapter output consumption')
        state_hash = native_fingerprint(self.station)
        result = dict(pcm_hash=self.pcm.hexdigest(), state_hash=state_hash, tx_count=self.tx_count)
        if not self.recording:
            return result
        result.update(trace_version=2, kit='besra', events=self.events, **self.initial,
            actual_mode=self.case['mode'], queue_bound=self.bound,
            consumed_original=self.maximum, triggered_consumed=self.maximum,
            reads=self.reads, retained=self.session._in_process, waits=0,
            native_capacity=self.session.host_buffer_limit,
            native_host_free=self.station.flow()['native_free'], final_ranges=self.ledger.ranges,
            final_state=self.session.state.value, case=self.case)
        if self.differences:
            result['observed_differences'] = self.differences
        from ardop.besra_demand_trace import trace_intervals
        trace_intervals(result)
        return result


def run(root, bandwidth, frame_type, available, pattern, block, recording=True,
        entry='host-send', from_mode=-1, partial=0):
    from ardop.besra_demand_support import inventory, declaration
    root = Path(root).resolve()
    if not audit_complete(source_audit(root)):
        raise ValueError('native Besra source audit is incomplete')
    matching = [c for c in declaration(inventory(root, bandwidth))['cases']
                if c['entry'] == entry and int(c['mode'], 16) == frame_type and
                c['bound'] == available and c['pattern'] == pattern and
                (int(c['from_mode'], 16) if c['from_mode'] else -1) == from_mode and
                (c['window'] == 'partial') == bool(partial)]
    if len(matching) != 1:
        raise ValueError('requested Besra case is not uniquely declared')
    return run_declared(root, bandwidth, matching[0], block, recording)


def run_declared(root, bandwidth, case, block, recording):
    """Execute a case validated by the capture parent (or single-case oracle)."""
    entry, frame_type = case['entry'], int(case['mode'], 16)
    available, pattern = case['bound'], case['pattern']
    from_mode = int(case['from_mode'], 16) if case['from_mode'] else -1
    b = Bench(root, bandwidth, available, pattern, block, recording)
    s = b.session
    from hfmodem.besra.arq.session import CONACK, _DATA_LADDER
    ladder = [ft for ft, _ in _DATA_LADDER[bandwidth]]
    b.peer_frame(CONACK[bandwidth], bytes([24])*3)
    if s._sub.name != 'ISS_CONACK':
        raise ValueError('native ConACK handshake failed')
    if entry == 'connect-ack':
        b.fill_setup()  # HOST queues during native handshake; no data read yet.
        b.open(case)
        b.peer_frame(0xff)
        if not b.station.modem.connected:
            raise ValueError('native connection did not complete')
        return b.finish()
    b.peer_frame(0xff)
    if not b.station.modem.connected:
        raise ValueError('native connection did not complete')
    b.answer_idle()
    # Component setup only: choose the rung/parity and expensive quality history.
    # No assignments to session identity, connected state, queue, or in-process.
    ft = from_mode if from_mode >= 0 else frame_type
    s._rung = ladder.index(ft & ~1)
    s._tx_even = not (ft & 1)
    if entry.startswith('idle'):
        b.wait_until(s._next_chirp)
        b.drain()
        if s.state.value != 'IDLE':
            raise ValueError('native idle entry failed')
        if entry == 'idle-resume':
            b.answer_idle()
    elif entry in ('turn', 'turn-manual'):
        b.peer_frame(0x23)
        if entry == 'turn-manual':
            b.peer_frame(ladder[0], b'peer')
            b.command('AUTOBREAK FALSE')
            b.command('BREAK')
        b.fill_setup()
    elif from_mode >= 0:
        b.fill_setup()
        if s._last_data_type != from_mode:
            raise ValueError('native retained setup mode differs')
        if entry in ('ack-after-retry', 'retry-nak'):
            s._rungs_worked.add(s._rung)
            s._naks_at_rung = 0
        if entry == 'ack-after-retry':
            # ACK-after-retry requires an actual completed repeat, not merely
            # a NAK. Otherwise block cadence races the old-parity timer.
            b.same_rung_nak()
        elif entry == 'ack-after-downshift':
            b.peer_frame(0)
            if s._rung != ladder.index(frame_type & ~1):
                raise ValueError('native precondition downshift failed')
        elif entry == 'deposed-turn':
            b.peer_frame(0x23)
            if s._in_process or not s._outbound:
                raise ValueError('deposed ISS lost queue')
    if entry in ('ack-up', 'ack-retry-rung', 'ack-hold-retry'):
        s._acks_at_rung = 4 if entry == 'ack-retry-rung' else 1
        s._avg_quality = 100
        if entry in ('ack-retry-rung', 'ack-hold-retry'):
            s._rungs_tried.add(s._rung+1)
    if entry == 'nak-down-worked':
        s._rungs_worked.add(s._rung)
        s._naks_at_rung = 1
    if entry == 'host-id':
        from hfmodem.besra.arq.modem import ID_INTERVAL_S
        b.station.modem._unidentified_since = b.at/48000-ID_INTERVAL_S
    b.open(case)
    if entry in ('host-send', 'host-id', 'idle-resume'):
        pass  # The opening HOST's transmit() is the triggering entry.
    elif entry.startswith('idle'):
        if s.state.value != 'IDLE' or s._last_data_type >= 0:
            b.differences.append(f'queue not held after an unanswered IDLE: state {s.state.value}' +
                                 (', data frame outstanding' if s._last_data_type >= 0 else ''))
        elif entry == 'idle-ack':
            b.peer_frame(0xe0)
        else:
            b.wait_until(s._next_chirp)
    elif entry.startswith('ack'):
        b.peer_frame(0xff if entry in ('ack-up', 'ack-retry-rung', 'ack-hold-retry') else 0xe0)
    elif entry == 'retry-nak':
        b.same_rung_nak()
    elif entry.startswith('nak'):
        b.peer_frame(0)
    elif entry == 'retry-timer':
        b.wait_until(s._next_data_repeat)
    elif entry in ('turn', 'turn-manual', 'deposed-turn'):
        b.peer_frame(0x24)
        if s.state.value != 'IRStoISS':
            raise ValueError('native BREAK takeover failed')
        b.peer_frame(0xff)
    elif entry == 'break':
        b.peer_frame(0x23)
    elif entry in ('purge', 'abort'):
        b.command('PURGEBUFFER' if entry == 'purge' else 'ABORT')
    elif entry in ('peer-disc', 'peer-end'):
        b.peer_frame(0x29 if entry == 'peer-disc' else 0x2c)
    elif entry == 'timeout':
        s._last_progress = b.at/48000-s._timeout_s-1
        b.step(count=0)
    elif entry == 'completion':
        b.peer_frame(0xe0)
        b.wait_until(s._next_chirp)
    elif entry == 'close-drain':
        b.command('DISCONNECT')
        b.peer_frame(0xe0)
        if not s._close_requested or s._last_data_type != frame_type:
            raise ValueError('native close did not continue draining data')
        b.peer_frame(0x2c)
    elif entry == 'close':
        b.command('DISCONNECT')
        b.peer_frame(0xe0)
        if not s._disc_repeating:
            raise ValueError('native close did not begin after final ACK')
        b.peer_frame(0x2c)
    else:
        raise ValueError('unknown Besra entry')
    return b.finish()


if __name__ == '__main__':
    if len(sys.argv) == 3:
        from ardop.besra_demand_capture import serve
        serve(sys.argv[1], sys.argv[2], run_declared)
    else:
        # Fresh-interpreter oracle retained for fork-equivalence regression tests.
        root, bandwidth, mode, bound, pattern, block, recording, entry, prior, partial = sys.argv[1:]
        print(json.dumps(run(root, *map(int, (bandwidth, mode, bound, pattern, block, recording)),
                             entry, int(prior), int(partial)), sort_keys=True))
