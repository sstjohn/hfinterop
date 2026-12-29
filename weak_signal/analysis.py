# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Measure a transmission in clean audio without knowing its message."""
import numpy as np

from weak_signal.protocol import RATE

EDGE = .1


def occupied(samples, share=.99):
    power = np.abs(np.fft.rfft(samples)) ** 2
    total = np.cumsum(power) / np.sum(power)
    low, high = np.searchsorted(total, ((1 - share) / 2, (1 + share) / 2))
    return float((high - low) * RATE / samples.size)


def analytic(samples):
    spectrum = np.fft.fft(samples)
    spectrum[1:samples.size // 2] *= 2
    spectrum[samples.size // 2 + 1:] = 0
    return np.fft.ifft(spectrum)


def smooth(values, count):
    total = np.cumsum(np.concatenate(([0.], np.pad(values, count // 2, mode='edge'))))
    return (total[2 * (count // 2):] - total[:-2 * (count // 2)]) / (2 * (count // 2))


def line(x, y):
    slope, intercept = np.polyfit(np.asarray(x, float), np.asarray(y, float), 1)
    return float(slope), float(intercept)


def measure(mode, samples):
    """Channel symbols, timing and frequencies, or None when no transmission of this mode is there."""
    loud = np.flatnonzero(np.abs(samples) > EDGE * np.max(np.abs(samples), initial=0))
    if not loud.size:
        return None
    first, last = int(loud[0]), int(loud[-1]) + 1
    size = mode.symbol_samples
    count = round((last - first) / size)
    if count < 2:
        return None
    signal = samples[first:last]
    phase = np.unwrap(np.angle(analytic(signal)))
    frequency = smooth(np.diff(phase) * RATE / (2 * np.pi), size // 16)
    plateaus = np.array([np.mean(frequency[round((k + .25) * size):round((k + .75) * size)])
                         for k in range(count) if round((k + .75) * size) <= frequency.size])
    symbols = np.rint((plateaus - plateaus.min()) / mode.spacing_hz).astype(int)
    if len(set(symbols.tolist())) < 2:
        return None
    spacing, lowest = line(symbols, plateaus)
    edges = []
    for k in np.flatnonzero(np.diff(symbols)):
        level = (plateaus[k] + plateaus[k + 1]) / 2
        low, high = round((k + .5) * size), round((k + 1.5) * size)
        above = frequency[low:high] > level
        turns = np.flatnonzero(above[1:] != above[:-1])
        if turns.size:
            at = low + int(turns[0])
            part = (level - frequency[at]) / (frequency[at + 1] - frequency[at])
            edges.append((int(k) + 1, first + at + .5 + float(part)))
    if len(edges) < 2:
        return None
    symbol_samples, start = line(*zip(*edges))
    return dict(symbols=symbols.tolist(), symbol_count=int(count), tones=int(symbols.max()) + 1,
                spacing_hz=spacing, symbol_s=symbol_samples / RATE, start_s=start / RATE,
                duration_s=(last - first) / RATE, lowest_hz=lowest, bandwidth_hz=occupied(signal))
