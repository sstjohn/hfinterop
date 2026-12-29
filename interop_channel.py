# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Protocol-independent, bidirectional generated-PCM channel contract /1.

No modem imports. Channels consume every sample, including silence. Literal
identity and filtered noise-free control are distinct. Fading/noise are indexed
fields; their tile size and prehistory never depend on a requested horizon.
"""
from collections import OrderedDict
from functools import lru_cache
from dataclasses import asdict, dataclass, replace
import hashlib
import math
import platform
import re
import sys

import numpy as np
import scipy
from scipy import fft, signal

if __package__:
    from .channel_rng import SCHEMA, canonical, key_for, normal, poisson, uniform
    from .channel_filters import RATE, TAPS, AnalyticFilter, Delay, coefficients, filter_receipt
else:
    from channel_rng import SCHEMA, canonical, key_for, normal, poisson, uniform
    from channel_filters import RATE, TAPS, AnalyticFilter, Delay, coefficients, filter_receipt

PRESETS = {
    'watterson-good/1': dict(delay_samples=24, spread_hz=.1, reference='ITU-R F.1487 Annex 3 §3.1'),
    'watterson-moderate/1': dict(delay_samples=48, spread_hz=.5, reference='ITU-R F.1487 Annex 3 §3.2'),
    'watterson-poor-midlat/1': dict(delay_samples=96, spread_hz=1., reference='ITU-R F.1487 Annex 3 §3.3'),
    'watterson-poor-f520/1': dict(delay_samples=96, spread_hz=1.5, reference='ITU-R F.1487 Annex 3 §2.2'),
    'watterson-flutter/1': dict(delay_samples=24, spread_hz=10., reference='PathSim reference guide §4.1.11'),
    'watterson-lowlat-quiet/1': dict(delay_samples=24, spread_hz=.5, reference='ITU-R F.1487 Annex 3 §2.1'),
    'watterson-lowlat-disturbed/1': dict(delay_samples=288, spread_hz=10., reference='ITU-R F.1487 Annex 3 §2.3'),
    'watterson-midlat-nvis/1': dict(delay_samples=336, spread_hz=1., reference='ITU-R F.1487 Annex 3 §3.4'),
    'watterson-highlat-moderate/1': dict(delay_samples=144, spread_hz=10., reference='ITU-R F.1487 Annex 3 §4.2'),
    'watterson-highlat-disturbed/1': dict(delay_samples=336, spread_hz=30., reference='ITU-R F.1487 Annex 3 §4.3'),
    'watterson-2ms-0.5hz/1': dict(delay_samples=96, spread_hz=.5, reference='MIL-STD-188-110C w/Change 1 5.3.2.5 Table XVI'),
    'watterson-2ms-5hz/1': dict(delay_samples=96, spread_hz=5., reference='MIL-STD-188-110C w/Change 1 5.3.2.5 Table XVI'),
    'watterson-5ms-1hz/1': dict(delay_samples=240, spread_hz=1., reference='MIL-STD-188-110C w/Change 1 5.3.2.5 Table XVI'),
    'watterson-5ms-5hz/1': dict(delay_samples=240, spread_hz=5., reference='MIL-STD-188-110C w/Change 1 5.3.2.5 Table XVI'),
}


@dataclass(frozen=True)
class ChannelSpec:
    model: str = 'awgn/1'
    schema: str = SCHEMA
    sample_rate_hz: int = RATE
    block_samples: int = 480
    first_path_delay_samples: int = 2400
    level_policy: str = 'fixed-tx-rms-012/1'
    root_seed_hex: str = ''
    realization_group: str = ''
    replicate: int = 0
    direction: str = 'A->B'
    noise_enabled: bool = True
    snr_db: float = 20.
    snr_reference_hz: int = 2500
    receive_gain: float = 1.
    headroom_profile: str = 'nominal/1'
    offset_hz: float = 0.
    drift_hz_per_s: float = 0.
    phase0_rad: float = 0.
    horizon_samples: int = RATE*600
    signal_band_hz: tuple = (300., 2700.)
    blackouts: tuple = ()
    impulsive: dict | None = None
    interferers: tuple = ()

    def validate(self):
        canonical(asdict(self))  # also rejects NaN/Infinity recursively
        if self.model not in ('identity/1', 'awgn/1', *PRESETS):
            raise ValueError('unknown model; use an immutable model ID')
        if (self.schema, self.sample_rate_hz, self.block_samples, self.first_path_delay_samples,
            self.level_policy) != (SCHEMA, RATE, 480, 2400, 'fixed-tx-rms-012/1'):
            raise ValueError('unsupported channel contract, rate, latency or level policy')
        if not re.fullmatch('[0-9a-f]{32}', self.root_seed_hex) or not self.realization_group:
            raise ValueError('a canonical 128-bit root seed and realization group are required')
        if not re.fullmatch(r'([A-Z])->(?!\1)[A-Z]', self.direction) or type(self.replicate) is not int or self.replicate < 0:
            raise ValueError('invalid direction or replicate')
        if type(self.horizon_samples) is not int or not 0 < self.horizon_samples < 2**50:
            raise ValueError('positive bounded integer horizon required')
        if type(self.noise_enabled) is not bool or self.snr_reference_hz not in (2500, 3000):
            raise ValueError('invalid noise convention')
        if not 0 < self.receive_gain <= 1 or not -100 <= self.snr_db <= 200:
            raise ValueError('invalid level or SNR')
        if self.headroom_profile not in ('nominal/1', 'fixed-rx-quarter/1', 'float-calibration/1'):
            raise ValueError('unknown headroom profile')
        if self.headroom_profile == 'fixed-rx-quarter/1' and self.receive_gain != .25:
            raise ValueError('quarter-gain policy requires receive_gain=0.25')
        if self.noise_enabled and self.snr_db < 0 and self.headroom_profile == 'nominal/1':
            raise ValueError('negative SNR requires an explicit headroom profile')
        if len(self.signal_band_hz) != 2 or not 60 <= self.signal_band_hz[0] < self.signal_band_hz[1] <= 3150:
            raise ValueError('signal band outside validated passband')
        shifts = (self.offset_hz, self.offset_hz+self.drift_hz_per_s*self.horizon_samples/RATE)
        if self.signal_band_hz[0]+min(shifts) < 60 or self.signal_band_hz[1]+max(shifts) > 3150:
            raise ValueError('offset/drift schedule leaves validated passband')
        previous = -1
        for start, end in self.blackouts:
            if type(start) is not int or type(end) is not int or not 0 <= start < end <= self.horizon_samples or start < previous:
                raise ValueError('blackouts require ordered disjoint sample intervals within the horizon')
            previous = end
        if self.model == 'identity/1' and (self.noise_enabled or self.offset_hz or self.drift_hz_per_s or self.phase0_rad or self.blackouts
                                           or self.impulsive or self.interferers):
            raise ValueError('identity forbids impairments; choose awgn/1 with noise_enabled=false for filtered control')
        validate_interference(self)


# Off by default and then absent from plans, receipts and checkpoints.
OPTIONAL = dict(impulsive=None, interferers=())
INTERFERER_FIELDS = {
    'cw/1': {'kind', 'sir_db', 'offset_hz'},
    'sweep/1': {'kind', 'sir_db', 'offset_hz', 'span_hz', 'period_s'},
    'keyed-audio/1': {'kind', 'sir_db', 'offset_hz', 'period_s', 'duty', 'source_sha256'},
}


def spec_dict(spec):
    return {k: v for k, v in asdict(spec).items() if not (k in OPTIONAL and not v)}


def _number(value, lo, hi, name):
    if type(value) not in (int, float) or not lo <= value <= hi:
        raise ValueError(f'{name} must be a number in {lo}..{hi}')


def validate_interference(spec):
    p = spec.impulsive
    if p is not None:
        if not isinstance(p, dict) or set(p) != {'model', 'A', 'gamma', 'emission_ms'} or p['model'] != 'middleton-class-a/1':
            raise ValueError('impulsive noise is {model: middleton-class-a/1, A, gamma, emission_ms}')
        _number(p['A'], 1e-3, 10, 'Class A impulsive index A')
        _number(p['gamma'], 1e-4, 100, 'Class A Gaussian-to-impulsive power ratio gamma')
        _number(p['emission_ms'], 1, 1000, 'emission duration')
        if not spec.noise_enabled:
            raise ValueError('impulsive noise takes its power from snr_db; enable noise')
    if not isinstance(spec.interferers, (list, tuple)):
        raise ValueError('interferers is a list')
    center = sum(spec.signal_band_hz)/2
    for i in spec.interferers:
        if not isinstance(i, dict) or set(i) != INTERFERER_FIELDS.get(i.get('kind'), ()):
            raise ValueError(f'interferer fields by kind: {INTERFERER_FIELDS}')
        _number(i['sir_db'], -100, 200, 'sir_db')
        if i['sir_db'] < 0 and spec.headroom_profile == 'nominal/1':
            raise ValueError('negative SIR requires an explicit headroom profile')
        if i['kind'] == 'keyed-audio/1':
            _number(i['offset_hz'], -3000, 3000, 'keyed-audio offset_hz')
            _number(i['period_s'], .01, 3600, 'keying period_s')
            _number(i['duty'], 1e-3, 1, 'keying duty')
            if round(i['duty']*round(i['period_s']*RATE)) < 1:
                raise ValueError('keying is on for no whole sample')
            if not isinstance(i['source_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', i['source_sha256']):
                raise ValueError('keyed audio names its source by sha256')
            continue
        _number(i['offset_hz'], -3000, 3000, 'interferer offset_hz')
        ends = [center+i['offset_hz']]
        if i['kind'] == 'sweep/1':
            _number(i['span_hz'], -3000, 3000, 'sweep span_hz')
            _number(i['period_s'], .01, 3600, 'sweep period_s')
            ends.append(ends[0]+i['span_hz'])
        if min(ends) < 60 or max(ends) > 3150:
            raise ValueError('interferer frequency leaves validated passband')


def source_sha256(pcm):
    return hashlib.sha256(np.asarray(pcm, dtype='<f8').tobytes()).hexdigest()


def read_source(path, sha256):
    """48 kHz mono little-endian float64 PCM, the bench's capture format; its file hash is its source_sha256."""
    raw = open(path, 'rb').read()
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise ValueError(f'keyed audio source {path} differs from sha256 {sha256}')
    if len(raw) % 8:
        raise ValueError(f'keyed audio source {path} is not float64 PCM')
    return np.frombuffer(raw, dtype='<f8')


