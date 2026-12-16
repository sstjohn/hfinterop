# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Causal 9600/48000 conversion using the hf kit's pinned low-pass taps."""
import numpy as np
from single_impl.audio import COEFFICIENTS, pcm16

RATIO = 5
DELAY = (len(COEFFICIENTS) - 1) // 2
UP_COEFFICIENTS = RATIO * COEFFICIENTS


class Convert:
    def __init__(self):
        self.state = np.zeros(len(COEFFICIENTS) - 1)
        self.offset = 0

    def filter(self, taps, samples):
        # The pinned SciPy FIR path uses this convolution and overlap addition;
        # preserving its partitions and operation order preserves every float bit.
        result = np.convolve(taps, samples)
        result[:len(self.state)] += self.state
        self.state = result[len(samples):]
        return result[:len(samples)]

    def up(self, native):
        x = np.zeros(RATIO * len(native))
        x[::RATIO] = native
        return self.filter(UP_COEFFICIENTS, x)

    def down(self, bus):
        if not len(bus):
            return np.empty(0)
        y = self.filter(COEFFICIENTS, bus)
        result = y[(-self.offset) % RATIO::RATIO]
        self.offset = (self.offset + len(bus)) % RATIO
        return result


class Keying:
    """Signal threshold and hang, independent of transport block boundaries."""
    def __init__(self, threshold=500, hang=192):
        self.threshold, self.hang, self.left = threshold, hang, 0
        self.keyed = False

    def tick(self, tx):
        loud = abs(int(tx)) > self.threshold
        self.left = self.hang if loud else max(0, self.left - 1)
        self.keyed = loud or self.left > 0
        return self.keyed
