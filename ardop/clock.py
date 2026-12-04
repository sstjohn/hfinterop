# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Absolute bus-sample clock. Wall time is never protocol time."""
from collections import deque
class TransmitQueue:
    """Native 12 kHz frame queue, time and completion in 48 kHz samples."""
    def __init__(self): self.frames, self.pending, self.consumed = deque(), deque(), 0
    def enqueue(self, at, samples, callback=lambda: None):
        import numpy as np
        x = np.asarray(samples, dtype=float).copy()
        if at % 4 or at < self.consumed or x.ndim != 1 or not len(x) or not np.isfinite(x).all():
            raise ValueError('invalid native transmission')
        start = max(at, self.frames[-1][1] if self.frames else at)
        self.frames.append((start, start + 4 * len(x), x, callback))
    @property
    def next_completion(self):
        return self.pending[0][0] if self.pending else (self.frames[0][1] if self.frames else None)
    def consume(self, at, count):
        import numpy as np
        if at != self.consumed or at % 4 or count <= 0 or count % 4: raise ValueError('non-contiguous native interval')
        out = np.zeros(count // 4)
        end = at + count
        while self.frames:
            start, stop, x, cb = self.frames[0]
            if start >= end: break
            lo, hi = max(at, start), min(end, stop)
            out[(lo-at)//4:(hi-at)//4] = x[(lo-start)//4:(hi-start)//4]
            if stop > end: break
            self.frames.popleft(); self.pending.append((stop, cb))
        self.consumed = end
        return out
    def complete(self, at):
        if at > self.consumed: raise ValueError('completion before consumption')
        while self.pending and self.pending[0][0] <= at: self.pending.popleft()[1]()