class IndexedFIR:
    """Indexed stationary real field. Fixed 4096-point tiles, causal prehistory.

    `draw(key, start, count)` supplies the input at any index; `lead` input samples
    of lookahead centre a symmetric filter on its input.
    """
    def __init__(self, key, h, *, draw=normal, lead=0):
        self.key, self.h, self.cache = key, np.asarray(h), OrderedDict()
        self.draw, self.lead = draw, lead
        self.tile = 4096
        self.nfft = fft.next_fast_len(self.tile + len(h)-1)
        self.response = fft.rfft(h, self.nfft, workers=1)

    def samples(self, start, count):
        parts = []
        while count:
            tile, offset = divmod(start, self.tile)
            if tile not in self.cache:
                x = self.draw(self.key, tile*self.tile-len(self.h)+1+self.lead, self.tile+len(self.h)-1)
                y = fft.irfft(fft.rfft(x, self.nfft, workers=1)*self.response, self.nfft, workers=1)
                self.cache[tile] = y[len(self.h)-1:len(self.h)-1+self.tile].copy()
                if len(self.cache) > 4:
                    self.cache.popitem(last=False)
            n = min(count, self.tile-offset)
            parts.append(self.cache[tile][offset:offset+n])
            start, count = start+n, count-n
        return np.concatenate(parts) if parts else np.empty(0)


