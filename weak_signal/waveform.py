# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Seeded test signals and 12 kHz WAV files."""
from functools import cache
import hashlib
import math
import wave

import numpy as np

from channel_rng import canonical, normal, philox
from weak_signal.protocol import RATE

REFERENCE_HZ = 2500
NOISE_RMS = 1000 / 32768
BLOCK = 16384


def key(**fields):
    return hashlib.sha256(canonical(fields)).hexdigest()


def noise(samples, **fields):
    name = key(use='noise', **fields)
    return NOISE_RMS * np.concatenate([normal(name, at, min(BLOCK, samples - at)) for at in range(0, samples, BLOCK)])


def integers(count, bound, **fields):
    """Uniform integers below bound, from the bench's counter generator."""
    words = np.frombuffer(bytes.fromhex(key(use='integers', **fields)), dtype='<u4').astype(np.uint64)
    index = np.arange(-(-count // 4), dtype=np.uint64)
    counters = np.stack((index, np.zeros_like(index), np.full_like(index, words[2]), np.full_like(index, words[3])), axis=-1)
    return (philox(counters, words[:2]).ravel()[:count] * np.uint64(bound) >> np.uint64(32)).astype(np.int64)


def amplitude(snr_db):
    """Sine amplitude for an SNR against the noise in the reference bandwidth."""
    return math.sqrt(2 * 10 ** (snr_db / 10) * REFERENCE_HZ / (RATE / 2)) * NOISE_RMS


@cache
def pulse(samples, bt):
    k = math.pi * math.sqrt(2 / math.log(2)) * bt
    at = (np.arange(3 * samples) / samples - 1.5).tolist()
    return np.array([(math.erf(k * (t + .5)) - math.erf(k * (t - .5))) / 2 for t in at])


def synthesize(mode, symbols, freq_hz, *, offset_s=0., drift_hz=0., level=.5):
    """One slot holding one transmission; drift is the change from its first sample to its last."""
    size = mode.symbol_samples
    if mode.smoothing_bt is None:
        tone = np.repeat(np.asarray(symbols, float), size)
    else:
        shaped = np.zeros((len(symbols) + 4) * size)
        for at, symbol in enumerate([symbols[0], *symbols, symbols[-1]]):
            shaped[at * size:(at + 3) * size] += symbol * pulse(size, mode.smoothing_bt)
        tone = shaped[2 * size:(len(symbols) + 2) * size]
    ramp = np.linspace(-.5, .5, tone.size) * drift_hz
    frequency = mode.lowest(freq_hz) + tone * mode.spacing_hz + ramp
    signal = level * np.sin(2 * np.pi * np.concatenate(([0.], np.cumsum(frequency)[:-1])) / RATE)
    if mode.smoothing_bt is not None:
        edge = (1 - np.cos(np.pi * np.arange(size // 8) / (size // 8))) / 2
        signal[:edge.size] *= edge
        signal[-edge.size:] *= edge[::-1]
    slot = np.zeros(mode.slot_s * RATE)
    first = round((mode.start_s + offset_s) * RATE)
    low, high = max(first, 0), min(first + signal.size, slot.size)
    slot[low:high] = signal[low - first:high - first]
    return slot


def write(path, samples):
    if np.max(np.abs(samples), initial=0) > 1:
        raise RuntimeError(f'{path}: the signal clips')
    data = np.rint(np.asarray(samples) * 32767).astype('<i2').tobytes()
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(data)
    return path


def load(path):
    with wave.open(str(path), 'rb') as source:
        shape = source.getnchannels(), source.getsampwidth(), source.getframerate()
        if shape != (1, 2, RATE):
            raise RuntimeError(f'{path}: expected 12 kHz mono 16-bit audio, found {shape}')
        return np.frombuffer(source.readframes(source.getnframes()), dtype='<i2') / 32767


def shift(samples, offset_s):
    """Move a slot's audio in time, keeping its length."""
    count = round(offset_s * RATE)
    moved = np.zeros_like(samples)
    if count >= 0:
        moved[count:] = samples[:samples.size - count]
    else:
        moved[:count] = samples[-count:]
    return moved
