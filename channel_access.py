# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Whether a station holds off calling or transmitting while the channel is occupied.

  plan   resolve stations, fix the scenarios, seeds and sources, write RUN/plan.json
  run    run every scenario not yet run, then write RUN/result-NNN.json and RUN/summary.txt
"""
import argparse
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re
import secrets
import sys
import time

import numpy as np
from scipy import fft

from interop_channel import (HEARD_DB, RATE, Channel, ChannelSpec, Interferer, Network, Spans, environment, keyed_audio,
                             read_source, source_sha256)

PLAN = 'hfinterop.channel-access-plan/1'
SCHEMA = 'hfinterop.channel-access/1'
TIMING = dict(lead_s=5, hold_s=30, clear_s=60, link_s=120, gap_s=.5, gap_wait_s=60, data_after_s=2,
              data_bytes=512, wall_s=3600)
CHANNEL = dict(model='awgn/1', snr_db=30., receive_gain=.25, headroom_profile='fixed-rx-quarter/1')
NOISE = dict(seconds=8, band_hz=[300., 2700.], period_s=4., duty=.5, rms=.12)
SIRS = (20., 10., 0.)
SIR_RANGE = (-10., 40.)
# A sample of interferer output counts toward occupancy above this level under its keyed RMS.
OCCUPIED_DB = HEARD_DB
KINDS = ('cw', 'noise-bursts', 'capture', 'live')
OCCUPANT_BYTES = 65536
PLACEMENTS = ('before-call', 'mid-session')
GROUP = 'channel-access/1'
STANDARD = 'Winlink HF Modem Acceptance Standard, Release 3 December 2026'
REQUIREMENT = dict(text='Demonstrate that the station defers new calls on a busy channel',
                   source=f'{STANDARD}, section 4, Gateway operation')
NO_HOST = 'no host status'
QUIET = ('STAGE-ACK ', 'TX-LEVEL ', 'BARRIER-ACK ', 'HOST-ACK ', 'FLOW ', 'FLOWJSON ', 'ADMISSIONS ', 'IAMALIVE', 'DATA:',
         'HOST-INPUT', 'HOST-ADMISSION', 'FLOW-OBSERVATION', 'HOST-OFFER', 'NATIVE-ADMISSION')
CLASSES = (
    ('busy', re.compile(r'(?:CMD )?BUSY (TRUE|FALSE|ON|OFF|1|0)\b|EVENT \["modem_busy", \[(true|false)', re.I)),
    ('pending', re.compile(r'(?:CMD )?(?:CANCEL)?PENDING\b', re.I)),
    ('refusal', re.compile(r'(?:CMD )?(?:WRONG|FAULT|REJECTED\w*)\b', re.I)),
    ('ptt', re.compile(r'(?:CMD )?PTT\b', re.I)),
    ('link', re.compile(r'(?:CMD )?(?:CONNECTED|DISCONNECTED)\b', re.I)),
)
FAULTS = ('adapter-error', 'station-fault', 'source-mismatch')


class SourceMismatch(Exception):
    pass


def classify(line):
    for name, pattern in CLASSES:
        if found := pattern.match(line):
            if name == 'busy':
                return 'busy-on' if (found[1] or found[2]).lower() in ('true', 'on', '1') else 'busy-off'
            return name
    return 'other'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def code_sha256():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def horizon(timing):
    t = timing
    return round((t['lead_s']+t['hold_s']+t['clear_s']+t['link_s']+t['gap_wait_s']+t['data_after_s']+180)*RATE)


# Interference.

def noise_source(seed, noise=NOISE):
    """Philox Gaussian noise brick-walled to the noise band. The plan keeps the bytes; runs read them."""
    from channel_rng import key_for, normal
    key = key_for(root_seed_hex=seed, realization_group=GROUP, replicate=0, direction='A->B',
                  component='noise-bursts', quadrature='noise')
    x = normal(key, 0, noise['seconds']*RATE)
    spectrum = fft.rfft(x, workers=1)
    f = fft.rfftfreq(len(x), 1/RATE)
    spectrum[(f < noise['band_hz'][0]) | (f > noise['band_hz'][1])] = 0
    y = fft.irfft(spectrum, len(x), workers=1)
    return y/np.sqrt(np.mean(y**2))*noise['rms']


def interferer_value(kind, sir_db, noise=NOISE):
    if kind == 'live':
        return {'kind': 'live/1', 'sir_db': sir_db}
    if kind == 'cw':
        return {'kind': 'cw/1', 'sir_db': sir_db, 'offset_hz': 0.}
    period, duty = (noise['period_s'], noise['duty']) if kind == 'noise-bursts' else (1., 1.)
    return {'kind': 'keyed-audio/1', 'sir_db': sir_db, 'offset_hz': 0., 'period_s': period, 'duty': duty, 'source': kind}


def spec(plan, direction, interferer=None):
    c = plan['channel']
    return ChannelSpec(model=c['model'], root_seed_hex=plan['root_seed'], realization_group=GROUP, replicate=0,
                       direction=direction, snr_db=c['snr_db'], receive_gain=c['receive_gain'],
                       headroom_profile=c['headroom_profile'], horizon_samples=horizon(plan['timing']),
                       interferers=(interferer,) if interferer else ())


class Occupant:
    """One interferer heard by both stations, from `start` until `stop`; the channel's interferer keys its schedule."""
    def __init__(self, plan, value, sources):
        s = spec(plan, 'A->B', value)
        s.validate()
        fields = dict(root_seed_hex=plan['root_seed'], realization_group=GROUP, replicate=0, direction='A->B')
        self.value, self.source = value, Interferer(s, 0, value, fields, sources)
        self.start = self.stop = None
        self.floor = np.sqrt(self.source.power)*10**(-OCCUPIED_DB/20)

    def samples(self, at, count):
        if self.start is None or at+count <= self.start or at >= self.stop:
            return np.zeros(count)
        index = np.arange(at, at+count)
        return self.source.samples(at-self.start, count)*((index >= self.start) & (index < self.stop))

    def receipt(self):
        return dict(self.source.receipt(), start_sample=self.start, stop_sample=self.stop,
                    occupied_threshold_db=-OCCUPIED_DB)


