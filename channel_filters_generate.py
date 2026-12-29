# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Write the channel filters as exact float64 coefficients, one tap per line in float.hex,
and print the band integrals that channel_filters.py and winlink/channel.py ship.

The shipped values were generated on macOS arm64 (numpy 2.5.2). Other platforms
round sinc, kaiser, exp and the FFT differently in the last bit, so the filters
and their integrals are loaded as data, never recomputed at run time.
"""
import hashlib
from pathlib import Path
import numpy as np
from scipy import signal

RATE, TAPS = 48000, 3585
n = np.arange(TAPS, dtype=float) - (TAPS-1)/2


def channel():
    # Analytic positive-frequency band [0,3330] Hz, Kaiser beta=8.6.
    # A closed formula avoids a filter-design optimizer or library defaults.
    low = 2*1665/RATE * np.sinc(2*1665/RATE*n) * np.kaiser(TAPS, 8.6)
    low /= np.sum(low)
    return 2 * low * np.exp(2j*np.pi*1665/RATE*n)


def winlink():
    # Acceptance passband 300-3,300 Hz with half gain 30 Hz outside it, Kaiser beta=5.65.
    lo, hi = 270, 3330
    low = np.sinc((hi-lo)/RATE*n)*np.kaiser(TAPS, 5.65)
    return 2*low/np.sum(low)*np.exp(2j*np.pi*(lo+hi)/2/RATE*n)


def channel_integrals(h):
    f, response = signal.freqz(h.real, worN=262144, fs=RATE)
    def integral(lo, hi):
        grid = np.r_[lo, f[(f > lo) & (f < hi)], hi]
        power = np.interp(grid, f, abs(response)**2)
        return float(np.trapezoid(power, grid))
    return dict(reference_integrals_hz={'2500': integral(250, 2750), '3000': integral(0, 3000)},
                noise_enbw_hz=float(RATE/2 * np.sum(h.real**2)))


def winlink_integrals(h):
    from winlink.standard import PASSBAND_HZ
    f, response = signal.freqz(h.real, worN=262144, fs=RATE)
    band = (f >= PASSBAND_HZ[0]) & (f <= PASSBAND_HZ[1])
    return dict(passband_integral_hz=float(np.trapezoid(abs(response[band])**2, f[band])),
                noise_enbw_hz=float(RATE/2*np.sum(h.real**2)))


def write(name, h):
    (Path(__file__).parent/name).write_text(''.join(f'{z.real.hex()} {z.imag.hex()}\n' for z in h.tolist()))
    print(hashlib.sha256(h.astype('<c16').tobytes()).hexdigest(), name)


if __name__ == '__main__':
    for name, make, integrals in (('channel_filters.hex', channel, channel_integrals),
                                  ('winlink/channel.hex', winlink, winlink_integrals)):
        h = make()
        write(name, h)
        print(' ', {k: v.hex() if isinstance(v, float) else {b: x.hex() for b, x in v.items()}
                    for k, v in integrals(h).items()})
