# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Set and verify receive SNR on the modem's own audio."""
import math

import numpy as np

from winlink.channel import DELAY, RATE, RECEIVE_GAIN, REFERENCE_RMS, bench
from winlink.standard import SNR_TOLERANCE_DB

SEGMENT = 2*RATE
SAME_LEVEL_DB = .2
GOLDEN = (math.sqrt(5)-1)/2
DIRECTIONS = ('A->B', 'B->A')
FLUSH = RATE//4
NOISE_SAMPLES = 10*RATE
FADES = 256
MOST_FADES = 2048
MAX_ERROR_DB = .25
SET_BASE, VERIFY_BASE, NOISE_BASE = 10**6, 2*10**6, 3*10**6


def keyed_audio(streams, limit=600*RATE):
    parts, total = [], 0
    for x in streams:
        active = np.flatnonzero(x)
        if not len(active):
            continue
        gaps = np.flatnonzero(np.diff(active) > 960)
        starts = [active[0], *active[gaps+1]]
        ends = [*active[gaps], active[-1]]
        for lo, hi in zip(starts, ends):
            parts.append(x[lo:hi+1])
            total += hi+1-lo
    if not parts:
        raise ValueError('the clean transfers hold no transmit audio')
    return np.concatenate(parts)[:limit] if total > limit else np.concatenate(parts)


def segments(audio, count):
    ring = np.resize(audio, max(len(audio), SEGMENT)+SEGMENT)
    span = max(len(audio), SEGMENT)
    for i in range(count):
        at = int(i*GOLDEN % 1*span)
        yield ring[at:at+SEGMENT]


def received(pair, a, b):
    for i in range(0, len(a), 480):
        pair.advance(a[i:i+480], b[i:i+480])


def signal_power(audio, profile, *, seed, base, fades, most, backend):
    if profile == 'WGN':
        return [dict(mean_square=steady_power(audio, side, seed=seed, base=base, backend=backend), realizations=1,
                     standard_error_db=0.) for side in 'AB']
    powers = ([], [])
    pieces = (segments(audio['A'], most), segments(audio['B'], most))
    tail = np.zeros(DELAY+FLUSH)
    for i, (a, b) in enumerate(zip(*pieces)):
        pair = bench(profile, 0, seed=seed, replicate=base+i, horizon=SEGMENT+len(tail), noise=False, backend=backend)
        received(pair, np.concatenate((a, tail)), np.concatenate((b, tail)))
        for row, channel in zip(powers, (pair.ab, pair.ba)):
            row.append(channel.receipt()['measured']['signal_mean_square'])
        pair.close()
        if (i+1) % fades == 0 and max(map(error_db, powers)) <= MAX_ERROR_DB*.9:
            break
    return [dict(mean_square=float(np.mean(p)), realizations=len(p), standard_error_db=error_db(p)) for p in powers]


def steady_power(audio, side, *, seed, base, backend):
    x = np.concatenate([audio[side], np.zeros(DELAY+FLUSH)])
    pair = bench('WGN', 0, seed=seed, replicate=base, horizon=len(x), noise=False, backend=backend)
    received(pair, *((x, np.zeros(len(x))) if side == 'A' else (np.zeros(len(x)), x)))
    channel = pair.ab if side == 'A' else pair.ba
    value = channel.receipt()['measured']['signal_mean_square']
    pair.close()
    return value


def error_db(powers):
    return float(10/math.log(10)*np.std(powers, ddof=1)/math.sqrt(len(powers))/np.mean(powers))


def noise_power(snr, trim, *, seed, index, backend):
    pair = bench('WGN', snr, seed=seed, replicate=NOISE_BASE+index, horizon=NOISE_SAMPLES,
                 trim_db=tuple(trim), backend=backend)
    quiet = np.zeros(NOISE_SAMPLES)
    received(pair, quiet, quiet)
    values = [c.receipt()['measured'] for c in (pair.ab, pair.ba)]
    pair.close()
    return [v['noise_mean_square'] for v in values]