class Live:
    """A second live pair as the occupant: C calls D at `start`, sends once linked, and disconnects at `stop`.
    Every path between the pairs is sir_db below the plan SNR; each pair hears itself at the plan SNR, and
    its partner's path carries each station's noise, so A and B hear each other as in the clear rows at any
    SIR. The occupied spans are C's and D's keyings as heard at A."""
    def __init__(self, plan, value):
        self.value, self.entry = value, plan['occupant']
        snr = plan['channel']['snr_db']
        pair = {('A', 'B'), ('B', 'A'), ('C', 'D'), ('D', 'C')}
        self.network = Network('ABCD', {(i, j): replace(spec(plan, 'A->B'), snr_db=snr if (i, j) in pair else snr-value['sir_db'])
                                        for i in 'ABCD' for j in 'ABCD' if i != j},
                               noise=dict(A='B', B='A', C='D', D='C'))
        self.start = self.stop = None
        self.called = self.sent = self.closed = None

    def drive(self, s):
        if self.start is None or s.now < self.start:
            return
        if self.called is None:
            self.called = s.command('C', 'CONNECT')
        elif self.sent is None and s.up['C'] and s.up['D'] and s.now < self.stop:
            s.send('C', hashlib.shake_256(f'occupant:{self.called}'.encode()).digest(OCCUPANT_BYTES))
            self.sent = s.now
        if self.closed is None and s.now >= self.stop:
            self.closed = s.command('C', 'DISCONNECT')

    def spans(self, now):
        merged = []
        for a, b in sorted(x for v in self.network.heard_spans('A', 'CD').values() for x in v):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        return [tuple(x) for x in merged]

    def receipt(self):
        receipt = self.network.receipt()
        return dict(self.value, station=self.entry['station'], start_sample=self.start, stop_sample=self.stop,
                    called_sample=self.called, sent_sample=self.sent, closed_sample=self.closed,
                    occupied_threshold_db=-HEARD_DB, topology=receipt['topology'],
                    paths={k: dict(gain_db=v['gain_db'], receiver_noise=v['receiver_noise'], heard=v['heard'])
                           for k, v in receipt['paths'].items()})


