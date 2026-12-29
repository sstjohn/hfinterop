# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Split a transmit stream into bursts and measure 99% bandwidth."""
import math

import numpy as np

RATE = 48000
SILENCE = 960
STEADY = 2*RATE


def occupied(x):
    guarded = np.pad(np.asarray(x, dtype=float), (480, 480))
    n = 1 << (max(65536, len(guarded))-1).bit_length()
    power = np.abs(np.fft.rfft(guarded, n))**2
    power[1:-1] *= 2
    return half_percent(power, RATE/n)


def half_percent(power, spacing):
    """Edges and width leaving half a percent of the power below and above, on bins of `spacing` Hz."""
    total = np.concatenate(([0.], np.cumsum(power)))
    if total[-1] <= 0:
        raise ValueError('silent burst')
    lo = int(np.searchsorted(total, .005*total[-1], side='right'))-1
    hi = int(np.searchsorted(total, .995*total[-1], side='left'))
    return lo*spacing, hi*spacing, (hi-lo)*spacing


class Bursts:
    """Cut a transmit stream at 20 ms of silence and measure each burst.

    A long burst is measured in pieces of `limit` samples, so memory stays bounded
    however long a station keys; its width is that of its widest piece.
    """

    def __init__(self, *, measure=True, limit=2**22, silence=SILENCE):
        self.measure, self.limit, self.silence = measure, limit, silence
        self.at = self.quiet = self.held = 0
        self.start, self.parts = None, []
        self.rows = []
        self.keyed = 0
        self.energy = self.active = 0
        self.last_active = None

    def add(self, x):
        begin, count = self.at, len(x)
        self.at += count
        active = np.flatnonzero(x)
        if len(active):
            self.last_active = begin+int(active[-1])+1
            if self.start is None:
                self.start = begin+int(active[0])
                x = x[active[0]:]
                self.parts, self.held, self.burst = [], 0, dict(samples=0, energy=0., active=0, peak=0., widest=None)
            self.parts.append(np.array(x, dtype=float))
            self.held += len(x)
            self.quiet = self.at-self.last_active
        elif self.start is not None:
            self.parts.append(np.zeros(count))
            self.held += count
            self.quiet += count
        if self.start is None:
            return
        if self.quiet >= self.silence:
            self.flush()
            return
        while self.held-self.quiet > self.limit:
            x = np.concatenate(self.parts)
            self.take(x[:self.limit])
            self.parts, self.held = [x[self.limit:]], len(x)-self.limit

    def take(self, x):
        b = self.burst
        b['samples'] += len(x)
        b['energy'] += float(np.dot(x, x))
        b['active'] += int(np.count_nonzero(x))
        b['peak'] = max(b['peak'], float(np.max(np.abs(x))))
        if self.measure and np.any(x):
            b['widest'] = max(filter(None, (b['widest'], occupied(x))), key=lambda p: p[2])

    def flush(self):
        if self.start is None:
            return
        x = np.concatenate(self.parts)
        self.take(x[:len(x)-self.quiet])
        b = self.burst
        self.energy += b['energy']
        self.active += b['active']
        self.keyed += b['samples']
        row = dict(start_sample=self.start, samples=b['samples'], rms=math.sqrt(b['energy']/b['active']), peak=b['peak'])
        if b['widest']:
            row.update(zip(('lower_hz', 'upper_hz', 'width_hz'), b['widest']))
        self.rows.append(row)
        self.start, self.quiet, self.parts, self.held = None, 0, [], 0

    def receipt(self):
        self.flush()
        wide = [r for r in self.rows if 'width_hz' in r]
        steady = [r for r in wide if r['samples'] >= STEADY]
        level = 10*math.log10(self.energy/self.active) if self.active else None
        peak = max((r['peak'] for r in self.rows), default=0.)
        return dict(estimator='half-percent-each-side/1', bursts=len(self.rows), keyed_seconds=self.keyed/RATE,
                    level_db=level, peak=peak, papr_db=20*math.log10(peak)-level if level is not None else None,
                    widest=max(wide, key=lambda r: r['width_hz']) if wide else None,
                    widest_steady=max(steady, key=lambda r: r['width_hz']) if steady else None,
                    rms_range=[min(r['rms'] for r in self.rows), max(r['rms'] for r in self.rows)] if self.rows else None)