class Tap:
    """Gaussian spectrum at 32*spread Hz; linear interpolation to bus time.

    h[n] = exp(-pi²*(n/32)²), n=-96..96, normalized by ensemble energy.
    This shapes white noise with sqrt of the Gaussian power spectrum, sigma
    spread/2. No finite-record or instantaneous normalization is performed.
    """
    def __init__(self, spec, tap, *, spread=None, component=None):
        self.spread = PRESETS[spec.model]['spread_hz'] if spread is None else spread
        self.rate = 32*self.spread
        self.stride = round(RATE/self.rate)
        h = np.exp(-np.pi**2*(np.arange(-96, 97)/32)**2)
        self.h = h / np.sqrt(np.sum(h*h))
        fields = dict(root_seed_hex=spec.root_seed_hex, realization_group=spec.realization_group,
                      replicate=spec.replicate, direction=spec.direction, component=component or f'tap{tap}')
        self.keys = {q: key_for(**fields, quadrature=q) for q in ('I', 'Q')}
        self.i, self.q = (IndexedFIR(self.keys[q], self.h) for q in ('I', 'Q'))
        self.interpolated = OrderedDict()

    def native(self, start, count):
        return (self.i.samples(start, count) + 1j*self.q.samples(start, count))/np.sqrt(2)

    def samples(self, start, count):
        if count <= 0:
            return self._interpolate(start, count)
        parts = []
        while count:
            tile, offset = divmod(start, 4096)
            key = (self.stride, tile)
            if key not in self.interpolated:
                # Fading depends only on indices and seed, never on incoming
                # PCM; caching preserves the original pointwise arithmetic.
                self.interpolated[key] = self._interpolate(tile*4096, 4096)
                if len(self.interpolated) > 4:
                    self.interpolated.popitem(last=False)
            n = min(count, 4096-offset)
            parts.append(self.interpolated[key][offset:offset+n])
            start, count = start+n, count-n
        return parts[0].copy() if len(parts) == 1 else np.concatenate(parts)

    def _interpolate(self, start, count):
        indices = np.arange(start, start+count, dtype=np.int64)
        lo, rem = np.divmod(indices, self.stride)
        first, last = int(lo[0]), int(lo[-1])+1
        z = self.native(first, last-first+1)
        fraction = rem/self.stride
        return z[lo-first] * (1-fraction) + z[lo-first+1] * fraction