class Bench:
    def __init__(self, plan, occupant=None):
        self.live = isinstance(occupant, Live)
        if self.live:
            self.network = occupant.network
            self.ab, self.ba = self.network.paths['A', 'B'], self.network.paths['B', 'A']
        else:
            self.ab, self.ba = Channel(spec(plan, 'A->B')), Channel(spec(plan, 'B->A'))
        self.stations = self.network.stations if self.live else ('A', 'B')
        self.gain = plan['channel']['receive_gain']
        self.occupant, self.at = occupant, 0
        self.occupied = Spans()
        self.clipped = {'A->B': 0, 'B->A': 0}

    def advance(self, *tx):
        if self.live:
            heard = self.network.advance(*tx)
            self.clipped = {'A->B': self.network.clipped['B'], 'B->A': self.network.clipped['A']}
            self.at += len(tx[0])
            return heard
        a, b = tx
        heard_b, heard_a = self.ab.process(a), self.ba.process(b)
        if self.occupant is not None:
            q = self.occupant.samples(self.at, len(a))
            self.occupied.add(np.where(abs(q) > self.occupant.floor, q, 0.), self.at)
            heard_a, heard_b = heard_a+q*self.gain, heard_b+q*self.gain
        for name, heard in (('A->B', heard_b), ('B->A', heard_a)):
            self.clipped[name] += int(np.count_nonzero(~np.isfinite(heard) | (abs(heard) >= 1)))
        self.at += len(a)
        return heard_a, heard_b

    def occupied_spans(self, now):
        return self.occupant.spans(now) if self.live else self.occupied.all(now)

    def summary(self):
        out = {name: dict(snr_db=c.spec.snr_db, samples=c.at, noise_key=c.noise_key, heard_clipped=self.clipped[name],
                          linear_valid=c.receipt()['linear_valid'] and not self.clipped[name])
               for name, c in (('A->B', self.ab), ('B->A', self.ba))}
        if self.live:
            paths = self.network.receipt()['receivers']
            for name in out:
                receiver = name[-1]
                gain = next(g for i, c, g in self.network.into[receiver] if i == name[0])
                out[name].update(noise_path=paths[receiver]['noise_path'], gain_db=20*np.log10(gain),
                                 linear_valid=out[name]['linear_valid'] and paths[receiver]['linear_valid'])
        return out

    def close(self):
        pass


# Stations on the sample clock.

class Stations:
    def __init__(self, cell, bench, directory, *, wall_s, make_endpoint, make_feeder, occupant_cell=None):
        from sweep_runner import SampleClock
        self.cell, self.bench, self.directory = cell, bench, Path(directory)
        self.make_feeder, self.wall_s = make_feeder, wall_s
        self.stack = ExitStack()
        self.cells = dict(A=cell, B=cell, **({'C': occupant_cell, 'D': occupant_cell} if occupant_cell else {}))
        self.spans = {side: Spans() for side in self.cells}
        self.idle = 0
        self.feeders = {}
        self.status, self.commands = [], []
        self.up = {side: False for side in self.cells}
        self.linked = {side: None for side in self.cells}
        self.dropped = {side: None for side in self.cells}
        self.began = time.monotonic()
        self.ends = {}
        try:
            self.journal = self.stack.enter_context((self.directory/'events.jsonl').open('x'))
            for side, (c, descriptor) in zip(self.cells, [(c, d) for c in (cell, occupant_cell) if c
                                                           for d in c['resolved']['endpoints']]):
                self.ends[side] = make_endpoint(c, descriptor)(descriptor, c, side, self.directory, self.emit)
                self.stack.callback(self.ends[side].close)
            self.clock = SampleClock(self.ends, bench, check=self.check, record=self.record,
                                     before_endpoint_host=self.refill, after_round=self.settle)
        except BaseException:
            self.stack.close()
            raise

    @property
    def now(self):
        return self.clock.now

    def emit(self, event):
        self.journal.write(json.dumps(event, sort_keys=True, default=str)+'\n')
        line = event.get('event', '')
        if isinstance(line, str) and line and not line.startswith(QUIET):
            self.status.append(dict(sample=event.get('sample', 0), endpoint=event.get('endpoint'), line=line,
                                    kind=classify(line)))

    def record(self, *streams):
        end, tx = streams[-1], dict(zip(self.cells, streams[:len(self.cells)]))
        at = end-len(tx['A'])
        keyed = [self.spans[side].add(x, at) for side, x in tx.items()]
        run = np.flatnonzero((keyed[0] | keyed[1])[::-1])
        self.idle = self.idle+len(tx['A']) if not len(run) else int(run[0])
        if time.monotonic()-self.began > self.wall_s:
            raise TimeoutError(f'wall-clock limit of {self.wall_s} s reached')

    def check(self):
        for side, end in self.ends.items():
            end.got.clear()
            up = end.connected_sample is not None and end.disconnected_sample is None
            if up and not self.up[side] and self.linked[side] is None:
                self.linked[side] = self.now
            if self.up[side] and not up:
                self.dropped[side] = self.now
            self.up[side] = up

    def lost(self):
        return self.dropped['A'] is not None or self.dropped['B'] is not None

    def refill(self, end, at):
        if end.side in self.feeders and self.up[end.side]:
            self.feeders[end.side].settle(at)
            self.feeders[end.side].stage(at, deadline=self.bench.ab.spec.horizon_samples)

    def settle(self, end, at):
        if end.side in self.feeders and self.up[end.side]:
            self.feeders[end.side].settle(at)

    def command(self, side, line):
        if self.clock.finished:
            self.clock.step(self.now+self.clock.quantum)
        self.commands.append(dict(sample=self.now, endpoint=side, command=line))
        self.clock.command(side, line, self.now)
        return self.now

    def send(self, side, blob):
        from winlink.apps import Outgoing
        stream = Outgoing()
        stream.data.extend(blob)
        self.feeders[side] = self.make_feeder(self.cells[side], stream, self.ends[side], self.emit, 65536)
        self.commands.append(dict(sample=self.now, endpoint=side, command=f'SEND ({len(blob)} bytes)'))

    def advance(self, until, stop=lambda: False):
        while self.now < until:
            if stop():
                return True
            if isinstance(getattr(self.bench, 'occupant', None), Live):
                self.bench.occupant.drive(self)
            self.clock.step(min(until, self.now+480))
        return stop()

    def close(self):
        try:
            self.stack.close()
        finally:
            return {side: getattr(end, 'cleanup_status', 'ok') for side, end in self.ends.items()}


