# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Declared rig front ends at the station seams: IF filter, TX ALC, RX AGC and T/R timing.

TX: sound card, IF filter, ALC, key-up lead, PTT gate, channel.
RX: channel, IF filter, AGC, T/R mute, sound card.
Nothing here is random, and every parameter is in the plan record. Sound-card
clock error is the channel/2 station clock (`clock_a`, `clock_b`).
"""
from functools import lru_cache
import hashlib
import math

import numpy as np
from scipy import signal
from scipy.ndimage import maximum_filter1d

if __package__:
    from .interop_channel import Keyed
else:
    from interop_channel import Keyed

RATE = 48000
IDENTITY = 'rig-front-end/1'
WINDOW = 240
PTT_HANG = 480
FLOOR_DBFS = -240.
FLOOR = 10**(FLOOR_DBFS/20)
# Flush checks fall on absolute 10 ms boundaries, so they never depend on call sizes.
QUANTUM = 480

PROFILES = {
    'ideal/1': {},
    'data-wide/1': dict(
        filter=dict(design='chebyshev1-bandpass/1', order=4, ripple_db=.5, edges_hz=[200., 3000.], group_delay_spread_ms=5.87),
        alc=dict(threshold_dbfs=-10., ratio=2., attack_ms=2., release_db_per_s=50.),
        agc=dict(target_dbfs=-10., max_gain_db=6., range_db=20., attack_ms=5., hang_ms=0., decay_db_per_s=50.)),
    'ssb-narrow/1': dict(
        filter=dict(design='chebyshev1-bandpass/1', order=6, ripple_db=1., edges_hz=[300., 2700.], group_delay_spread_ms=11.64),
        alc=dict(threshold_dbfs=-14., ratio=4., attack_ms=1., release_db_per_s=20.),
        agc=dict(target_dbfs=-10., max_gain_db=20., range_db=60., attack_ms=1., hang_ms=250., decay_db_per_s=20.)),
}


def declare(value, stations=('A', 'B')):
    """Canonical per-station declaration, or None when every station is an ideal rig.

    Each station (`A`, `B`, or the declared `stations`) names a profile, or a table of `profile` with an optional
    `key_up_ms` and an optional `turnaround_ms`; a station left out is `ideal/1`.
    A declared `turnaround_ms`, 0 included, makes the station half duplex.
    """
    if not isinstance(value, dict) or not set(value) <= set(stations):
        raise ValueError(f'front_end maps stations {", ".join(stations)} to profiles')
    out = {}
    for side in stations:
        entry = value.get(side, 'ideal/1')
        entry = dict(profile=entry) if isinstance(entry, str) else dict(entry) if isinstance(entry, dict) else None
        if entry is None or entry.get('profile') not in PROFILES:
            raise ValueError(f'front_end {side}: profile must be one of {sorted(PROFILES)}')
        declared = dict(profile=entry.pop('profile'))
        for name in ('key_up_ms', 'turnaround_ms'):
            if name not in entry:
                continue
            ms = entry.pop(name)
            if type(ms) not in (int, float) or not 0 <= ms <= 1000:
                raise ValueError(f'front_end {side}: {name} must be 0..1000')
            if ms or name == 'turnaround_ms':
                declared[name] = float(ms)
        if entry:
            raise ValueError(f'front_end {side}: unknown fields {sorted(entry)}')
        if declared != dict(profile='ideal/1'):
            out[side] = declared['profile'] if len(declared) == 1 else declared
    return out or None


def resolve(entry):
    entry = dict(profile=entry) if isinstance(entry, str) else entry
    return dict(PROFILES[entry['profile']], profile=entry['profile'], key_up_ms=entry.get('key_up_ms', 0.),
                turnaround_ms=entry.get('turnaround_ms'))


def plan_record(declared):
    return dict(identity=IDENTITY, declared=declared,
                stations={side: resolve(entry) for side, entry in declared.items()},
                detector=dict(peak_window_samples=WINDOW, levels='peak dBFS'),
                keying=dict(ptt_hang_samples=PTT_HANG, source='sound-card TX samples, after pacing and audio faults',
                            gate='TX output is zero outside keyings'),
                flush=dict(floor_dbfs=FLOOR_DBFS, every_samples=QUANTUM))


@lru_cache(maxsize=None)
def sos(design, order, ripple_db, low, high):
    if design != 'chebyshev1-bandpass/1':
        raise ValueError('unknown filter design')
    return signal.cheby1(order, ripple_db, [low, high], btype='bandpass', output='sos', fs=RATE)


def filter_receipt(p):
    coefficients = sos(p['design'], p['order'], p['ripple_db'], *p['edges_hz'])
    return dict(p, sections=len(coefficients), coefficient_sha256=hashlib.sha256(coefficients.astype('<f8').tobytes()).hexdigest(),
                generation='scipy.signal.cheby1(order, ripple_db, edges_hz, bandpass, sos, fs=48000)')


class Filter:
    """Chebyshev type I bandpass: the order-N prototype through the lowpass-to-bandpass
    transform, bilinear at 48 kHz with prewarped edges, run as cascaded biquads.

    At each absolute QUANTUM boundary, a state that has decayed below FLOOR under
    input below FLOOR is zeroed, so tails stop at exact zero, never subnormals."""
    def __init__(self, p):
        self.sos = sos(p['design'], p['order'], p['ripple_db'], *p['edges_hz'])
        self.state = np.zeros((len(self.sos), 2))
        self.at, self.loudest = 0, 0.

    def process(self, x):
        x = np.asarray(x, dtype=float)
        out, lo = [], 0
        while lo < len(x):
            hi = min(len(x), lo+QUANTUM-(self.at+lo) % QUANTUM)
            piece = x[lo:hi]
            y, self.state = signal.sosfilt(self.sos, piece, zi=self.state)
            out.append(y)
            self.loudest = max(self.loudest, float(abs(piece).max()))
            if (self.at+hi) % QUANTUM == 0:
                if self.loudest < FLOOR and abs(self.state).max() < FLOOR:
                    self.state[:] = 0
                self.loudest = 0.
            lo = hi
        self.at += len(x)
        return np.concatenate(out) if out else np.zeros(0)


def trailing_max(a, h):
    """max(a[i-h+1:i+1]) for every i >= h-1."""
    return maximum_filter1d(a, h)[h//2:h//2+len(a)-h+1]


class Follower:
    """Gain reduction in dB from the peak level over a trailing window.

    The reduction curve maps that level to a target reduction; a higher target is
    taken at once, a lower one only as the held value decays at `decay_db_per_s`.
    A one-pole smoother with time constant `attack_ms` follows the held value.
    """
    def __init__(self, curve, attack_ms, decay_db_per_s, hold_samples=0):
        self.at = 0
        self.curve, self.span = curve, WINDOW+hold_samples
        self.history = np.zeros(self.span-1)
        self.step = decay_db_per_s/RATE
        self.alpha = -math.expm1(-1000/(attack_ms*RATE))
        self.top, self.state, self.held = -np.inf, np.zeros(1), 0.

    def run(self, x):
        n = len(x)
        a = np.concatenate((self.history, np.abs(x)))
        self.history = a[len(a)-len(self.history):]
        level = 20*np.log10(np.maximum(trailing_max(a, self.span), FLOOR))
        # Indexed in absolute samples, so the held value never depends on call sizes.
        index = np.arange(self.at, self.at+n, dtype=float)
        top = np.maximum.accumulate(np.concatenate(([self.top], self.curve(level)+self.step*index)))[1:]
        self.top = top[-1]
        held = top-self.step*index
        self.held = max(self.held, float(held.max()))
        r, self.state = signal.lfilter([self.alpha], [1, self.alpha-1], held, zi=self.state)
        return r

    def reduction(self, x):
        out, lo, x = [], 0, np.asarray(x, dtype=float)
        while lo < len(x):
            hi = min(len(x), lo+QUANTUM-self.at % QUANTUM)
            out.append(self.run(x[lo:hi]))
            self.at += hi-lo
            if self.at % QUANTUM == 0:
                # The smoother approaches a zero target only exponentially.
                if self.held == 0 and abs(self.state[0]) < FLOOR:
                    self.state[:] = 0
                self.held = 0.
            lo = hi
        return np.concatenate(out) if out else np.zeros(0)


class ALC:
    def __init__(self, p):
        t, slope = p['threshold_dbfs'], 1-1/p['ratio']
        self.follower = Follower(lambda level: np.maximum(level-t, 0)*slope, p['attack_ms'], p['release_db_per_s'])
        self.most = 0.

    def process(self, x):
        r = self.follower.reduction(x)
        if len(r):
            self.most = max(self.most, float(r.max()))
        return x*10**(-r/20)


class AGC:
    def __init__(self, p):
        top, span = p['max_gain_db']-p['target_dbfs'], p['range_db']
        self.gain = p['max_gain_db']
        self.follower = Follower(lambda level: np.clip(level+top, 0, span), p['attack_ms'], p['decay_db_per_s'],
                                 round(p['hang_ms']*RATE/1000))
        self.lowest = self.highest = None

    def process(self, x):
        g = self.gain-self.follower.reduction(x)
        if len(g):
            self.lowest = min(float(g.min()), self.lowest if self.lowest is not None else np.inf)
            self.highest = max(float(g.max()), self.highest if self.highest is not None else -np.inf)
        return x*10**(g/20)


class Keying:
    """A station's keyings: the runs of interop_channel.Keyed's mask over the sound-card
    TX samples, keyed from a nonzero sample until PTT_HANG samples after the last one.
    Indices are the station's own samples."""
    def __init__(self):
        self.mask = Keyed(hang=PTT_HANG)
        self.at, self.was, self.starts, self.lasts = 0, False, [], []

    def add(self, x):
        """The keyed mask for x."""
        if not len(x):
            return np.zeros(0, bool)
        keyed = self.mask.mask(x)
        index = self.at+np.arange(len(x))
        self.starts.extend(int(i) for i in index[keyed & ~np.r_[self.was, keyed[:-1]]])
        self.lasts.extend([-1]*(len(self.starts)-len(self.lasts)))
        active = index[np.asarray(x) != 0]
        if len(active):
            owner = self.owner(active)
            for k in np.unique(owner):
                self.lasts[k] = int(active[owner == k].max())
        self.was, self.at = bool(keyed[-1]), self.at+len(x)
        return keyed

    def owner(self, index):
        return np.searchsorted(self.starts, index, side='right')-1

    def leading(self, index, samples):
        k = self.owner(index)
        starts = np.asarray(self.starts+[0])[k]
        return (k >= 0) & (index < starts+samples)

    def receiving_muted(self, index, extra):
        """Keyed, or within `extra` samples after a keying ends."""
        k = self.owner(index)
        lasts = np.asarray(self.lasts+[0])[k]
        return (k >= 0) & (index <= lasts+PTT_HANG+extra)


