# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Declared sound-card faults at the station seams: dropouts, sample slips and underruns.

A seam is one station's TX output (`tx-a`, `tx-b`) or RX input (`rx-a`, `rx-b`),
counted in that station's own samples. Times are realized at plan expansion, so
the plan hash covers every fault sample. A seam with no faults is untouched.
"""
import numpy as np

if __package__:
    from .channel_rng import MASK, key_for, philox
else:
    from channel_rng import MASK, key_for, philox

RATE = 48000
SEAMS = ('tx-a', 'tx-b', 'rx-a', 'rx-b')
KINDS = ('dropout', 'slip', 'underrun')
MAX_DELETED = 480


def declare(faults):
    """Canonical declarations; each entry is explicit (`at_seconds`) or seeded (`count`, `window_seconds`)."""
    if not isinstance(faults, list) or not faults:
        raise ValueError('faults must be a nonempty list')
    out = []
    for fault in faults:
        fault = dict(fault)
        kind, seam = fault.pop('kind', None), fault.pop('seam', None)
        if kind not in KINDS or seam not in SEAMS:
            raise ValueError(f'fault kind must be one of {KINDS} at a seam in {SEAMS}')
        if kind == 'underrun' and not seam.startswith('tx'):
            raise ValueError('an underrun inserts silence into a TX seam')
        entry = dict(kind=kind, seam=seam)
        if kind == 'slip':
            samples = fault.pop('samples', None)
            if type(samples) is not int or not samples or abs(samples) > 480:
                raise ValueError('a slip inserts (+) or deletes (-) 1..480 samples')
            entry['samples'] = samples
        else:
            ms = fault.pop('ms', None)
            if type(ms) not in (int, float) or not 0 < ms <= 10000 or round(ms*RATE/1000) < 1:
                raise ValueError(f'{kind} needs 0 < ms <= 10000')
            entry['ms'] = float(ms)
        repeat = fault.pop('repeat', 1)
        if type(repeat) is not int or not 1 <= repeat <= 1000:
            raise ValueError('repeat must be 1..1000')
        entry['repeat'] = repeat
        if repeat > 1:
            every = fault.pop('every_ms', None)
            if type(every) not in (int, float) or not 0 < every <= 600000:
                raise ValueError('a repeated fault needs every_ms')
            entry['every_ms'] = float(every)
        if 'at_seconds' in fault:
            at = fault.pop('at_seconds')
            if type(at) not in (int, float) or not 0 <= at < 86400:
                raise ValueError('at_seconds must be 0..86400')
            entry['at_seconds'] = float(at)
        else:
            count, window = fault.pop('count', None), fault.pop('window_seconds', None)
            if type(count) is not int or not 1 <= count <= 1000:
                raise ValueError('declare at_seconds, or a seeded count of 1..1000 with window_seconds')
            if (not isinstance(window, (list, tuple)) or len(window) != 2 or
                    any(type(v) not in (int, float) for v in window) or not 0 <= window[0] < window[1] < 86400):
                raise ValueError('window_seconds must be [start, end) seconds')
            entry.update(count=count, window_seconds=[float(v) for v in window])
        if fault:
            raise ValueError(f'unknown fault fields: {sorted(fault)}')
        out.append(entry)
    return out


def uniforms(key, count):
    words = np.frombuffer(bytes.fromhex(key), dtype='<u4').astype(np.uint64)
    index = np.arange(count, dtype=np.uint64)
    counter = np.stack((index & MASK, index >> np.uint64(32), np.full(count, words[2]), np.full(count, words[3])), axis=-1)
    return (philox(counter, words[:2])[:, 0].astype(float)+.5)/4294967296.


def span(fault):
    """Samples one declared fault occupies, its repeats included."""
    length = abs(fault['samples']) if fault['kind'] == 'slip' else round(fault['ms']*RATE/1000)
    return round(fault.get('every_ms', 0)*RATE/1000)*(fault['repeat']-1)+length


def expand_fault(fault, index, start):
    length = fault['samples'] if fault['kind'] == 'slip' else round(fault['ms']*RATE/1000)
    every = round(fault.get('every_ms', 0)*RATE/1000)
    return [dict(kind=fault['kind'], seam=fault['seam'], start=start+r*every, samples=length, declaration=index)
            for r in range(fault['repeat'])]


def overlaps(events):
    events = sorted(events, key=lambda e: (SEAMS.index(e['seam']), e['start']))
    return next((b for a, b in zip(events, events[1:])
                 if a['seam'] == b['seam'] and b['start'] < a['start']+abs(a['samples'])), None)


def realize(declared, *, root_seed_hex, realization_group, replicate, horizon_samples):
    """Sample-exact events. Seeded starts are order statistics of indexed Philox uniforms
    over the window less the faults' own spans, so one declaration never overlaps itself;
    a draw that meets an earlier declaration on its seam is redrawn under the next attempt key.
    """
    events = []
    for index, fault in enumerate(declared):
        if 'at_seconds' not in fault:
            continue
        events.extend(expand_fault(fault, index, round(fault['at_seconds']*RATE)))
    clash = overlaps(events)
    if clash:
        raise ValueError(f'faults overlap on {clash["seam"]} at sample {clash["start"]}; space them apart')
    for index, fault in enumerate(declared):
        if 'at_seconds' in fault:
            continue
        n, width = fault['count'], span(fault)
        lo, hi = (round(v*RATE) for v in fault['window_seconds'])
        free = hi-lo-n*width
        if free < 0:
            raise ValueError(f'fault {index}: {n} faults of {width} samples do not fit their window')
        for attempt in range(64):
            key = key_for(root_seed_hex=root_seed_hex, realization_group=realization_group, replicate=replicate,
                          direction='A->B' if fault['seam'] in ('tx-a', 'rx-b') else 'B->A',
                          component=f'audio-fault/{index}/{attempt}', quadrature='uniform')
            offsets = np.sort(np.floor(free*uniforms(key, n)).astype(int))
            drawn = [e for i, u in enumerate(offsets) for e in expand_fault(fault, index, lo+int(u)+i*width)]
            if overlaps(events+drawn) is None:
                events.extend(drawn)
                break
        else:
            raise ValueError(f'fault {index}: no draw clear of other faults on {fault["seam"]}; widen its window')
    events.sort(key=lambda e: (SEAMS.index(e['seam']), e['start'], e['declaration']))
    if any(e['start']+abs(e['samples']) > horizon_samples for e in events):
        raise ValueError('a fault extends past the session horizon')
    for seam in SEAMS:
        if preroll(events, seam) > MAX_DELETED:
            raise ValueError(f'{seam} deletes more than {MAX_DELETED} samples in total')
    return events


def preroll(events, seam):
    return sum(-e['samples'] for e in events if e['seam'] == seam and e['kind'] == 'slip' and e['samples'] < 0)


def plan_record(declared, channel):
    # Seeded times stay common to every channel model of a sweep: the key omits the model suffix.
    group = channel['realization_group'].removesuffix('/'+channel['model'])
    events = realize(declared, root_seed_hex=channel['root_seed_hex'], realization_group=group,
                     replicate=channel['replicate'], horizon_samples=channel['horizon_samples'])
    return dict(identity='audio-faults/1', declared=declared, events=events,
                preroll_samples={seam: preroll(events, seam) for seam in SEAMS if any(e['seam'] == seam for e in events)})


class FaultLine:
    """One seam. Output length always equals input length.

    A dropout zeroes samples in place. An underrun inserts silence and a slip of
    +k inserts k repeats of the sample that follows; the stream then resumes where
    it stopped, so everything after plays later. A slip of -k skips k samples. The
    seam is delayed by the total deleted count from sample zero (leading silence),
    so a deletion never needs a sample that has not arrived.
    """
    def __init__(self, events):
        self.events = sorted(events, key=lambda e: e['start'])
        self.preroll = sum(-e['samples'] for e in self.events if e['kind'] == 'slip' and e['samples'] < 0)
        self.at = self.base = 0
        self.buffer = np.empty(0)

    def process(self, samples):
        x = np.asarray(samples, dtype=float)
        n = len(x)
        self.buffer = np.concatenate((self.buffer, x))
        j = np.arange(self.at, self.at+n)
        src = j-self.preroll
        silent = np.zeros(n, bool)
        for e in self.events:
            s, k = e['start'], e['samples']
            if s >= self.at+n:
                break
            if e['kind'] == 'dropout':
                silent |= (j >= s) & (j < s+k)
            elif k < 0:
                src = np.where(j >= s, src-k, src)
            else:
                # Hold the resuming source index through the insertion.
                src = np.where(j >= s+k, src-k, np.where(j >= s, src-(j-s), src))
                if e['kind'] == 'underrun':
                    silent |= (j >= s) & (j < s+k)
        live = src >= 0
        if np.any(src[live] < self.base) or np.any(src >= self.base+len(self.buffer)):
            raise ValueError('fault line source outside its buffer')
        y = np.zeros(n)
        y[live] = self.buffer[src[live]-self.base]
        y[silent] = 0
        self.at += n
        if n:
            keep = max(self.base, int(src[-1]))
            self.buffer, self.base = self.buffer[keep-self.base:], keep
        return y

    def receipt(self):
        applied = [e for e in self.events if e['start'] < self.at]
        shift = sum(e['samples'] for e in applied if e['kind'] != 'dropout')
        return dict(preroll_samples=self.preroll, samples=self.at, applied_events=len(applied),
                    pending_events=len(self.events)-len(applied), net_delay_samples=self.preroll+shift)


def lines(record):
    return {seam: FaultLine([e for e in record['events'] if e['seam'] == seam])
            for seam in SEAMS if any(e['seam'] == seam for e in record['events'])}