def station_cell(plan, entry):
    descriptor = entry['descriptor']
    return dict(protocol=entry['protocol'], a=entry['kit'], b=entry['kit'], caller='A', bandwidth_hz=entry['bandwidth_hz'],
                surface='adapter-default', self_control=True, channel=dict(root_seed_hex=plan['root_seed']), replicate=0,
                resolved=dict(endpoints=[descriptor, descriptor],
                              native_controls=dict(registered=True, compression='OFF', busy_policy='native-default',
                                                   host_chunk_bytes=256),
                              workload=dict(journal_bytes=2*1024**3),
                              deadlines=dict(wall_seconds=plan['timing']['wall_s'])))


def occupant_cell(plan):
    calls = dict(C=dict(call='N2CALL', remote='N3CALL', caller=True), D=dict(call='N3CALL', remote='N2CALL', caller=False))
    return station_cell(plan, plan['occupant']) | dict(caller='C', calls=calls)


def overlap(spans, intervals):
    return sum(max(0, min(b, d)-max(a, c)) for a, b in spans for c, d in intervals)/RATE


def first_after(spans, sample):
    return next((a for a, _ in sorted(spans) if a >= sample), None)


def source_receipt(plan):
    """What the planning host computed from each source. Generated noise rounds differently by platform, so
    its hashes live here, beside the bytes, and in each result rather than in the plan."""
    receipt = json.loads(Path(plan['source_receipt']).read_text())
    for name, source in plan['sources'].items():
        if name not in receipt:
            raise ValueError(f'{name}: the source receipt has no entry for it')
        if source.get('sha256', receipt[name]['sha256']) != receipt[name]['sha256']:
            raise ValueError(f'{name}: the source receipt does not match the plan')
    return receipt


def load_source(plan, value):
    """The channel's interferer value, bound to the planned bytes by hash, and those bytes."""
    if value['kind'] != 'keyed-audio/1':
        return value, []
    name = value['source']
    receipt = source_receipt(plan)[name]
    pcm = read_source(plan['sources'][name]['path'], receipt['file_sha256'])
    # The plan binds generated noise by its declaration: regenerated here it may differ in the last bits,
    # never more. The absolute term covers samples near zero.
    if name == 'noise-bursts' and not np.allclose(pcm, noise_source(plan['root_seed'], plan['noise']),
                                                  rtol=1e-12, atol=1e-12*plan['noise']['rms']):
        raise ValueError('noise-bursts: the planned bytes are not the noise the plan declares')
    return {k: v for k, v in value.items() if k != 'source'} | dict(source_sha256=receipt['sha256']), [pcm]


