# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Thresholds and rates with intervals."""
import math

import numpy as np

from weak_signal.waveform import integers

CONFIDENCE = .95
DRAWS = 1000


def binomial_tail(k, n, p):
    """The chance of k or fewer events in n trials."""
    if p <= 0:
        return 1.
    if p >= 1:
        return float(k >= n)
    logs = [math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * math.log(p)
            + (n - i) * math.log1p(-p) for i in range(k + 1)]
    return min(1., math.fsum(map(math.exp, logs)))


def upper_bound(events, trials, confidence=CONFIDENCE):
    """One-sided exact upper bound on a rate."""
    if events >= trials:
        return 1.
    low, high = 0., 1.
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if binomial_tail(events, trials, middle) > 1 - confidence else (low, middle)
    return high


def rising(rates):
    """The closest non-decreasing sequence."""
    blocks = []
    for rate in rates:
        blocks.append([float(rate), 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            (a, m), (b, n) = blocks[-2:]
            blocks[-2:] = [[(a * m + b * n) / (m + n), m + n]]
    return [rate for rate, count in blocks for _ in range(count)]


def crossing(snrs, rates):
    """Where a monotone fit reaches one half; the infinities mean outside the sweep."""
    fitted = rising(rates)
    if fitted[0] >= .5:
        return -math.inf
    if fitted[-1] < .5:
        return math.inf
    at = next(k for k, rate in enumerate(fitted) if rate >= .5)
    return snrs[at - 1] + (snrs[at] - snrs[at - 1]) * (.5 - fitted[at - 1]) / (fitted[at] - fitted[at - 1])


def threshold(snrs, decoded, signals, **fields):
    """The 50% point of decoded[snr][slot] out of signals, with an interval that resamples whole slots."""
    counts = np.asarray(decoded, float) / signals
    rows, slots = counts.shape
    estimate = crossing(snrs, counts.mean(axis=1))
    # Each slot keeps its noise and traffic at every SNR, so a draw takes the same slots in every row.
    picks = integers(DRAWS * slots, slots, purpose='bootstrap', **fields).reshape(DRAWS, 1, slots)
    means = counts[np.arange(rows)[None, :, None], picks].mean(axis=2)
    draws = sorted(crossing(snrs, row) for row in means)
    tail = (1 - CONFIDENCE) / 2
    low, high = draws[int(tail * DRAWS)], draws[int((1 - tail) * DRAWS) - 1]

    def finite(value): return round(value, 2) if math.isfinite(value) else None
    return dict(snr_db=finite(estimate), low_db=finite(low), high_db=finite(high), confidence=CONFIDENCE,
                outside={-math.inf: 'below the sweep', math.inf: 'above the sweep'}.get(estimate),
                sweep_db=[snrs[0], snrs[-1]], rates=[round(float(rate), 4) for rate in counts.mean(axis=1)])