def within(rows):
    return set(rows) == {'A->B', 'B->A'} and all(
        abs(r['measured_db']-r['set_db']) <= SNR_TOLERANCE_DB and 0 <= r['standard_error_db'] <= MAX_ERROR_DB
        for r in rows.values())


def level_db(audio):
    return 10*math.log10(float(np.mean(audio[audio != 0]**2)))


class Calibration:
    def __init__(self, audio, *, seed, fades=FADES, most=MOST_FADES, backend='bench'):
        self.audio, self.seed, self.backend = audio, seed, backend
        self.fades, self.most = fades, most
        self.level = {sender: {s: level_db(x) for s, x in row.items()} for sender, row in audio.items()}
        self.by_role = max(abs(self.level['A'][s]-self.level['B'][s]) for s in 'AB') > SAME_LEVEL_DB
        self.roles = audio if self.by_role else {
            'AB': {s: np.concatenate([audio['A'][s], audio['B'][s]]) for s in 'AB'}}
        self.power = {}

    def measure(self, profiles, workers=1):
        jobs = {(role, profile, base): (self.roles[role], profile, dict(
            seed=self.seed, base=base, fades=self.fades, most=self.most, backend=self.backend))
            for role in self.roles for profile in profiles for base in (SET_BASE, VERIFY_BASE)}
        self.power = dict(zip(jobs, spread_out(jobs.values(), workers)))
        return self

    def shift(self, sender, station, level):
        if level is None:
            return 0.
        return level['sends' if station == sender else 'answers']-self.level[sender][station]

    def trims(self, sender, profile, level=None):
        role = sender if self.by_role else 'AB'
        return [round(10*math.log10(REFERENCE_RMS**2/s['mean_square'])-self.shift(sender, station, level), 1)+0.
                for station, s in zip('AB', self.power[role, profile, SET_BASE])]

    def finish(self, points, levels=None):
        levels = levels or {}
        result = dict(schema='hfinterop.winlink-calibration/3', tolerance_db=SNR_TOLERANCE_DB,
                      maximum_standard_error_db=MAX_ERROR_DB, reference_rms=REFERENCE_RMS, receive_gain=RECEIVE_GAIN,
                      root_seed=self.seed, backend=self.backend, by_role=self.by_role or bool(levels), level_db=self.level,
                      keyed_samples={sender: {s: len(x) for s, x in row.items()} for sender, row in self.audio.items()},
                      pilot_level_db=levels, trims=dict(A={}, B={}), points=[])
        index = 0
        for profile, snr in points:
            level, senders = levels.get(cell_name(profile, snr)), {}
            for sender in 'AB':
                index += 1
                dials = self.trims(sender, profile, level)
                noise = noise_power(snr, dials, seed=self.seed, index=index, backend=self.backend)
                verified = self.power[sender if self.by_role else 'AB', profile, VERIFY_BASE]
                rows = {}
                for direction, station, signal, floor, dial in zip(DIRECTIONS, 'AB', verified, noise, dials):
                    shift = self.shift(sender, station, level)
                    heard = signal['mean_square']*10**(shift/10)
                    measured = 10*math.log10(heard/floor)
                    rows[direction] = dict(set_db=snr, dialled_db=snr+dial, measured_db=measured, error_db=measured-snr,
                                           standard_error_db=signal['standard_error_db'], realizations=signal['realizations'],
                                           signal_mean_square=heard, noise_mean_square=floor,
                                           keyed_level_db=self.level[sender][station]+shift)
                senders[sender] = rows
                result['trims'][sender][cell_name(profile, snr)] = dict(zip(DIRECTIONS, dials))
            result['points'].append(dict(profile=profile, snr_db=snr, senders=senders, passed=all(map(within, senders.values()))))
        result['passed'] = all(p['passed'] for p in result['points'])
        return result


def cell_name(profile, snr):
    return f'{profile}{snr:+03d}'


def job(args):
    audio, profile, kw = args
    return signal_power(audio, profile, **kw)


def spread_out(jobs, workers):
    if workers < 2:
        return [job(j) for j in jobs]
    import multiprocessing
    with multiprocessing.get_context('spawn').Pool(workers) as pool:
        return pool.map(job, jobs, chunksize=1)