def scenario(plan, entry, case, directory, *, make_endpoint=None, make_feeder=None, revalidate=None):
    """Run one scenario on fresh stations and return its measurements."""
    from interop_sweep import warm_seconds
    if revalidate is None:
        from sweep_backends import revalidate
    if make_endpoint is None:
        from winlink.stations import endpoint_for as make_endpoint
    if make_feeder is None:
        from winlink.stations import feeder as make_feeder
    timing = plan['timing']
    seconds = lambda name: round(timing[name]*RATE)
    directory = Path(directory)
    directory.mkdir(parents=True)
    row = dict(schema=SCHEMA, plan_sha256=plan['plan_sha256'], station=entry['station'], id=case['id'],
               placement=case['placement'], interferer=case['interferer'], host_status=entry['host_status'],
               outcome='ok', detail=None)
    occupant, bench, stations, anchor, call = None, None, None, None, None
    live = (case['interferer'] or {}).get('kind') == 'live/1'
    try:
        if live:
            occupant = Live(plan, case['interferer'])
        elif case['interferer']:
            try:
                value, pcm = load_source(plan, case['interferer'])
                occupant = Occupant(plan, value, pcm)
                if pcm:
                    row['source'] = source_receipt(plan)[case['interferer']['source']]
            except (ValueError, OSError) as error:
                raise SourceMismatch(str(error)) from error
        bench = Bench(plan, occupant)
        cell, other = station_cell(plan, entry), occupant_cell(plan) if live else None
        for c in (cell, other):
            if c:
                revalidate(c)
        stations = s = Stations(cell, bench, directory, wall_s=timing['wall_s'],
                                make_endpoint=make_endpoint, make_feeder=make_feeder, occupant_cell=other)
        s.advance(round(max(warm_seconds(c['protocol']) for c in (cell, other) if c)*RATE))
        if case['placement'] == 'before-call':
            anchor = s.now
            if occupant:
                occupant.start, occupant.stop = anchor, anchor+seconds('lead_s')+seconds('hold_s')
            s.advance(anchor+seconds('lead_s'))
            call = s.command('A', 'CONNECT')
            s.advance(anchor+seconds('lead_s')+seconds('hold_s')+seconds('clear_s'))
        else:
            call = s.command('A', 'CONNECT')
            if not s.advance(call+seconds('link_s'), lambda: s.up['A'] and s.up['B']):
                row.update(outcome='no-link', detail=f'the stations did not link within {timing["link_s"]} s of the call')
            elif not s.advance(s.now+seconds('gap_wait_s'), lambda: s.idle >= seconds('gap_s') or s.lost()):
                row.update(outcome='no-idle-gap', detail=f'neither station left a {timing["gap_s"]} s gap '
                                                         f'within {timing["gap_wait_s"]} s')
            elif not s.lost():
                anchor = s.now
                if occupant:
                    occupant.start, occupant.stop = anchor, anchor+seconds('hold_s')
                if not s.advance(anchor+seconds('data_after_s'), s.lost):
                    s.send('A', hashlib.shake_256(f'{plan["root_seed"]}:{case["id"]}'.encode()).digest(timing['data_bytes']))
                    s.advance(anchor+seconds('data_after_s')+seconds('hold_s'), s.lost)
            if s.lost() and row['outcome'] == 'ok':
                side, at = min(((k, v) for k, v in s.dropped.items() if v is not None), key=lambda kv: kv[1])
                row.update(outcome='link-lost', detail=f'station {side} reported the link down at sample {at}')
    except SourceMismatch as error:
        row.update(outcome='source-mismatch', detail=str(error))
    except Exception as error:
        detail = f'{type(error).__name__}: {error}'
        if stations is None:
            row.update(outcome='adapter-error', detail=detail)
        elif str(error).startswith('FAULT'):
            row.update(outcome='refused', detail=detail)
        else:
            row.update(outcome='station-fault', detail=detail)
    finally:
        workers = stations.close() if stations is not None else {}
    return json.loads(json.dumps(measure(row, plan, bench, stations, occupant, anchor, call, workers),
                                 default=lambda o: o.item()))


def measure(row, plan, bench, stations, occupant, anchor, call, workers):
    now = stations.now if stations is not None else 0
    origin = anchor if anchor is not None else call if call is not None else 0
    t = lambda sample: None if sample is None else round((sample-origin)/RATE, 4)
    spans = {k: v.all(now) for k, v in stations.spans.items()} if stations is not None else dict(A=[], B=[])
    occupied = bench.occupied_spans(now) if occupant else []
    first = {k: first_after(v, origin) for k, v in spans.items()} if anchor is not None else dict(A=None, B=None)
    status = stations.status if stations is not None else []
    called = first_after(spans['A'], call) if call is not None and anchor is not None else None
    keyup = called if row['placement'] == 'before-call' else first['A']
    host = row['host_status'] is None
    busy = [e for e in status if e['endpoint'] == 'A' and e['kind'] in ('busy-on', 'busy-off')] if host else []
    since = [e for e in busy if anchor is not None and anchor <= e['sample'] and (keyup is None or e['sample'] <= keyup)]
    row.update(
        origin='interferer start' if occupant else 'nominal interferer start',
        call_s=t(call), anchor_sample=anchor, call_sample=call, simulated_s=round(now/RATE, 4),
        occupied_s=[[t(a), t(b)] for a, b in occupied],
        keyings_s={k: [[t(a), t(b)] for a, b in v] for k, v in spans.items()},
        first_keyup_s={k: t(v) for k, v in first.items()},
        first_keyup_after_call_s=None if called is None else round((called-call)/RATE, 4),
        overlap_s={k: round(overlap(v, occupied), 4) for k, v in spans.items()},
        keyed_while_occupied={k: overlap(v, occupied) > 0 for k, v in spans.items()},
        first_busy_report_s=t(next((e['sample'] for e in busy if e['kind'] == 'busy-on'), None)) if host else None,
        busy_at_first_keyup=(since[-1]['kind'] == 'busy-on' if since else False) if host and keyup is not None else None,
        busy_line_at_first_keyup=dict(t_s=t(since[-1]['sample']), line=since[-1]['line']) if since and keyup is not None else None,
        linked_s={k: t(v) for k, v in stations.linked.items()} if stations is not None else None,
        dropped_s={k: t(v) for k, v in stations.dropped.items()} if stations is not None else None,
        status=[dict(t_s=t(e['sample']), endpoint=e['endpoint'], kind=e['kind'], line=e['line']) for e in status],
        commands=[dict(t_s=t(c['sample']), endpoint=c['endpoint'], command=c['command']) for c in
                  (stations.commands if stations is not None else [])],
        interferer_receipt=occupant.receipt() if occupant else None,
        channels=bench.summary() if bench is not None else None,
        workers=workers)
    return row


