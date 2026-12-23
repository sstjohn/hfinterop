# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""WGN, MPG and MPP through one 300-3,300 Hz passband."""
from dataclasses import replace
from functools import lru_cache
import hashlib
import math
from pathlib import Path

import numpy as np
from scipy import fft, signal

from channel_filters import RATE, TAPS, Delay
from interop_channel import Channel, ChannelSpec, IndexedFIR, PRESETS
from winlink.standard import CHANNEL, PASSBAND_HZ, SNR_REFERENCE_HZ, SPREAD_DEFINITION

MODELS = {'WGN': 'awgn/1', 'MPG': 'watterson-good/1', 'MPP': 'watterson-poor-midlat/1'}
EDGE_HZ = 30
BETA = 5.65
RECEIVE_GAIN = .25
REFERENCE_RMS = .12
DELAY = 2400
BLOCK = 480


@lru_cache(maxsize=1)
def coefficients():
    lo, hi = PASSBAND_HZ[0]-EDGE_HZ, PASSBAND_HZ[1]+EDGE_HZ
    n = np.arange(TAPS, dtype=float)-(TAPS-1)/2
    low = np.sinc((hi-lo)/RATE*n)*np.kaiser(TAPS, BETA)
    h = 2*low/np.sum(low)*np.exp(2j*np.pi*(lo+hi)/2/RATE*n)
    h.setflags(write=False)
    return h


@lru_cache(maxsize=1)
def filter_receipt():
    h = coefficients()
    f, response = signal.freqz(h.real, worN=262144, fs=RATE)
    power = abs(response)**2
    band = (f >= PASSBAND_HZ[0]) & (f <= PASSBAND_HZ[1])
    inside = float(np.trapezoid(power[band], f[band]))
    total = float(RATE/2*np.sum(h.real**2))
    return dict(id='acceptance-bandpass3585/1', sample_rate_hz=RATE, taps=TAPS,
                passband_hz=list(PASSBAND_HZ), half_gain_hz=[PASSBAND_HZ[0]-EDGE_HZ, PASSBAND_HZ[1]+EDGE_HZ],
                stopband_hz=[PASSBAND_HZ[0]-2*EDGE_HZ, PASSBAND_HZ[1]+2*EDGE_HZ],
                coefficient_sha256=hashlib.sha256(h.astype('<c16').tobytes()).hexdigest(),
                passband_integral_hz=inside, noise_enbw_hz=total,
                skirt_noise_db=10*math.log10(total/inside), applies_to=['signal', 'noise'])


class BandFilter:
    def __init__(self, block=BLOCK):
        self.block, self.delay = block, (TAPS-1)//2+block
        self.history = np.zeros(TAPS-1)
        self.pending = np.empty(0)
        self.ready = np.zeros(block, dtype=complex)
        self.nfft = fft.next_fast_len(TAPS-1+block)
        self.response = fft.fft(coefficients(), self.nfft, workers=1)
        self.silent = True

    def process(self, samples):
        self.pending = np.concatenate((self.pending, samples))
        rendered = [self.ready]
        while len(self.pending) >= self.block:
            x, self.pending = self.pending[:self.block], self.pending[self.block:]
            if self.silent and not x.any():
                rendered.append(np.zeros(self.block, dtype=complex))
                continue
            window = np.concatenate((self.history, x))
            y = fft.ifft(fft.fft(window, self.nfft, workers=1)*self.response, workers=1)
            rendered.append(y[TAPS-1:TAPS-1+self.block])
            self.history = window[-(TAPS-1):].copy()
            self.silent = not self.history.any()
        ready = np.concatenate(rendered)
        out, self.ready = ready[:len(samples)].copy(), ready[len(samples):].copy()
        return out


