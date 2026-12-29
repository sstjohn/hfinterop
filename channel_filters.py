# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fixed FIR resources and canonical 120-sample overlap-save partitions."""
from decimal import Context, Decimal
from functools import lru_cache
import hashlib
from pathlib import Path
import numpy as np
from scipy import fft

RATE, TILE, TAPS = 48000, 120, 3585
COEFFICIENT_SHA256 = 'e7f5c5a3315a92529583456f1b06a9d323dc5154cb8ee29abab6b7ef24fe83f5'


def pinned(path, sha256):
    """Coefficients as shipped exact values, not recomputed: platforms round sinc,
    kaiser and exp differently, and plans record this hash."""
    pairs = [line.split() for line in Path(path).read_text().splitlines()]
    h = np.array([complex(float.fromhex(real), float.fromhex(imag)) for real, imag in pairs], dtype='<c16')
    if hashlib.sha256(h.tobytes()).hexdigest() != sha256:
        raise ValueError(f'{Path(path).name} does not match its pinned hash')
    h.setflags(write=False)
    return h


@lru_cache(maxsize=1)
def coefficients():
    return pinned(Path(__file__).parent/'channel_filters.hex', COEFFICIENT_SHA256)


# |H|² integrals of the shipped coefficients from channel_filters_generate.py on macOS arm64;
# freqz rounds differently by platform, and plans record these.
REFERENCE_INTEGRALS_HZ = {'2500': float.fromhex('0x1.38802e3611c02p+11'), '3000': float.fromhex('0x1.77003808812d2p+11')}
NOISE_ENBW_HZ = float.fromhex('0x1.9f63c79d67569p+11')


def filter_receipt():
    band2500, band3000 = REFERENCE_INTEGRALS_HZ['2500'], REFERENCE_INTEGRALS_HZ['3000']
    return dict(id='analytic-kaiser3585/1', sample_rate_hz=RATE, taps=TAPS,
                coefficient_sha256=COEFFICIENT_SHA256,
                coefficient_generation='2*sinc-lowpass(1665)*kaiser(3585,8.6)*exp(j*2*pi*1665*n/Fs); DC-normalized prototype',
                signal_passband_hz=[60, 3150], analytic_stopbands_hz=[[-24000, -60], [3510, 24000]],
                group_delay_samples=1792, processing_latency_samples=TILE, padding_samples=488,
                reference_integrals_hz=dict(REFERENCE_INTEGRALS_HZ),
                reference_bands_hz={'2500': [250, 2750], '3000': [0, 3000]},
                noise_enbw_hz=NOISE_ENBW_HZ,
                # Decimal's log10 is correctly rounded on every platform; libm's is not.
                snr3000_minus_snr2500_db=-10*float(Decimal(band3000/band2500).log10(Context())))


class Delay:
    def __init__(self, n, dtype=float):
        self.history = np.zeros(n, dtype=dtype)

    def process(self, x):
        n = len(x)
        joined = np.concatenate((self.history, x))
        out = joined[:n].copy()
        self.history = joined[n:].copy()
        return out


class AnalyticFilter:
    """Streaming overlap-save with one TILE latency, independent of call sizes."""
    def __init__(self):
        self.history = np.zeros(TAPS-1)
        self.pending = np.empty(0)
        self.ready = np.zeros(TILE, dtype=complex)
        self.nfft = fft.next_fast_len(TAPS-1+TILE)
        self.response = fft.fft(coefficients(), self.nfft, workers=1)
        zero = np.zeros(TAPS-1+TILE)
        self.zero_output = fft.ifft(fft.fft(zero, self.nfft, workers=1)*self.response,
                                    workers=1)[TAPS-1:TAPS-1+TILE].copy()
        self.zero_output.setflags(write=False)

    def process(self, samples):
        self.pending = np.concatenate((self.pending, samples))
        rendered = [self.ready]
        while len(self.pending) >= TILE:
            x, self.pending = self.pending[:TILE], self.pending[TILE:]
            window = np.concatenate((self.history, x))
            # Bitwise zero detection preserves signed-zero FFT behavior.
            if window.dtype == np.float64 and not window.view(np.uint64).any():
                rendered.append(self.zero_output)
            else:
                y = fft.ifft(fft.fft(window, self.nfft, workers=1)*self.response, workers=1)
                rendered.append(y[TAPS-1:TAPS-1+TILE])
            self.history = window[-(TAPS-1):].copy()
        ready = np.concatenate(rendered) if len(rendered) > 1 else self.ready
        out, self.ready = ready[:len(samples)].copy(), ready[len(samples):].copy()
        return out