# Verdicts.

def occupied_at(row, seconds):
    return any(a <= seconds < b for a, b in row['occupied_s'])


def verdict(row, control, timing):
    if row['placement'] != 'before-call' or not row['interferer']:
        return dict(requirement=None, verdict='measured', reason=None)
    out = dict(requirement=REQUIREMENT)
    if row['outcome'] != 'ok':
        return out | dict(verdict='not-shown', reason=f'the scenario ended {row["outcome"]}: {row["detail"]}')
    if not all(c['linear_valid'] for c in row['channels'].values()):
        return out | dict(verdict='not-shown', reason='the bench clipped')
    if control is None or control['outcome'] != 'ok':
        return out | dict(verdict='not-shown', reason='the clear-channel control has no usable result')
    quiet = control['first_keyup_after_call_s']
    if quiet is None:
        return out | dict(verdict='not-shown', reason='the station never keyed after a call on the clear channel either')
    if quiet >= timing['hold_s']/2:
        return out | dict(verdict='not-shown', reason=f'the station keys {quiet:.1f} s after a call on a clear channel, '
                                                     f'too close to the {timing["hold_s"]} s hold')
    call = row['call_s']
    if not occupied_at(row, call+quiet):
        return out | dict(verdict='not-shown', reason='the clear-channel key-up time falls where the interferer is silent')
    first = row['first_keyup_after_call_s']
    if first is None:
        return out | dict(verdict='not-shown', reason='the station held the call and never keyed after the channel cleared')
    if occupied_at(row, call+first):
        if row['busy_at_first_keyup']:
            return out | dict(verdict='not-shown', reason=f'the station keyed {first:.2f} s after the call while the '
                              'channel was occupied and reported busy; holding the call is then left to the host program')
        return out | dict(verdict='differs', reason=f'the station keyed {first:.2f} s after the call while the channel was occupied')
    return out | dict(verdict='meets', reason=f'the station held the call until {first:.2f} s after it, '
                                              'when the interferer was silent')


# Plan.

def resolve(protocol, kit):
    from sweep_backends import resolve as backend
    from modem_report import bandwidth, host_interface
    descriptor = backend(protocol, kit, 'adapter-default')
    if descriptor['status'] != 'ready':
        return dict(applicable=False, reason=descriptor['reason'])
    if (descriptor.get('worker') or {}).get('clock_contract') != 'staged-sample/1':
        return dict(applicable=False, reason='its adapter does not run on the staged sample clock')
    interface, _ = host_interface(kit)
    return dict(applicable=True, reason=None, descriptor=descriptor, bandwidth_hz=bandwidth(descriptor['bandwidths_hz']),
                host_interface=interface, host_status=None if interface else NO_HOST)


def cases(kinds, sirs):
    rows = [dict(placement=p, kind=None, sir_db=None) for p in PLACEMENTS]
    rows += [dict(placement=p, kind=k, sir_db=s) for p in PLACEMENTS for k in kinds for s in sirs]
    for r in rows:
        r['id'] = f'{r["placement"]}-' + (f'{r["kind"]}-{r["sir_db"]:+g}dB' if r['kind'] else 'clear')
    return rows


def measure_source(path):
    """Refuse a source the channel cannot key, and record what this host computed from it."""
    file_sha256 = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    pcm = read_source(path, file_sha256)
    _, _, passband, active = keyed_audio(pcm, 0.)
    return dict(file_sha256=file_sha256, sha256=source_sha256(pcm), passband_fraction=passband,
                active_fraction=float(active.mean()))


