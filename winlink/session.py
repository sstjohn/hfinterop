# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Drive two staged stations and their hosts on the sample clock."""
from contextlib import ExitStack, contextmanager
import hashlib
import json
from pathlib import Path
import signal
import time

import numpy as np

from interop_channel import RATE
from interop_ipc import cancellation, wait_unreaped
import portable
from sweep_runner import ProtocolEnd, SampleClock
from throughput_workload import PrefixCheck
from throughput_cpu import endpoint_owner
from winlink.apps import IntegrityFailure, Outgoing
from winlink.spectrum import Bursts
from winlink.stations import endpoint_for, feeder

BLOCK = 480
NATIVE_BOUND = 65536
REPLY_SECONDS = 900
CALLS = dict(A='N0CALL', B='N1CALL')
NOISY = ('STAGE-ACK ', 'BARRIER-ACK ', 'HOST-ACK ', 'FLOW ', 'FLOWJSON ', 'ADMISSIONS ')
FLOW_EVENTS = ('FLOW-OBSERVATION', 'HOST-OFFER', 'HOST-ACK', 'NATIVE-ADMISSION')
STOPPED = []


class EndTrial(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class HarnessFault(Exception):
    pass


class Guard:
    def __init__(self, bench):
        self.bench = bench

    def __getattr__(self, name):
        return getattr(self.bench, name)

    def advance(self, *args, **kw):
        try:
            return self.bench.advance(*args, **kw)
        except Exception as error:
            raise HarnessFault(f'channel: {type(error).__name__}: {error}') from error


def host_trouble(error):
    # A station that stops answering raises TimeoutError; that is the modem's fault, not the host's.
    return isinstance(error, MemoryError) or (
        isinstance(error, OSError) and not isinstance(error, (ConnectionError, TimeoutError)))


@contextmanager
def stoppable():
    with cancellation():
        raise_stop = signal.getsignal(signal.SIGTERM)

        def stop(signum, frame):
            STOPPED.append(signum)
            raise_stop(signum, frame)
        for number in portable.TERMINATION:
            signal.signal(number, stop)
        yield


def other(side):
    return 'B' if side == 'A' else 'A'


class Session:
    def __init__(self, cell, bench, directory, *, keep_audio=False, measure_bursts=True, wall_seconds=None):
        self.cell, self.bench, self.directory = cell, bench, Path(directory)
        endpoints = cell['resolved']['endpoints']
        self.pactor = all((d.get('worker') or {}).get('protocol') == 'pactor' for d in endpoints)
        self.link_mode = (endpoints[0].get('setting') or {}).get('link_mode')
        self.stack = ExitStack()
        self.apps = {}
        self.streams, self.feeders, self.checks = {}, {}, {}
        self.iss = None
        self.linked = dict(A=False, B=False)
        self.dropped = dict(A=None, B=None)
        self.phase = 'initialization'
        self.wall_limit = wall_seconds
        self.began = time.monotonic()
        self.bursts = {s: Bursts(measure=measure_bursts) for s in 'AB'}
        self.audio = {k: hashlib.sha256() for k in ('tx-a', 'tx-b', 'rx-a', 'rx-b')}
        self.ends = {}
        self.workers = {}
        self.closed = False
        self.broken = None
        self.stray = dict(A=0, B=0)
        self.facts = None
        try:
            self.journal = self.stack.enter_context((self.directory/'events.jsonl').open('x'))
            self.files = {k: self.stack.enter_context((self.directory/(k+'.f64le')).open('xb'))
                          for k in self.audio} if keep_audio else {}
            for side, descriptor in zip('AB', cell['resolved']['endpoints']):
                self.ends[side] = endpoint_for(cell, descriptor)(descriptor, cell, side, self.directory, self.emit)
                self.ends[side].timeout = REPLY_SECONDS
                if hasattr(self.ends[side], 'native') and hasattr(getattr(self.ends[side].native, 'process', None), 'timeout'):
                    self.ends[side].native.process.timeout = REPLY_SECONDS
                self.stack.callback(self.ends[side].close)
            self.clock = SampleClock(self.ends, Guard(bench), check=self.check, record=self.record,
                                     before_endpoint_host=self.refill, after_round=self.settle)
        except BaseException:
            self.close()
            raise

    def emit(self, event):
        name = event.get('event', '')
        if name in FLOW_EVENTS or name.startswith(NOISY):
            return
        if name.startswith('DATA:'):
            blob = bytes.fromhex(name[5:])
            event = dict(event, event='DATA', bytes=len(blob), sha256=hashlib.sha256(blob).hexdigest())
        elif event.get('command', '').startswith('SEND '):
            event = dict(event, command=f'SEND ({(len(event["command"])-5)//2} bytes)')
        self.journal.write(json.dumps(event, sort_keys=True)+'\n')

    def note(self, name, **fields):
        self.journal.write(json.dumps(dict(sample=self.now, event=name, **fields), sort_keys=True)+'\n')

    @property
    def now(self):
        return self.clock.now if hasattr(self, 'clock') else 0

    def record(self, a, b, heard_a, heard_b, end):
        try:
            self.keep(a, b, heard_a, heard_b)
        except Exception as error:
            raise HarnessFault(f'recording: {type(error).__name__}: {error}') from error
        if self.wall_limit and time.monotonic()-self.began > self.wall_limit:
            raise HarnessFault('wall-clock limit reached before the simulated deadline')

    def keep(self, a, b, heard_a, heard_b):
        for key, x in zip(self.audio, (a, b, heard_a, heard_b)):
            raw = np.asarray(x, '<f8').tobytes()
            self.audio[key].update(raw)
            if self.files:
                self.files[key].write(raw)
        self.bursts['A'].add(a)
        self.bursts['B'].add(b)

    def link_state(self, side):
        end = self.ends[side]
        if self.pactor and self.dropped[side] is not None:
            return end.pactor_state.get('state') == 'CONNECTED'
        return end.connected_sample is not None and end.disconnected_sample is None

    def check(self):
        for side, end in self.ends.items():
            up = self.link_state(side)
            if up and not self.linked[side]:
                self.linked[side] = True
                self.note('LINK-UP', endpoint=side)
                if side in self.apps:
                    self.queue(side, self.apps[side].connected())
            if end.got:
                blob = bytes(end.got)
                end.got.clear()
                if self.phase in ('transfer', 'connect') and side in self.apps and not self.broken:
                    # PrefixCheck refuses blobs over 64 KiB; the evidence must never end a call.
                    for start in range(0, len(blob), 65536):
                        self.checks[side].accept(blob[start:start+65536], self.now)
                    try:
                        self.queue(side, self.apps[side].data(blob))
                    except IntegrityFailure as error:
                        self.broken = str(error)
                        raise ProtocolEnd('integrity-failure', self.now, self.phase) from error
                else:
                    self.stray[side] += len(blob)
            if not up and self.linked[side]:
                self.linked[side] = False
                self.dropped[side] = self.now
                self.note('LINK-DOWN', endpoint=side)

    def queue(self, side, blob):
        if blob:
            self.streams[side].data.extend(blob)

    def refill(self, end, at):
        side = end.side
        if side not in self.feeders or not self.linked[side] or self.phase not in ('transfer', 'connect'):
            return
        if self.pactor and self.iss != side:
            return
        self.feeders[side].settle(at)
        self.feeders[side].stage(at, deadline=self.feed_until)

    def settle(self, end, at):
        if end.side in self.feeders and self.linked[end.side]:
            self.feeders[end.side].settle(at)

    def fed(self, side):
        f = self.feeders[side]
        return f.offered == self.streams[side].size and not f.unaccepted and not f.reserved_bytes and not f.queued_bytes

    def step(self, limit):
        self.clock.step(min(limit, self.now+BLOCK))

    def advance(self, until):
        while self.now < until:
            self.step(until)

    def command(self, side, line):
        if self.clock.finished:
            self.step(self.now+self.clock.quantum)
        self.note('COMMAND', endpoint=side, command=line)
        self.clock.command(side, line, self.now)
        return self.now

    def turn(self):
        if not self.pactor or self.iss is None or not all(self.linked.values()):
            return
        side, peer = self.iss, other(self.iss)
        if self.apps[side].done or not self.apps[side].awaiting or not self.fed(side):
            return
        if self.streams[side].size > self.said[side] or not self.fed(peer):
            self.said[side] = self.streams[side].size
            self.command(side, 'OVER')
            self.iss = peer

    def call(self, caller, apps, *, deadline, stop=None):
        self.apps, self.broken = apps, None
        self.streams = {s: Outgoing() for s in 'AB'}
        # Each side's delivered link bytes against the other side's B2F stream: no decoding needed.
        self.checks = {s: PrefixCheck(self.streams[other(s)]) for s in 'AB'}
        self.feeders = {s: feeder(self.cell, self.streams[s], self.ends[s], self.emit, NATIVE_BOUND) for s in 'AB'}
        self.said = dict(A=0, B=0)
        self.linked = dict(A=False, B=False)
        for end in self.ends.values():
            end.got.clear()
            end.connected_report = end.connected_sample = end.disconnected_sample = None
            end.terminal_type = None
        self.phase = 'connect'
        self.iss = caller
        self.cell['caller'] = caller
        if self.clock.finished:
            self.step(self.now+self.clock.quantum)
        start = self.now
        limit = start+deadline
        self.feed_until = limit
        facts = self.facts = dict(call_sample=start, deadline_sample=limit, connected_samples=dict(A=None, B=None),
                     verified_samples=dict(A=None, B=None), end_sample=None, reason=None)
        if self.link_mode:
            facts['link_modes'] = dict(A=None, B=None)
        try:
            self.command(caller, 'CONNECT')
            while True:
                for side in 'AB':
                    if self.linked[side] and facts['connected_samples'][side] is None:
                        facts['connected_samples'][side] = self.now
                    if self.link_mode:
                        facts['link_modes'][side] = self.ends[side].pactor_state.get('protocol') or facts['link_modes'][side]
                for side in 'AB':
                    if apps[side].verified and facts['verified_samples'][side] is None:
                        # A delivery counts only on the kit's own link mode; what came before it is recorded.
                        if self.link_mode and set(facts['link_modes'].values()) != {self.link_mode}:
                            raise EndTrial('link-mode-fallback')
                        facts['verified_samples'][side] = self.now
                if all(v is not None for v in facts['connected_samples'].values()):
                    self.phase = 'transfer'
                if stop is not None and stop():
                    raise EndTrial('stopped')
                if stop is None and all(a.done for a in apps.values()) and all(self.fed(s) for s in 'AB'):
                    raise EndTrial('complete')
                lost = [s for s in 'AB' if facts['connected_samples'][s] is not None and not self.linked[s]]
                if lost:
                    raise EndTrial('link-lost')
                if (self.ends[caller].disconnected_sample is not None
                        and facts['connected_samples'][caller] is None):
                    raise EndTrial('connect-failed')
                timed_out = next((e.terminal_type for e in self.ends.values() if e.terminal_type), None)
                if timed_out:
                    raise EndTrial(timed_out)
                if self.now >= limit:
                    self.clock.finish()
                    if any(apps[s].verified and facts['verified_samples'][s] is None for s in 'AB'):
                        continue
                    raise EndTrial('deadline')
                self.turn()
                self.step(limit)
        except EndTrial as end:
            facts['reason'] = end.reason
        except ProtocolEnd as end:
            facts.update(reason=end.kind, detail=self.broken)
        except HarnessFault:
            raise
        except Exception as error:
            if host_trouble(error):
                raise HarnessFault(f'{type(error).__name__}: {error}') from error
            if STOPPED:
                raise KeyboardInterrupt from error
            if killed := self.killed():
                raise HarnessFault(f'station {killed} was ended from outside: the run was stopped or the computer ran out of memory') from error
            facts.update(reason='station-fault', detail=f'{type(error).__name__}: {error}')
        facts['end_sample'] = self.now
        closed = facts['reason'] == 'link-lost' or any(e.disconnected_sample is not None or e.terminal_type
                                                        for e in self.ends.values())
        facts['delivery_diagnosis'] = {f'{other(s)}->{s}': c.diagnosis(start=start, end=self.now, closed=closed)
                                       for s, c in self.checks.items() if c.payload.size or c.received}
        self.note('CALL-END', reason=facts['reason'])
        return facts

    def hang_up(self, side, *, limit_seconds=120, quiet_seconds=5):
        self.phase = 'close'
        self.iss = None
        start = self.now
        self.stray = dict(A=0, B=0)
        facts = dict(request_sample=None, clean=False, status='already-down')
        if any(self.linked.values()):
            who = side if self.linked[side] else other(side)
            facts['request_sample'] = self.command(who, 'DISCONNECT')
            limit = self.now+round(limit_seconds*RATE)
            while any(self.linked.values()) and self.now < limit:
                self.step(limit)
            facts['status'] = 'not-closed' if any(self.linked.values()) else 'closed'
            facts['clean'] = facts['status'] == 'closed'
        facts['seconds'] = (self.now-start)/RATE
        self.advance(self.now+round(quiet_seconds*RATE))
        facts['stray_bytes'] = dict(self.stray)
        return facts

    def killed(self):
        gone = []
        for side in self.ends:
            _, process = endpoint_owner(self.ends[side])
            if process is None:
                continue
            untouched = process.returncode is None
            if not untouched:
                status = portable.exit_status(process)
            elif wait_unreaped(process.pid, 2):
                status = portable.unreaped_status(process)
            else:
                continue
            if status == -portable.SIGKILL or untouched and status in (-signal.SIGTERM, -signal.SIGINT):
                gone.append(side)
        return ' and '.join(gone)

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self.stack.close()
        finally:
            self.bench.close()
        from interop_ipc import worker_ok
        for side, end in self.ends.items():
            owner, process = endpoint_owner(end)
            if owner is not None:
                row = dict(getattr(owner, 'cleanup_result', None) or {}, returncode=process.returncode, cleanup_status=end.cleanup_status)
                self.workers[side] = dict(row, ok=bool(worker_ok(row)))

    def receipt(self):
        return dict(simulated_samples=self.now, wall_seconds=time.monotonic()-self.began,
                    transmit={s: b.receipt() for s, b in self.bursts.items()},
                    channels={'A->B': self.bench.ab.receipt(), 'B->A': self.bench.ba.receipt()},
                    audio_sha256={k: h.hexdigest() for k, h in self.audio.items()}, workers=self.workers,
                    pactor_states={s: e.pactor_state for s, e in self.ends.items()} if self.pactor else None,
                    delivered_levels={s: sorted(map(str, e.delivered_levels)) for s, e in self.ends.items()}
                    if self.pactor else None,
                    link_spans={s: e.link_spans for s, e in self.ends.items()} if self.pactor else None)
