# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Shared 12/48 kHz streaming edge conversion; native PCM16 full scale 32768."""
import json
from pathlib import Path
import numpy as np
from scipy.signal import lfilter

COEFFICIENTS = np.array(json.loads((Path(__file__).with_name('conversion.json')).read_text())['coefficients'])
DELAY_BUS = (len(COEFFICIENTS) - 1) // 2
UP_COEFFICIENTS = 4 * COEFFICIENTS

class Convert:
    factor = 4
    def __init__(self, max_block=None):
        self.max_block = max_block
        self.state = np.zeros(len(COEFFICIENTS) - 1)
        self.offset = 0
    def _filter(self, taps, samples):
        x = np.asarray(samples)
        if (x.ndim != 1 or x.dtype != np.dtype('float64') or
                not isinstance(self.state, np.ndarray) or
                self.state.shape != (len(taps) - 1,) or self.state.dtype != x.dtype):
            out, self.state = lfilter(taps, [1.], samples, zi=self.state)
            return out
        # Retain SciPy's FIR convolution and overlap addition in their original
        # order, including partition boundaries and the empty-input exception.
        out = np.convolve(taps, x)
        out[:len(self.state)] += self.state
        # A view would retain the whole convolution between worker requests.
        self.state = out[len(x):].copy()
        return out[:len(x)]
    def up(self, native):
        if self.max_block is not None and 4 * len(native) > self.max_block:
            raise ValueError('invalid pull')
        x = np.zeros(4 * len(native)); x[::4] = native
        return self._filter(UP_COEFFICIENTS, x)
    def down(self, bus):
        if self.max_block is not None and len(bus) > self.max_block:
            raise ValueError('invalid input')
        y = self._filter(COEFFICIENTS, bus)
        result = y[(-self.offset) % 4::4]
        self.offset = (self.offset + len(bus)) % 4
        return result


class Delay:
    """Edge for a station whose audio is already 48 kHz: the converter's delay alone."""
    factor = 1
    def __init__(self): self.pending = np.zeros(DELAY_BUS)
    def up(self, samples):
        joined = np.concatenate((self.pending, samples))
        self.pending = joined[len(samples):]
        return joined[:len(samples)]
    down = up


def pcm16(x):
    x = np.asarray(x, dtype=float)
    if not np.isfinite(x).all(): raise ValueError('nonfinite PCM')
    y = np.rint(x * 32768)
    clips = int(np.count_nonzero((y < -32768) | (y > 32767)))
    return np.clip(y, -32768, 32767).astype('<i2'), clips