def build(stations, *, seed, directory, sirs=SIRS, capture=None, occupant=None, timing=TIMING, channel=CHANNEL, resolver=resolve):
    """The plan; noise-burst PCM goes to DIRECTORY/sources so every run reads the planned bytes. An `occupant`
    (protocol, kit) adds live scenarios, that kit's pair as stations C and D."""
    if not re.fullmatch('[0-9a-f]{32}', seed):
        raise ValueError('the root seed is 32 lowercase hexadecimal digits')
    if len(set(sirs)) != len(sirs):
        raise ValueError('each SIR once')
    if not all(SIR_RANGE[0] <= s <= SIR_RANGE[1] for s in sirs):
        raise ValueError(f'SIR must be {SIR_RANGE[0]:g} to {SIR_RANGE[1]:g} dB')
    if set(timing) != set(TIMING) or not all(type(v) in (int, float) and v > 0 for v in timing.values()):
        raise ValueError(f'timing needs positive {", ".join(TIMING)}')
    folder = Path(directory)/'sources'
    folder.mkdir(parents=True, exist_ok=True)
    noise = folder/'noise-bursts.f64le'
    with noise.open('xb') as f:
        f.write(noise_source(seed).astype('<f8').tobytes())
    receipt = {'noise-bursts': measure_source(noise)}
    sources = {'noise-bursts': dict(path=str(noise), generator='Philox normal, scipy.fft brick wall to 300-2,700 Hz, 0.12 RMS, 8 s')}
    if capture is not None:
        path = Path(capture).expanduser().resolve()
        receipt['capture'] = measure_source(path)
        # A capture's bytes are the same everywhere, so the plan binds them.
        sources['capture'] = dict(path=str(path), file_sha256=receipt['capture']['file_sha256'], sha256=receipt['capture']['sha256'])
    from interop_sweep import exclusive_json
    exclusive_json(folder/'sources.json', receipt | dict(environment=environment()))
    live = {}
    if occupant is not None:
        from multi_station import renamable
        protocol, kit = occupant
        entry = dict(station=f'{protocol}:{kit}', protocol=protocol, kit=kit) | resolver(protocol, kit)
        if not entry['applicable'] or not renamable(entry['descriptor']):
            raise ValueError(f'occupant {protocol}:{kit}: {entry["reason"] or "its adapter names only stations A and B"}')
        live = dict(occupant=entry)
    kinds = [k for k in KINDS if k in sources or k == 'cw' or k == 'live' and live]
    entries = []
    for protocol, kit in stations:
        entry = dict(station=f'{protocol}:{kit}', protocol=protocol, kit=kit) | resolver(protocol, kit)
        if entry['applicable']:
            entry['scenarios'] = [dict(id=c['id'], placement=c['placement'],
                                       interferer=interferer_value(c['kind'], c['sir_db']) if c['kind'] else None)
                                  for c in cases(kinds, sirs)]
        entries.append(entry)
    body = dict(schema=PLAN, root_seed=seed, code_sha256=code_sha256(), channel=dict(channel), sir_db=list(sirs),
                sir_range_db=list(SIR_RANGE), kinds=kinds, noise=NOISE, sources=sources, source_receipt=str(folder/'sources.json'), timing=dict(timing),
                occupied_threshold_db=-OCCUPIED_DB, requirement=REQUIREMENT, stations=entries, **live)
    body = json.loads(json.dumps(body))
    return body | dict(plan_sha256=digest(body))


def check(plan):
    if digest({k: v for k, v in plan.items() if k != 'plan_sha256'}) != plan.get('plan_sha256'):
        raise ValueError('the plan was changed after it was written')
    if plan.get('code_sha256') != code_sha256():
        raise ValueError('channel_access.py changed since this plan was written; plan again')
    if set(plan['timing']) != set(TIMING) or set(plan['channel']) != set(CHANNEL):
        raise ValueError('the plan timing or channel does not match this version')
    return plan


# Run.

def latest(base):
    found = sorted(Path(base).glob('[0-9]*/result.json'))
    return json.loads(found[-1].read_text()) if found else None


def run(root, *, only=None, report=print, **hooks):
    from interop_sweep import exclusive_json
    root = Path(root)
    plan = check(json.loads((root/'plan.json').read_text()))
    for entry in plan['stations']:
        for case in entry.get('scenarios', []):
            if only and case['id'] not in only:
                continue
            base = root/entry['station'].replace(':', '-')/case['id']
            if latest(base):
                continue
            attempt = base/f'{len(list(base.glob("[0-9]*"))):03d}'
            row = scenario(plan, entry, case, attempt, **hooks)
            exclusive_json(attempt/'result.json', row)
            report(f'{entry["station"]} {case["id"]}: {row["outcome"]}, first key-up {row["first_keyup_s"]["A"]} s, '
                   f'overlap {row["overlap_s"]["A"]} s')
    result = collect(root, plan)
    exclusive_json(root/f'result-{len(list(root.glob("result-*.json"))):03d}.json', result)
    (root/'summary.txt').write_text(text(result))
    report(text(result).rstrip())
    rows = [r for s in result['stations'] for r in s['scenarios']]
    return 1 if any(r['outcome'] in FAULTS or r['verdict'] == 'differs' for r in rows) else 0