class Station:
    def __init__(self, p):
        self.p = p
        self.filters = [Filter(p['filter']) for _ in 'tr'] if 'filter' in p else None
        self.alc = ALC(p['alc']) if 'alc' in p else None
        self.agc = AGC(p['agc']) if 'agc' in p else None
        self.lead = round(p['key_up_ms']*RATE/1000)
        self.turnaround = None if p['turnaround_ms'] is None else round(p['turnaround_ms']*RATE/1000)
        self.keying = Keying()
        self.tx_at = self.rx_at = 0
        self.lead_muted = self.rx_muted = self.rx_clipped = 0

    def tx(self, x):
        x = np.asarray(x, dtype=float)
        index = self.tx_at+np.arange(len(x))
        keyed = self.keying.add(x)
        self.tx_at += len(x)
        y = self.filters[0].process(x) if self.filters else x
        if self.alc:
            y = self.alc.process(y)
        if self.lead:
            lead = keyed & self.keying.leading(index, self.lead)
            self.lead_muted += int(lead.sum())
            keyed = keyed & ~lead
        # With PTT up the rig radiates nothing, filter and ALC tails included.
        return np.where(keyed, y, 0.)

    def rx(self, x):
        x = np.asarray(x, dtype=float)
        index = self.rx_at+np.arange(len(x))
        self.rx_at += len(x)
        y = self.filters[1].process(x) if self.filters else x
        if self.agc:
            y = self.agc.process(y)
        if self.turnaround is not None:
            mute = self.keying.receiving_muted(index, self.turnaround)
            self.rx_muted += int(mute.sum())
            y = np.where(mute, 0., y)
        self.rx_clipped += int(np.count_nonzero(abs(y) > 1))
        return y

    def receipt(self):
        out = dict(tx_samples=self.tx_at, rx_samples=self.rx_at, keyings=len(self.keying.starts),
                   lead_muted_samples=self.lead_muted, rx_muted_samples=self.rx_muted,
                   rx_samples_beyond_full_scale=self.rx_clipped,
                   filter=filter_receipt(self.p['filter']) if self.filters else None)
        if self.alc:
            out['alc_largest_reduction_db'] = self.alc.most
        if self.agc:
            out['agc_gain_db'] = dict(lowest=self.agc.lowest, highest=self.agc.highest)
        return out


def stations(record):
    return {side: Station(p) for side, p in record['stations'].items()}
