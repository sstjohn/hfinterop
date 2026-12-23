# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounds on bench-owned Besra output, independent of the native host limit."""
from ardop.clock import TransmitQueue
from ardop.limits import RESPONSE_BYTES

PCM_BYTES = 64 * 1024 * 1024
TX_ITEMS = 4096


class Playback(TransmitQueue):
    def check(self, count):
        if (count * 8 + sum(x.nbytes for _, _, x, _ in self.frames) > PCM_BYTES
                or len(self.frames) + len(self.pending) >= TX_ITEMS):
            raise ValueError('Besra playback storage exceeds bound')

    def enqueue(self, at, samples, callback=lambda: None):
        self.check(len(samples))
        super().enqueue(at, samples, callback)

    def consume(self, at, count):
        if count > PCM_BYTES // 2:
            raise ValueError('Besra playback pull exceeds bound')
        return super().consume(at, count)


class Events(list):
    def __init__(self):
        super().__init__()
        self.charge = 2

    def append(self, line):
        # Escaped JSON needs at most twelve bytes per Unicode code point.
        charge = 12 * len(line) + 4
        if self.charge + charge > RESPONSE_BYTES:
            raise ValueError('Besra event storage exceeds bound')
        super().append(line)
        self.charge += charge