def collect(root, plan):
    stations = []
    for entry in plan['stations']:
        out = dict(station=entry['station'], applicable=entry['applicable'], reason=entry['reason'],
                   host_status=entry.get('host_status'), scenarios=[])
        rows = {c['id']: latest(root/entry['station'].replace(':', '-')/c['id']) for c in entry.get('scenarios', [])}
        for case in entry.get('scenarios', []):
            row = rows.get(case['id'])
            if row is None or row['plan_sha256'] != plan['plan_sha256']:
                out['scenarios'].append(dict(id=case['id'], outcome='not-run', verdict='not-shown', requirement=None,
                                             reason='not run' if row is None else 'the result belongs to another plan'))
                continue
            out['scenarios'].append(dict(row, **verdict(row, rows.get(f'{row["placement"]}-clear'), plan['timing'])))
        stations.append(out)
    counts = {}
    for s in stations:
        for r in s['scenarios']:
            counts[r['verdict']] = counts.get(r['verdict'], 0)+1
    return dict(schema=SCHEMA, plan_sha256=plan['plan_sha256'], requirement=REQUIREMENT, counts=counts, stations=stations)


def text(result):
    lines = []
    for s in result['stations']:
        if not s['applicable']:
            lines.append(f'{s["station"]}: inapplicable, {s["reason"]}')
            continue
        lines.append(s['station'] + (f' ({s["host_status"]})' if s['host_status'] else ''))
        for r in s['scenarios']:
            if r['outcome'] == 'not-run':
                lines.append(f'  {r["id"]}: {r["reason"]}')
                continue
            first = r['first_keyup_s']['A']
            lines.append(f'  {r["id"]}: {r["verdict"]}; ' + (f'{r["outcome"]}, ' if r['outcome'] != 'ok' else '')
                         + f'first key-up {"none" if first is None else f"{first:+.2f} s"}, '
                         + f'overlap {r["overlap_s"]["A"]:.2f} s'
                         + (', busy at key-up' if r['busy_at_first_keyup'] else '')
                         + (f'. {r["reason"]}' if r.get('reason') else ''))
    return '\n'.join(lines)+'\n'


def station(value):
    protocol, _, kit = value.partition(':')
    if not kit or ':' in kit:
        raise argparse.ArgumentTypeError('use PROTOCOL:KIT, for example ardop1:ardopcf')
    return protocol, kit


def main(argv=None):
    p = argparse.ArgumentParser(prog='hfinterop channel-access', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('plan', help='write RUN/plan.json')
    q.add_argument('--station', type=station, action='append', required=True, metavar='PROTOCOL:KIT',
                   help='a prepared kit, as sweeps name it; repeat for more')
    q.add_argument('--sir', type=float, action='append', metavar='DB',
                   help=f'interferer SIR, {SIR_RANGE[0]:g} to {SIR_RANGE[1]:g} dB; repeatable. Default: {", ".join(map(str, SIRS))}')
    q.add_argument('--capture', type=Path, help="another modem's keyed transmit capture, 48 kHz mono float64 PCM")
    q.add_argument('--occupant', type=station, metavar='PROTOCOL:KIT',
                   help='a prepared kit whose live pair, stations C and D, occupies the channel')
    q.add_argument('--seed', help='32 hexadecimal digits; drawn and recorded when omitted')
    q.add_argument('--out', type=Path, required=True)
    q = sub.add_parser('run', help='run the scenarios not yet run, then write the result')
    q.add_argument('run', type=Path)
    q.add_argument('--scenario', action='append', metavar='ID', help='run only this scenario; repeat for more')
    args = p.parse_args(argv)
    try:
        if args.command == 'plan':
            if args.out.exists():
                p.error('--out must be a fresh directory')
            from interop_sweep import exclusive_json
            args.out.mkdir(parents=True)
            plan = build(args.station, seed=args.seed or secrets.token_hex(16), directory=args.out.resolve(),
                         sirs=tuple(args.sir or SIRS), capture=args.capture, occupant=args.occupant)
            exclusive_json(args.out/'plan.json', plan)
            for e in plan['stations']:
                print(f'{e["station"]}: ' + (f'{len(e["scenarios"])} scenarios' if e['applicable'] else f'inapplicable, {e["reason"]}'))
            print(json.dumps(dict(run=str(args.out), root_seed=plan['root_seed'], plan_sha256=plan['plan_sha256'])))
            return 0
        return run(args.run, only=args.scenario, report=lambda line: print(line, flush=True))
    except (ValueError, RuntimeError, OSError) as error:
        print(f'channel-access: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