class ClassA:
    """Middleton Class A receiver noise: Gaussian plus emissions gated after the receiver filter.

    Emissions arrive as a Poisson process at A/T per second and each lasts T, so the number
    overlapping any sample is Poisson(A). With m overlapping, a sample is zero-mean Gaussian of
    variance (m/A+gamma)/(1+gamma) times the AWGN variance: the Class A first-order law, and the
    same mean power as AWGN at the same snr_db. Arrival tiles are indexed like the fields; a
    tile's count sums Poisson draws of mean at most one, so inversion stays exact and portable.
    """
    tile = 4096
    stride = 2**20  # Philox counters per arrival tile, far above the bounded mean of 853

    def __init__(self, parameters, fields, gaussian):
        self.A, self.gamma = float(parameters['A']), float(parameters['gamma'])
        self.duration = round(parameters['emission_ms']*RATE/1000)
        self.mean_arrivals = self.A*self.tile/self.duration
        self.parts = math.ceil(self.mean_arrivals)
        self.keys = {q: key_for(**fields, component='impulsive', quadrature=q) for q in ('arrivals', 'noise')}
        self.gaussian, self.field = gaussian, IndexedFIR(self.keys['noise'], coefficients().real)
        self.tiles = OrderedDict()

    def arrivals(self, tile):
        if tile not in self.tiles:
            base = tile*self.stride
            count = int(poisson(uniform(self.keys['arrivals'], base, self.parts), self.mean_arrivals/self.parts).sum())
            self.tiles[tile] = np.sort(tile*self.tile + (uniform(self.keys['arrivals'], base+self.parts, count)*self.tile).astype(np.int64))
            if len(self.tiles) > 64 + self.duration//self.tile:
                self.tiles.popitem(last=False)
        return self.tiles[tile]

    def occupancy(self, start, count):
        t = np.arange(start, start+count, dtype=np.int64)
        a = np.concatenate([self.arrivals(k) for k in range((start-self.duration+1)//self.tile, (start+count-1)//self.tile+1)])
        return np.searchsorted(a, t, 'right')-np.searchsorted(a, t-self.duration, 'right')

    def samples(self, start, count):
        m = self.occupancy(start, count)
        return (math.sqrt(self.gamma)*self.gaussian.samples(start, count) +
                np.sqrt(m/self.A)*self.field.samples(start, count))/math.sqrt(1+self.gamma)

    def receipt(self):
        return dict(law='middleton-class-a/1', emission_samples=self.duration,
                    arrivals_generator='philox-uniform/poisson-inversion/1', arrival_draws_per_tile=self.parts,
                    arrivals_per_second=self.A*RATE/self.duration, gaussian_power_fraction=self.gamma/(1+self.gamma),
                    gating='piecewise-constant after receiver filter', arrival_tile_samples=self.tile,
                    arrival_counter_stride=self.stride, keys=self.keys)


@lru_cache(maxsize=1)
def _power_response():
    f, response = signal.freqz(coefficients().real, worN=262144, fs=RATE)
    return f, abs(response)**2


ACTIVE_FRAME_SAMPLES = 480
ACTIVE_THRESHOLD_DB = 20.
ACTIVE_MINIMUM = .01


def active_samples(pcm):
    """Samples of 10 ms frames whose mean power is within ACTIVE_THRESHOLD_DB of the strongest frame's.

    Frames start at sample 0; a final partial frame is a frame. Refuses a source under ACTIVE_MINIMUM active.
    """
    pcm = np.asarray(pcm, dtype=float)
    if pcm.ndim != 1 or not len(pcm) or not np.isfinite(pcm).all() or not pcm.any():
        raise ValueError('keyed audio source must be finite nonzero mono PCM')
    edges = np.arange(0, len(pcm), ACTIVE_FRAME_SAMPLES)
    lengths = np.diff(np.append(edges, len(pcm)))
    power = np.add.reduceat(pcm**2, edges)/lengths
    active = np.repeat(power >= power.max()*10**(-ACTIVE_THRESHOLD_DB/10), lengths)
    if active.mean() < ACTIVE_MINIMUM:
        raise ValueError(f'keyed audio source is active for under {ACTIVE_MINIMUM:.0%} of its samples')
    return active


def keyed_audio(pcm, offset_hz):
    """The source's circular analytic signal, its mean power through the receiver filter at offset_hz over
    its active samples, the passband fraction of its whole power, and the active-sample mask."""
    active = active_samples(pcm)
    # Circular analytic signal: the loop is the periodic extension.
    audio = signal.hilbert(np.asarray(pcm, dtype=float))
    transform = fft.fft(audio, workers=1)
    grid, response = _power_response()
    gain = np.interp(abs(fft.fftfreq(len(audio), 1/RATE)+offset_hz), grid, response)
    spectrum = abs(transform)**2
    fraction = float(np.sum(spectrum*gain)/np.sum(spectrum))
    if fraction < .01:
        raise ValueError('keyed audio keeps under 1% of its power in the receiver passband at this offset')
    filtered = fft.ifft(transform*np.sqrt(gain), workers=1)
    return audio, .5*float(np.mean(abs(filtered[active])**2)), fraction, active


class Interferer:
    """An unfaded interferer through the receiver filter, centred so keying times are output times.

    Power after the receiver filter and before receive gain is the reference signal power less
    sir_db, while keyed. CW and sweep sit offset_hz from the signal-band centre; a sweep moves
    span_hz and back each period. Keyed audio plays the caller's PCM, translated by offset_hz,
    for duty of each period, resuming where it stopped. Its power is the mean of the translated,
    filtered loop over the source's active samples (see active_samples), so sir_db holds while
    the source transmits and its silences stay silent. Philox draws set the starting phase and,
    for keyed audio, the active loop sample it starts from.
    """
    def __init__(self, spec, index, value, fields, sources):
        self.value = value
        self.key = key_for(**fields, component=f'interferer{index}', quadrature='phase')
        self.phase0 = 2*np.pi*float(uniform(self.key, 0, 1)[0])
        self.power = .12**2*10**(-value['sir_db']/10)
        self.frequency = sum(spec.signal_band_hz)/2+value['offset_hz']
        if value['kind'] == 'keyed-audio/1':
            pcm = next((x for x in sources if source_sha256(x) == value['source_sha256']), None)
            if pcm is None:
                raise ValueError('keyed audio source not supplied')
            audio, filtered, self.passband_fraction, active = keyed_audio(pcm, value['offset_hz'])
            self.audio = audio*math.sqrt(self.power/filtered)
            self.active_fraction = float(active.mean())
            starts = np.flatnonzero(active)
            self.start = int(starts[int(uniform(self.key, 1, 1)[0]*len(starts))])
            self.period = round(value['period_s']*RATE)
            self.on = round(value['duty']*self.period)
        elif value['kind'] == 'sweep/1':
            self.period = round(value['period_s']*RATE)
        self.field = IndexedFIR(self, coefficients().real, draw=lambda me, start, count: me.raw(start, count),
                                lead=(TAPS-1)//2)

    def raw(self, start, count):
        n = np.arange(start, start+count, dtype=np.int64)
        kind = self.value['kind']
        if kind == 'keyed-audio/1':
            k, r = np.divmod(n, self.period)
            z = self.audio[(self.start+k*self.on+r) % len(self.audio)]*np.exp(1j*(self.phase0+2*np.pi*self.value['offset_hz']*n/RATE))
            return np.where(r < self.on, z.real, 0.)
        cycles = self.frequency*n/RATE
        if kind == 'sweep/1':
            k, r = np.divmod(n, self.period)
            u = r/self.period
            # Integral of the 0..1..0 triangle over periods, in units of period.
            cycles = cycles+self.value['span_hz']*self.period/RATE*(k*.5+np.where(u < .5, u*u, 2*u-u*u-.5))
        return math.sqrt(2*self.power)*np.cos(self.phase0+2*np.pi*np.mod(cycles, 1))

    def samples(self, start, count):
        return self.field.samples(start, count)

    def receipt(self):
        extra = dict(on_samples=self.on, period_samples=self.period, passband_fraction=self.passband_fraction,
                     start_sample=self.start, active_fraction=self.active_fraction,
                     active_threshold_db=ACTIVE_THRESHOLD_DB, active_frame_samples=ACTIVE_FRAME_SAMPLES) \
            if self.value['kind'] == 'keyed-audio/1' else \
            dict(period_samples=self.period) if self.value['kind'] == 'sweep/1' else {}
        return dict(self.value, filtered_power_before_gain=self.power, start_frequency_hz=self.frequency if self.value['kind'] != 'keyed-audio/1' else None,
                    phase0_rad=self.phase0, key=self.key, filter='receiver analytic-kaiser3585/1 real part, centred', **extra)


@lru_cache(maxsize=1)
def environment():
    """The numerics behind this host's channel samples: libm, SIMD dispatch and FFT builds differ in the last bits."""
    from numpy._core._multiarray_umath import __cpu_features__
    blas = np.show_config(mode='dicts')['Build Dependencies']['blas']
    return dict(python=sys.version, numpy=np.__version__, scipy=scipy.__version__, platform=platform.platform(),
                machine=platform.machine(), simd=sorted(k for k, on in __cpu_features__.items() if on),
                blas=dict(name=blas['name'], version=blas['version'], configuration=blas['openblas configuration']))


class LevelStats:
    def __init__(self):
        self.count = self.active_count = self.clipping_count = self.nonfinite_count = 0
        self.energy = self.active_energy = self.peak = 0.

    def add(self, x, duplicate=None):
        # Active mask is explicit: nonzero input samples, not an AGC threshold.
        finite = np.isfinite(x)
        good = x[finite]
        magnitude = abs(good)
        nonfinite = int(np.count_nonzero(~finite))
        clipping = int(np.count_nonzero(magnitude >= 1))
        active = int(np.count_nonzero(good))
        energy = math.fsum(good*good)
        peak = float(magnitude.max(initial=0))
        self.count += len(x)
        self.nonfinite_count += nonfinite
        self.clipping_count += clipping
        self.active_count += active
        self.energy += energy
        self.active_energy = self.energy
        self.peak = max(self.peak, peak)
        if duplicate is not None:
            # Identical bus/RX blocks share reductions, not accumulated state;
            # each accumulator retains its original floating-point add order.
            duplicate.count += len(x)
            duplicate.nonfinite_count += nonfinite
            duplicate.clipping_count += clipping
            duplicate.active_count += active
            duplicate.energy += energy
            duplicate.active_energy = duplicate.energy
            duplicate.peak = max(duplicate.peak, peak)

    def receipt(self):
        return dict(vars(self), rms=math.sqrt(self.energy/self.count) if self.count else None,
                    active_rms=math.sqrt(self.energy/self.active_count) if self.active_count else None,
                    active_mask='sample != 0', full_scale=1.)


def spec_from_dict(value):
    if value.get('schema') == 'hfinterop.channel/2':
        if __package__:
            from .propagation import ChannelSpec2
        else:
            from propagation import ChannelSpec2
        return ChannelSpec2(**value)
    return ChannelSpec(**value)


class Channel:
    def __new__(cls, spec, sources=()):
        if cls is Channel and spec.schema == 'hfinterop.channel/2':
            if __package__:
                from .propagation_channel import PropagationChannel
            else:
                from propagation_channel import PropagationChannel
            return object.__new__(PropagationChannel)
        return object.__new__(cls)

    def __init__(self, spec, sources=()):
        spec.validate()
        self.spec, self.at = spec, 0
        self.fir = None if spec.model == 'identity/1' else AnalyticFilter()
        self.padding = Delay(2400 if self.fir is None else 488, float if self.fir is None else complex)
        self.taps = [Tap(spec, i) for i in range(2)] if spec.model in PRESETS else []
        self.excess = Delay(PRESETS[spec.model]['delay_samples'], complex) if self.taps else None
        self.key_fields = dict(root_seed_hex=spec.root_seed_hex, realization_group=spec.realization_group,
                               replicate=spec.replicate, direction=spec.direction, component='receiver', quadrature='noise')
        self.noise_key = key_for(**self.key_fields)
        self.noise = IndexedFIR(self.noise_key, coefficients().real)
        random = {k: v for k, v in self.key_fields.items() if k not in ('component', 'quadrature')}
        self.impulsive = ClassA(spec.impulsive, random, self.noise) if spec.impulsive else None
        self.interferers = [Interferer(spec, i, v, random, sources) for i, v in enumerate(spec.interferers)]
        gain = filter_receipt()['reference_integrals_hz'][str(spec.snr_reference_hz)]
        self.noise_variance = .12**2*10**(-spec.snr_db/10)*RATE/(2*gain) if spec.noise_enabled else 0.
        self.stats = {name: LevelStats() for name in ('tx', 'signal', 'noise', *(('interference',) if self.interferers else ()), 'output', 'rx')}
        self.last_signal = self.last_noise = self.last_interference = np.empty(0)
        self.blackout_signal_samples = 0

    def process(self, samples):
        x = np.asarray(samples, dtype=float)
        if x.ndim != 1 or self.at+len(x) > self.spec.horizon_samples:
            raise ValueError('channel needs mono samples within the declared horizon')
        if not len(x):
            return x.copy()
        self.stats['tx'].add(x)
        if not np.isfinite(x).all():
            raise ValueError('nonfinite TX invalidates channel')
        z = self.padding.process(x if self.fir is None else self.fir.process(x))
        if self.taps:
            z = (self.taps[0].samples(self.at, len(x))*z +
                 self.taps[1].samples(self.at, len(x))*self.excess.process(z))/np.sqrt(2)
        if self.fir is not None:
            t = np.arange(self.at, self.at+len(x), dtype=np.float64)/RATE
            phase = self.spec.phase0_rad + 2*np.pi*(self.spec.offset_hz*t + .5*self.spec.drift_hz_per_s*t*t)
            s = np.real(z*np.exp(1j*phase))
        else:
            s = z.copy()
        for start, end in self.spec.blackouts:
            lo, hi = max(start-self.at, 0), min(end-self.at, len(x))
            if hi > lo:
                self.blackout_signal_samples += int(np.count_nonzero(abs(s[lo:hi]) > 1e-10))
                s[lo:hi] = 0
        out = self._receive(s)
        self.stats['output'].add(out, duplicate=self.stats['rx'])
        self.at += len(x)
        return out

    def _receive(self, s):
        """Add receiver noise and interference to the propagated signal, then apply fixed gain."""
        count = len(s)
        if not self.spec.noise_enabled:
            n = np.zeros(count)
        else:
            n = (self.impulsive or self.noise).samples(self.at, count)*math.sqrt(self.noise_variance)
        if self.interferers:
            q = sum(i.samples(self.at, count) for i in self.interferers)
            out = (s+n+q)*self.spec.receive_gain
            self.last_interference = q*self.spec.receive_gain
            self.stats['interference'].add(q)
        else:
            out = (s+n)*self.spec.receive_gain
        self.last_signal, self.last_noise = s*self.spec.receive_gain, n*self.spec.receive_gain
        for name, value in (('signal', s), ('noise', n)):
            self.stats[name].add(value)
        return out

    def receipt(self):
        receipt = dict(schema=SCHEMA, implementation='hfinterop-channel/1', parameters=spec_dict(self.spec),
                    model_family='watterson/1' if self.taps else self.spec.model,
                    expanded_preset=dict(PRESETS[self.spec.model], mean_tap_powers=[.5, .5], centroids_hz=[0, 0]) if self.taps else None,
                    randomness_used=bool(self.spec.noise_enabled or self.taps or self.interferers),
                    key_derivation=dict(schema=SCHEMA, **self.key_fields),
                    keys=dict(noise=self.noise_key, taps=[t.keys for t in self.taps]),
                    generator='Philox4x32-10/box-muller-midpoint32/1',
                    filter=None if self.fir is None else filter_receipt(),
                    noise_prefilter_variance=self.noise_variance,
                    reference_signal_power_before_gain=.12**2,
                    reference_signal_power_after_gain=(.12*self.spec.receive_gain)**2,
                    reference_noise_power_after_gain=(.12*self.spec.receive_gain)**2*10**(-self.spec.snr_db/10) if self.spec.noise_enabled else 0.,
                    initialization=dict(signal='zero history', noise_prehistory_samples=TAPS-1,
                                        tap_prehistory_native_samples=192, measurement_start_sample=0),
                    tap_filter=dict(rate_hz=self.taps[0].rate, support=193, interpolation='linear/1',
                                    coefficient_sha256=hashlib.sha256(self.taps[0].h.astype('<f8').tobytes()).hexdigest()) if self.taps else None,
                    environment=environment(),
                    replay_tier='exact integers; locked-build samples; portable DSP tolerance',
                    samples=self.at, levels={k: v.receipt() for k, v in self.stats.items()},
                    blackout_signal_samples=self.blackout_signal_samples,
                    linear_valid=not any(self.stats[k].clipping_count or self.stats[k].nonfinite_count for k in ('tx', 'output', 'rx')))
        if self.impulsive:
            receipt['impulsive'] = dict(self.impulsive.receipt(), level_policy='mean noise power equals AWGN at snr_db; gamma splits it')
        if self.interferers:
            receipt['interferers'] = [dict(i.receipt(), level_policy='sir_db below reference signal power while keyed')
                                      for i in self.interferers]
        return receipt

    def checkpoint(self):
        def encode(x):
            return dict(real=x.real.tolist(), imag=x.imag.tolist()) if np.iscomplexobj(x) else x.tolist()
        state = dict(schema='hfinterop.channel-checkpoint/1', spec=spec_dict(self.spec), at=self.at,
                     padding=encode(self.padding.history), excess=encode(self.excess.history) if self.excess else None,
                     fir={k: encode(getattr(self.fir, k)) for k in ('history', 'pending', 'ready')} if self.fir else None,
                     stats={k: vars(v) for k, v in self.stats.items()}, blackout_signal_samples=self.blackout_signal_samples)
        return dict(state=state, sha256=hashlib.sha256(canonical(state)).hexdigest())

    @classmethod
    def restore(cls, checkpoint, sources=()):
        state = checkpoint['state']
        if state['schema'] == 'hfinterop.channel-checkpoint/2':
            if __package__:
                from .propagation_channel import PropagationChannel
            else:
                from propagation_channel import PropagationChannel
            return PropagationChannel.restore(checkpoint, sources)
        if hashlib.sha256(canonical(state)).hexdigest() != checkpoint['sha256'] or state['schema'] != 'hfinterop.channel-checkpoint/1':
            raise ValueError('checkpoint identity mismatch')
        def decode(x):
            return np.array(x['real']) + 1j*np.array(x['imag']) if isinstance(x, dict) else np.array(x)
        obj = cls(ChannelSpec(**state['spec']), sources)
        obj.at, obj.padding.history = state['at'], decode(state['padding'])
        if obj.excess:
            obj.excess.history = decode(state['excess'])
        if obj.fir:
            for k, v in state['fir'].items():
                setattr(obj.fir, k, decode(v))
        for k, v in state['stats'].items():
            vars(obj.stats[k]).update(v)
        obj.blackout_signal_samples = state['blackout_signal_samples']
        return obj


class Duplex:
    """One causal seam for every pair: receive both, exchange both, transmit both.

    One block of channel processing is scheduled in advance. Removing that block
    from the pure propagation padding preserves exactly 2400 samples at RX.
    The channel state still advances through every sample, including RX gating.
    """
    def __init__(self, spec, reverse=None, *, staged=False, sources=()):
        audio = dict(sources=sources) if sources else {}
        self.ab = Channel(replace(spec, direction='A->B'), **audio)
        self.ba = Channel(replace(reverse, direction='B->A') if reverse else
                          replace(spec, direction='B->A', offset_hz=-spec.offset_hz,
                                  drift_hz_per_s=-spec.drift_hz_per_s, phase0_rad=-spec.phase0_rad), **audio)
        if spec.schema == 'hfinterop.channel/2' or self.ba.spec.schema == 'hfinterop.channel/2':
            for station in ('clock_a','clock_b'):
                if getattr(self.ab,station,None) is None or getattr(self.ba,station,None) is None or getattr(self.ab,station).receipt()!=getattr(self.ba,station).receipt():
                    raise ValueError('directions must share each station clock law and seed')
            if self.ab.clock_enabled and not staged:
                raise ValueError('station clocks require staged local sample mapping')
        self.staged = staged
        self.tx = (np.zeros(480), np.zeros(480))
        self.waiting = False
        # The preceding TX interval adds 480 samples; remove the same amount
        # of nonnegative pure padding, retaining the common 2400-sample delay.
        for c in (self.ab, self.ba):
            if not staged:
                c.padding = Delay(len(c.padding.history)-480, c.padding.history.dtype)
        self.extra_delay_samples = 0

    def advance(self, a, b, *, bus_count=None):
        """Propagate a frozen interval for delivery at its ending boundary."""
        if getattr(self.ab,'clock_enabled',False):
            if not self.staged or bus_count is None or not 0<bus_count<=480:
                raise ValueError('station clocks require an explicit staged bus interval')
            return self.ba.process(b,bus_count=bus_count),self.ab.process(a,bus_count=bus_count)
        if not self.staged or len(a) != len(b) or not 0 < len(a) <= 480:
            raise ValueError('staged duplex needs equal intervals of 1..480 samples')
        heard_b, heard_a = self.ab.process(a), self.ba.process(b)
        return heard_a, heard_b

    def receive(self):
        if self.staged:
            raise RuntimeError('staged duplex uses advance')
        if self.waiting:
            raise RuntimeError('transmit both stations before next receive')
        self.waiting = True
        heard_b, heard_a = self.ab.process(self.tx[0]), self.ba.process(self.tx[1])
        return heard_a, heard_b

    def transmit(self, a, b):
        if not self.waiting or len(a) != 480 or len(b) != 480:
            raise ValueError('duplex requires receive then two 480-sample TX blocks')
        self.tx = (np.array(a, dtype=float, copy=True), np.array(b, dtype=float, copy=True))
        self.waiting = False


class Script:
    """Impairments a session decides while it runs, applied to one transmitter before its channel.

    A keying is a run of transmitted samples with no more than `gap` consecutive zeros inside it,
    so it matches what Keyed with the same hang counts as one transmission.
    fade(at, gain_db) sets the signal gain from sample at onward; lose(at, ordinal) silences
    the ordinal-th keying (1 is the first) that starts at or after sample at; cut(at, ordinal,
    keep) silences that keying from `keep` samples after its start, ending it mid-frame. Noise
    added by the channel is unchanged, so a fade lowers the SNR by its depth.
    """
    def __init__(self, gap=480):
        self.gap, self.at, self.last = gap, 0, None
        self.fades, self.losses, self.cuts, self.keyings = [], [], [], []

    def fade(self, at, gain_db):
        if at < self.at: raise ValueError('a fade cannot start before the current sample')
        self.fades.append((int(at), float(gain_db)))

    def lose(self, at, ordinal):
        self.losses.append(self._later(at, ordinal))

    def cut(self, at, ordinal, keep):
        if type(keep) is not int or keep < 1: raise ValueError('a cut keeps a positive whole number of samples')
        self.cuts.append(dict(self._later(at, ordinal), keep=keep))

    def _later(self, at, ordinal):
        if at < self.at or type(ordinal) is not int or ordinal < 1:
            raise ValueError('a loss or cut names a later keying by its order, counting from 1')
        return dict(after=int(at), ordinal=ordinal)

    def _names(self, rule, begin):
        return begin >= rule['after'] and 1+sum(k['start'] >= rule['after'] for k in self.keyings) == rule['ordinal']

    def process(self, samples):
        raw = np.asarray(samples, dtype=float)
        x, start = raw.copy(), self.at
        for at, gain_db in sorted(self.fades):
            if at < start+len(x): x[max(at-start, 0):] = raw[max(at-start, 0):]*10**(gain_db/20)
        active = start+np.flatnonzero(raw)
        if len(active):
            previous = np.concatenate(([-self.gap-2 if self.last is None else self.last], active[:-1]))
            for begin in active[active-previous > self.gap+1]:
                keep = min((c['keep'] for c in self.cuts if self._names(c, begin)), default=None)
                self.keyings.append(dict(start=int(begin), end=int(begin), lost=any(self._names(loss, begin) for loss in self.losses),
                                         keep=keep))
            owner = np.searchsorted([k['start'] for k in self.keyings], active, side='right')-1
            for i in np.unique(owner): self.keyings[i]['end'] = int(active[owner == i].max())
            lost = np.array([k['lost'] for k in self.keyings])[owner]
            limit = np.array([k['start']+(np.inf if k['keep'] is None else k['keep']) for k in self.keyings])[owner]
            x[active[lost | (active >= limit)]-start] = 0
            self.last = int(active[-1])
        self.at += len(x)
        return x

    def receipt(self):
        return dict(gap_samples=self.gap, fades=[dict(start=a, gain_db=g) for a, g in self.fades], losses=self.losses, cuts=self.cuts,
                    keyings=len(self.keyings), spans=[(k['start'], k['end']) for k in self.keyings], lost=[dict(start=k['start'], end=k['end']) for k in self.keyings if k['lost']],
                    cut=[dict(start=k['start'], end=k['end'], kept=k['keep']) for k in self.keyings
                         if k['keep'] is not None and not k['lost'] and k['end']-k['start'] >= k['keep']])


def _kernel(radius, phases):
    distance = np.arange(phases)[:, None]/phases-np.arange(-radius, radius+1)
    weight = np.sinc(distance)*np.i0(8.6*np.sqrt(np.maximum(0, 1-(distance/(radius+1))**2)))/np.i0(8.6)
    return weight/weight.sum(axis=1)[:, None]


_KERNEL = _kernel(16, 4096)


class ClockDifference:
    """One transmitter heard through sound cards whose sample clocks differ by `ppm`.

    Each keying keeps its start sample and plays at 1 + ppm/1e6 times its rate, so its tones
    shift and its symbols drift against the receiver as they do between two cards. Between
    keyings both stations' timers keep the bench clock. The output trails the input by
    `lookahead` samples so that a faster clock can read ahead; a keying too long for that
    raises. Keyings are separated as in Script.
    """
    radius = 16

    def __init__(self, ppm, *, gap=480, lookahead=1024):
        if not abs(ppm) <= 1000 or lookahead <= self.radius: raise ValueError('clock difference needs |ppm| <= 1000 and room to read ahead')
        self.ppm, self.ratio, self.gap, self.lookahead = float(ppm), 1+ppm*1e-6, gap, lookahead
        self.buffer, self.base, self.at, self.last, self.starts = np.empty(0), 0, 0, None, []

    def process(self, samples):
        x = np.asarray(samples, dtype=float)
        active = self.at+np.flatnonzero(x)
        if len(active):
            previous = np.concatenate(([-self.gap-1 if self.last is None else self.last], active[:-1]))
            self.starts.extend(int(s) for s in active[active-previous > self.gap])
            self.last = int(active[-1])
        self.buffer = np.concatenate((self.buffer, x))
        u = np.arange(self.at, self.at+len(x))-self.lookahead
        self.at += len(x)
        starts = np.array([-2**62, *self.starts, 2**62], dtype=np.int64)
        i = np.searchsorted(starts, u, side='right')-1
        anchor, stop = starts[i], starts[i+1]
        p = np.where(i > 0, anchor+(u-anchor)*self.ratio, u)
        out = self._interpolate(p, anchor, stop)
        following = self.at-self.lookahead
        j = np.searchsorted(starts, following, side='right')-1
        ahead = starts[j]+(following-starts[j])*self.ratio if j > 0 else following
        keep = int(np.floor(min(ahead, following)))-self.radius-1
        if keep > self.base:
            self.buffer, self.base = self.buffer[keep-self.base:], keep
        return out

    def _interpolate(self, p, low, high):
        # Positions round to 1/4096 sample: under 1e-4 rad of phase at 3 kHz.
        steps = np.rint(p*4096).astype(np.int64)
        index = (steps//4096)[:, None]+np.arange(-self.radius, self.radius+1)
        weight = _KERNEL[steps % 4096]
        valid = (index >= np.maximum(low, 0)[:, None]) & (index < high[:, None])
        if np.any(valid & (index >= self.at)): raise ValueError('a keying outran the clock lookahead')
        if np.any(valid & (index < self.base)): raise ValueError('clock history trimmed too early')
        values = np.zeros(index.shape)
        values[valid] = self.buffer[index[valid]-self.base]
        return np.sum(values*weight, axis=1)

    def receipt(self):
        return dict(ppm=self.ppm, ratio=self.ratio, lookahead_samples=self.lookahead, gap_samples=self.gap,
                    kernel=f'kaiser-sinc{2*self.radius+1}', keyings=len(self.starts))


class Keyed:
    """Which samples a station transmits on: from a nonzero sample until `hang` samples after the
    last one, as a PTT that drops a moment after the audio ends. A half-duplex station hears
    nothing on these samples."""
    def __init__(self, hang=480):
        self.hang, self.at, self.last = hang, 0, None

    def mask(self, samples):
        x = np.asarray(samples)
        index = self.at+np.arange(len(x))
        last = np.where(x != 0, index, -2**62)
        last[0] = max(last[0], -2**62 if self.last is None else self.last)
        last = np.maximum.accumulate(last)
        self.at += len(x)
        if len(x): self.last = int(last[-1]) if last[-1] >= 0 else self.last
        return index-last <= self.hang


class Spans:
    """Keyed intervals under the Keyed rule, from nonzero samples."""
    def __init__(self):
        self.rule, self.rows, self.open = Keyed(), [], None

    def add(self, x, at):
        mask = self.rule.mask(x)
        before = np.concatenate(([self.open is not None], mask[:-1]))
        for i in np.flatnonzero(mask != before):
            if mask[i]:
                self.open = at+int(i)
            else:
                self.rows.append((self.open, at+int(i)))
                self.open = None
        return mask

    def all(self, now):
        return self.rows+([(self.open, now)] if self.open is not None else [])


# A path's signal counts as heard above this level under a 0.12 RMS transmitter's level through it.
HEARD_DB = 30.
RECEIVER = ('noise_enabled', 'snr_reference_hz', 'receive_gain', 'headroom_profile', 'impulsive', 'interferers')


def topology(stations, paths):
    """The path matrix by transmitter, then receiver: each path's parameters, or 'none'."""
    return {i: {j: 'none' if paths.get((i, j)) is None else spec_dict(replace(paths[i, j], direction=f'{i}->{j}'))
                for j in stations if j != i} for i in stations}


class Network:
    """Stations sharing one channel. Each ordered pair i->j is its own path, seeded by its direction
    'i->j', or None where j cannot hear i. Station j hears every station it can hear, each through its
    path, plus its own receiver noise.

    A receiver's noise, impulsive noise and interferers are those of its noise path: `noise[j]` names
    its transmitter, else the strongest path (highest snr_db, the earliest transmitter on a tie). Every
    path into it declares the same ones, the same receive gain and headroom. Its other paths carry signal
    only, scaled by their snr_db less the noise path's, so each path keeps its own SNR against the one
    noise; with the strongest path carrying it, none arrives above the reference level. Staged intervals
    only. `heard` holds each path's keyings at its receiver:
    its signal within HEARD_DB of a 0.12 RMS transmitter's level through it, under the Keyed rule.
    """
    def __init__(self, stations, paths, *, noise=None, sources=()):
        self.stations = tuple(stations)
        if len(self.stations) < 2 or len(set(self.stations)) != len(self.stations) or not all(
                isinstance(s, str) and re.fullmatch('[A-Z]', s) for s in self.stations):
            raise ValueError('stations are two or more distinct capital letters')
        if set(paths)-{(i, j) for i in self.stations for j in self.stations if i != j}:
            raise ValueError('paths join two different declared stations')
        self.topology = topology(self.stations, paths)
        self.into, self.paths, self.heard, self.floors = {}, {}, {}, {}
        for j in self.stations:
            heard = [(i, paths[i, j]) for i in self.stations if i != j and paths.get((i, j)) is not None]
            if not heard:
                raise ValueError(f'station {j} hears no other station')
            heard.sort(key=lambda path: (path[0] != (noise or {}).get(j), -path[1].snr_db))
            if noise and j in noise and heard[0][0] != noise[j]:
                raise ValueError(f'station {j} does not hear its noise path {noise[j]}->{j}')
            first = heard[0][1]
            self.into[j] = []
            for i, spec in heard:
                if spec.schema != SCHEMA:
                    raise ValueError('multi-station paths are hfinterop.channel/1')
                if any(getattr(spec, k) != getattr(first, k) for k in RECEIVER):
                    raise ValueError(f'every path into {j} declares the same {", ".join(RECEIVER)}')
                gain = 10**((spec.snr_db-first.snr_db)/20)
                spec = replace(spec, direction=f'{i}->{j}')
                if i != heard[0][0]:
                    spec = replace(spec, noise_enabled=False, impulsive=None, interferers=())
                channel = Channel(spec, sources)
                self.into[j].append((i, channel, gain))
                self.paths[i, j] = channel
                self.heard[i, j] = Spans()
                self.floors[i, j] = .12*spec.receive_gain*gain*10**(-HEARD_DB/20)
        self.links = tuple(self.paths.values())
        self.clipped = {j: 0 for j in self.stations}
        self.at = 0

    def advance(self, *txs):
        """One interval per station, in station order; what each station hears, in the same order."""
        if len(txs) != len(self.stations) or len({len(x) for x in txs}) != 1 or not 0 < len(txs[0]) <= 480:
            raise ValueError('a staged network takes one equal interval of 1..480 samples per station')
        tx = dict(zip(self.stations, txs))
        out = []
        for j in self.stations:
            total = None
            for i, channel, gain in self.into[j]:
                y = channel.process(tx[i])
                s = channel.last_signal if total is None else y*gain
                total = y if total is None else total+s
                self.heard[i, j].add(np.where(abs(s) > self.floors[i, j], s, 0.), self.at)
            self.clipped[j] += int(np.count_nonzero(~np.isfinite(total) | (abs(total) >= 1)))
            out.append(total)
        self.at += len(txs[0])
        return tuple(out)

    def heard_spans(self, receiver, transmitters=None):
        """Keyed spans heard at `receiver`, by transmitter."""
        return {i: self.heard[i, receiver].all(self.at) for i in self.stations
                if (i, receiver) in self.heard and (transmitters is None or i in transmitters)}

    def receipt(self):
        return dict(identity='hfinterop-network/1', stations=list(self.stations), topology=self.topology,
                    heard_db=-HEARD_DB, at=self.at,
                    receivers={j: dict(noise_path=f'{self.into[j][0][0]}->{j}', heard_clipped=self.clipped[j],
                                       linear_valid=not self.clipped[j] and all(
                                           c.receipt()['linear_valid'] for _, c, _ in self.into[j]))
                               for j in self.stations},
                    paths={f'{i}->{j}': dict(gain_db=20*math.log10(g), receiver_noise=c is self.into[j][0][1],
                                             heard=[list(s) for s in self.heard[i, j].all(self.at)], channel=c.receipt())
                           for j in self.stations for i, c, g in self.into[j]})