def channel_spec(profile, snr_db, *, seed, replicate, horizon, direction='A->B', trim_db=0., noise=True):
    if profile not in MODELS:
        raise ValueError('profile is WGN, MPG or MPP')
    return ChannelSpec(model=MODELS[profile], root_seed_hex=seed, realization_group='winlink-acceptance/1',
                       replicate=replicate, direction=direction, noise_enabled=noise, snr_db=float(snr_db+trim_db),
                       snr_reference_hz=SNR_REFERENCE_HZ, receive_gain=RECEIVE_GAIN,
                       headroom_profile='fixed-rx-quarter/1', signal_band_hz=(300., 3000.),
                       horizon_samples=horizon)


def measured(stats):
    noise, output, sent = stats['noise'], stats['output'], stats['tx'].active_count
    heard = stats['signal'].energy/sent if sent else None
    power = noise.energy/noise.count if noise.count else 0.
    return dict(signal_mean_square=heard, noise_mean_square=power,
                snr_db=10*math.log10(heard/power) if heard and power else None, peak=output.peak,
                headroom_db=-20*math.log10(output.peak) if output.peak else None, clipping=output.clipping_count)


class AcceptanceChannel(Channel):
    implementation = 'hfinterop-winlink-channel/1'

    def __init__(self, spec):
        super().__init__(spec)
        self.fir = BandFilter()
        self.padding = Delay(DELAY-self.fir.delay, complex)
        self.noise = IndexedFIR(self.noise_key, coefficients().real)
        inside = filter_receipt()['passband_integral_hz']
        self.noise_variance = (REFERENCE_RMS**2*10**(-spec.snr_db/10)*RATE/(2*inside)
                               if spec.noise_enabled else 0.)

    def receipt(self):
        value = super().receipt()
        value.update(implementation=self.implementation, filter=filter_receipt(), measured=measured(self.stats))
        return value


class Bench:
    def __init__(self, forward, reverse, make=AcceptanceChannel):
        self.ab, self.ba = make(forward), make(reverse)
        self.at = 0
        self.mute = dict(A=False, B=False)
        self.overlay = dict(A=None, B=None)

    def advance(self, a, b):
        if len(a) != len(b) or not 0 < len(a) <= 480:
            raise ValueError('bench needs equal intervals of 1..480 samples')
        a, b = (np.zeros(len(x)) if self.mute[side] else x for side, x in (('A', a), ('B', b)))
        heard_b, heard_a = self.ab.process(a), self.ba.process(b)
        out = []
        for side, heard in (('A', heard_a), ('B', heard_b)):
            extra = self.overlay[side]
            out.append(heard if extra is None else heard+extra(self.at, len(heard)))
        self.at += len(a)
        return tuple(out)

    def close(self):
        for channel in (self.ab, self.ba):
            getattr(channel, 'close', lambda: None)()


def bench(profile, snr_db, *, seed, replicate, horizon, trim_db=(0., 0.), noise=True, backend='bench'):
    forward = channel_spec(profile, snr_db, seed=seed, replicate=replicate, horizon=horizon,
                           trim_db=trim_db[0], noise=noise)
    reverse = replace(forward, direction='B->A', snr_db=float(snr_db+trim_db[1]))
    if backend == 'bench':
        return Bench(forward, reverse)
    if backend == 'ionos':
        from winlink.ionos import IonosChannel
        return Bench(forward, reverse, IonosChannel)
    raise ValueError('channel backend is bench or ionos')


def identity():
    root = Path(__file__).resolve().parent
    names = ('winlink/channel.py', 'winlink/standard.py', 'interop_channel.py', 'channel_filters.py', 'channel_rng.py')
    return dict(filter=filter_receipt(), profiles={
        name: dict(CHANNEL[name], model=MODELS[name],
                   delay_samples=PRESETS[MODELS[name]]['delay_samples'] if MODELS[name] in PRESETS else 0,
                   spread_definition=SPREAD_DEFINITION)
        for name in MODELS}, snr_reference_hz=SNR_REFERENCE_HZ, receive_gain=RECEIVE_GAIN,
        reference_rms=REFERENCE_RMS, delay_samples=DELAY,
        sources={n: hashlib.sha256((root.parent/n).read_bytes()).hexdigest() for n in names})
