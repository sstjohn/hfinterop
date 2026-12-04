# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Shared 12/48 kHz streaming edge conversion; native PCM16 full scale 32768."""
import json
from pathlib import Path
import numpy as np
from scipy.signal import lfilter

COEFFICIENTS = np.array(json.loads((Path(__file__).with_name('conversion.json')).read_text())['coefficients'])
DELAY_BUS = (len(COEFFICIENTS) - 1) // 2

class Convert:
    def __init__(self):
        self.state = np.zeros(len(COEFFICIENTS) - 1)
        self.offset = 0
    def up(self, native):
        x = np.zeros(4 * len(native)); x[::4] = native
        y, self.state = lfilter(4 * COEFFICIENTS, [1.], x, zi=self.state)
        return y
    def down(self, bus):
        y, self.state = lfilter(COEFFICIENTS, [1.], bus, zi=self.state)
        result = y[(-self.offset) % 4::4]
        self.offset = (self.offset + len(bus)) % 4
        return result


def pcm16(x):
    x = np.asarray(x, dtype=float)
    if not np.isfinite(x).all(): raise ValueError('nonfinite PCM')
    y = np.rint(x * 32768)
    clips = int(np.count_nonzero((y < -32768) | (y > 32767)))
    return np.clip(y, -32768, 32767).astype('<i2'), clips
