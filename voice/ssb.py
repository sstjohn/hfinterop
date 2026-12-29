# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""SSB voice: the transmitter filters speech to 300 to 2,700 Hz and peaks at -1 dBFS, and with an endpoint's
[tx.processing] it compresses, then clips the envelope and filters again; the receiver passes what the channel delivers."""
import math
from pathlib import Path
import sys
import tomllib

import numpy as np
from scipy import fft, signal
from scipy.io import wavfile

BAND_HZ = (300, 2700)
PEAK = 32767*10**(-1/20)


def bandpass(x, rate):
    return signal.sosfilt(signal.butter(8, BAND_HZ, btype='bandpass', fs=rate, output='sos'), x)


def analytic(x):
    """The analytic signal, whose magnitude is the SSB envelope; zero padding keeps the over's ends from wrapping."""
    return signal.hilbert(x, fft.next_fast_len(2*len(x)))[:len(x)]


def splatter_filter(x, rate):
    # Linear phase: an IIR filter's band-edge phase twist turns the clipped peaks into overshoot several dB higher.
    # Centred, so passes neither delay the over nor cut its end.
    return signal.fftconvolve(x, signal.firwin(2*round(.008*rate) + 1, BAND_HZ, pass_zero=False, fs=rate), mode='same')


def compress(x, rate, attack_ms, release_ms, threshold_db, ratio):
    """Feed-forward compression: a peak follower's level above threshold, in dB re the input's peak, is cut by ratio."""
    attack, release = (math.exp(-1e3/(ms*rate)) for ms in (attack_ms, release_ms))
    x = x/np.max(np.abs(x))
    follower, e = np.empty_like(x), 0.
    for i, v in enumerate(np.abs(x)):
        k = attack if v > e else release
        e = k*e + (1 - k)*v
        follower[i] = e
    over = np.maximum(20*np.log10(np.maximum(follower, 1e-12)) - threshold_db, 0)
    return x*10**(-over*(1 - 1/ratio)/20)


def clip(x, rate, clip_db, passes):
    """RF-style clipping: the envelope is limited with its phase kept, then filtered, passes times.

    Clipping the audio waveform leaves its Hilbert-shifted half free, so the envelope overshoots once filtered."""
    ceiling = np.max(np.abs(analytic(x)))*10**(-clip_db/20)
    for _ in range(passes):
        a = analytic(x)
        x = splatter_filter(np.real(a*np.minimum(1, ceiling/np.maximum(np.abs(a), 1e-30))), rate)
    return x


def transmit(x, rate, processing=None):
    y = bandpass(x, rate)
    if not np.any(y):
        raise ValueError(f'no signal in {BAND_HZ[0]} to {BAND_HZ[1]} Hz')
    if p := processing:
        y = clip(compress(y, rate, p['attack_ms'], p['release_ms'], p['threshold_db'], p['ratio']), rate, p['clip_db'], p['passes'])
    # The filters ring past the input's peak; the bench sets the level at the channel, so only clipping matters here.
    return np.round(y*PEAK/np.max(np.abs(y))).astype(np.int16)


def main(mode, source, target, endpoint=None):
    rate, x = wavfile.read(source)
    if mode == 'tx':
        processing = tomllib.loads(Path(endpoint).read_text())['tx']['processing'] if endpoint else None
        try:
            x = transmit(x.astype(float), rate, processing)
        except ValueError as e:
            raise SystemExit(f'ssb: {source} holds {e}')
    wavfile.write(target, rate, x)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(*sys.argv[1:]))
