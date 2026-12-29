# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Independent statistical analysis of generated fixtures, never modem results.

References specify equations/settings; tolerances are bench engineering limits.
All seeds, durations, estimators and confidence multiplicity are fixed here.
No automatic seed replacement or reference regeneration after a failure.
"""
import argparse
from dataclasses import asdict, replace
import hashlib
import itertools
import json
import math
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np
from scipy import signal, special, stats
from scipy.special import ndtr

if __package__:
    from .channel_filters import RATE, coefficients, filter_receipt
    from .channel_rng import canonical, normal
    from .interop_channel import Channel, ChannelSpec, PRESETS, Tap, source_sha256
else:
    from channel_filters import RATE, coefficients, filter_receipt
    from channel_rng import canonical, normal
    from interop_channel import Channel, ChannelSpec, PRESETS, Tap, source_sha256

REFERENCES = {
    'gaussian_scatter': 'https://www.itu.int/dms_pubrec/itu-r/rec/f/R-REC-F.1487-0-200005-I!!PDF-E.pdf',
    'model_paper': 'https://doi.org/10.1109/TCOM.1970.1090438',
    'independent_description': 'https://www.w7ay.net/site/Applications/cocoaPath/Contents/technical.html',
    'flutter_and_verification': 'https://www.moetronix.com/ae4jy/files/pathsimtech100.pdf',
    'integer_known_answers': 'https://github.com/DEShawResearch/random123/blob/main/tests/kat_vectors',
    'class_a_model': 'https://doi.org/10.1109/TEMC.1977.303527',
}
# Fixed reference tuples, deliberately independent of simulator PRESETS.
REFERENCE_PRESETS = {
    'watterson-good/1': (24, .1), 'watterson-moderate/1': (48, .5),
    'watterson-poor-midlat/1': (96, 1.), 'watterson-poor-f520/1': (96, 1.5),
    'watterson-flutter/1': (24, 10.),
    'watterson-lowlat-quiet/1': (24, .5), 'watterson-lowlat-disturbed/1': (288, 10.),
    'watterson-midlat-nvis/1': (336, 1.), 'watterson-highlat-moderate/1': (144, 10.),
    'watterson-highlat-disturbed/1': (336, 30.),
    'watterson-2ms-0.5hz/1': (96, .5), 'watterson-2ms-5hz/1': (96, 5.),
    'watterson-5ms-1hz/1': (240, 1.), 'watterson-5ms-5hz/1': (240, 5.),
}
# channel-sound covers good, moderate and both poor presets; the flutter fixture covers flutter.
SOUNDED = ('watterson-lowlat-quiet/1', 'watterson-lowlat-disturbed/1', 'watterson-midlat-nvis/1',
           'watterson-highlat-moderate/1', 'watterson-highlat-disturbed/1', 'watterson-2ms-0.5hz/1',
           'watterson-2ms-5hz/1', 'watterson-5ms-1hz/1', 'watterson-5ms-5hz/1')
ROOT = '00000000000000000000000020261203'
# Familywise alpha=.01, union bound over every simultaneous interval: per fading preset, four
# streams of power, two CDFs, centroid, spread and ten ACF parts, plus ten correlations; seven
# per Class A parameter set, of two; one power per sounded path.
ALPHA, MULTIPLICITY = .01, 70*len(REFERENCE_PRESETS) + 2*7 + 2*len(SOUNDED)
Z = float(stats.norm.isf(ALPHA/(2*MULTIPLICITY)))


def fixture(model='awgn/1', **kw):
    return ChannelSpec(**(dict(model=model, root_seed_hex=ROOT, realization_group='reference-statistics/1') | kw))


def validate_filters():
    h = coefficients()
    # Direct DTFT evaluation, independently of the FFT convolution implementation.
    pass_f = np.linspace(60, 3150, 10001)
    stop_f = np.r_[np.linspace(-24000, -60, 30001), np.linspace(3510, 24000, 30001)]
    _, p = signal.freqz(h, worN=pass_f, fs=RATE)
    _, s = signal.freqz(h, worN=stop_f, fs=RATE)
    ripple = float(np.ptp(20*np.log10(abs(p)/2)))
    error = float(max(abs(20*np.log10(abs(p)/2))))
    rejection = float(-20*np.log10(max(abs(s))/2))
    f = np.linspace(250, 2750, 50001)
    _, r = signal.freqz(h.real, worN=f, fs=RATE)
    integral = float(np.trapezoid(abs(r)**2, f))
    receipt = filter_receipt()
    x = np.r_[1., np.zeros(7999)]
    c = Channel(fixture(noise_enabled=False))
    y = c.process(x)
    delay = int(np.argmax(abs(y)))
    energy_error = float(abs(np.sum(y*y)-np.sum(h.real*h.real)))
    return dict(passed=bool(ripple <= .1 and error <= .1 and rejection >= 60 and abs(delay-2400) <= 1 and
                            abs(integral/receipt['reference_integrals_hz']['2500']-1) < 1e-6 and energy_error < 1e-12),
                passband_ripple_db=ripple, passband_max_gain_error_db=error, image_stop_rejection_db=rejection,
                impulse_peak_sample=delay, reference_integral_hz=integral, impulse_energy_error=energy_error,
                filter=receipt)


def validate_awgn():
    rows = []
    count = RATE*40
    tone = .12*np.sqrt(2)*np.cos(2*np.pi*1500*np.arange(count)/RATE)
    for bandwidth, band in ((2500, (250, 2750)), (3000, (0, 3000))):
        for snr in (-10, 0, 10, 20, 30):
            spec = fixture(snr_db=snr, snr_reference_hz=bandwidth,
                           receive_gain=.25 if snr < 0 else 1.,
                           headroom_profile='float-calibration/1')
            c = Channel(spec)
            # Observe the public output, including the real amplitude and gain
            # path. A paired noise-free output separates signal from noise.
            clean = Channel(replace(spec, noise_enabled=False)).process(tone)
            emitted = c.process(tone)
            noise = (emitted-clean)[RATE:]
            f, psd = signal.periodogram(noise, fs=RATE, detrend=False, scaling='density')
            ref = (f >= band[0]) & (f <= band[1])
            measured = float(np.trapezoid(psd[ref], f[ref]))
            signal_power = float(np.mean(clean[RATE:]**2))
            measured_snr = float(10*np.log10(signal_power/measured))
            target = (.12*spec.receive_gain)**2*10**(-snr/10)
            rows.append(dict(snr_reference_hz=bandwidth, reference_band_hz=list(band),
                             snr_db=snr, measured_snr_db=measured_snr,
                             measured_signal_power=signal_power, measured_power=measured,
                             target_power=target, receive_gain=spec.receive_gain,
                             error_db=measured_snr-snr,
                             noise_power_error_db=float(10*np.log10(measured/target))))
    # Shape diagnostics also use emitted noise, with the independently stated
    # amplitude convention removed solely for comparison with unit FIR energy.
    variance = .12**2*10**(-spec.snr_db/10)*RATE/(2*filter_receipt()['reference_integrals_hz'][str(bandwidth)])
    unit = noise/(spec.receive_gain*math.sqrt(variance))
    f, psd = signal.periodogram(unit, fs=RATE, detrend=False, scaling='density')
    innovations = normal(c.noise_key, 0, 524288)
    skew, kurtosis = float(stats.skew(innovations)), float(stats.kurtosis(innovations))
    h = coefficients().real
    acf_error = max(abs(np.dot(unit[:-lag], unit[lag:])/len(unit) - np.dot(h[:-lag], h[lag:]))
                    for lag in (1, 2, 5, 10, 20, 40)) / np.sum(h*h)
    # Integrated PSD bins, including transitions and stopbands; no tail ratios.
    observed, predicted = [], []
    freq, response = signal.freqz(h, worN=262144, fs=RATE)
    for lo, hi in zip(range(0, 4000, 250), range(250, 4250, 250)):
        mask = (f >= lo) & (f < hi)
        m = (freq >= lo) & (freq < hi)
        observed.append(float(np.trapezoid(psd[mask], f[mask])))
        predicted.append(float(2/RATE*np.trapezoid(abs(response[m])**2, freq[m])))
    psd_error = max(abs(np.array(observed)-predicted))/sum(predicted)
    return dict(passed=bool(max(max(abs(r['error_db']), abs(r['noise_power_error_db'])) for r in rows) <= .1 and abs(skew) < .1 and
                            abs(kurtosis) < .2 and abs(np.mean(innovations)) < .01 and acf_error < .02 and psd_error < .01),
                calibration=rows, innovation_mean=float(np.mean(innovations)), skew=skew, excess_kurtosis=kurtosis,
                filtered_acf_max_error=float(acf_error), integrated_psd_bin_max_error=float(psd_error),
                full_band_unit_rms=float(np.std(unit)), samples=len(unit),
                snr3000_minus_snr2500_db=filter_receipt()['snr3000_minus_snr2500_db'],
                flat_band_conversion_db=float(-10*np.log10(3000/2500)),
                reference_bands_hz=filter_receipt()['reference_bands_hz'])


def validate_translation():
    rows = []
    n = RATE*8
    for frequency, offset, drift in ((400, -50, -.05), (1500, 50, .05), (2850, 100, -.01)):
        x = .1*np.cos(2*np.pi*frequency*np.arange(n)/RATE)
        c = Channel(fixture(noise_enabled=False, offset_hz=offset, drift_hz_per_s=drift,
                            horizon_samples=n, signal_band_hz=(frequency-1, frequency+1)))
        y = c.process(x)
        # Independent FFT Hilbert and quadratic fit, excluding both edge regions.
        angle = np.unwrap(np.angle(signal.hilbert(y)))[RATE:-RATE]
        t = np.arange(RATE, n-RATE)/RATE
        fit = np.polyfit(t, angle, 2)
        offset_error = float(fit[1]/(2*np.pi)-frequency-offset)
        drift_error = float(fit[0]/np.pi-drift)
        rows.append(dict(tone_hz=frequency, offset_hz=offset, drift_hz_per_s=drift,
                         offset_error_hz=offset_error, drift_error_hz_per_s=drift_error))
    return dict(passed=all(abs(r['offset_error_hz']) <= .01 and abs(r['drift_error_hz_per_s']) <= max(.0001, .01*abs(r['drift_hz_per_s'])) for r in rows), rows=rows)


def validate_bpsk():
    # A discrete coherent correlator with explicit pulse energy and noise N0/2.
    # Also test the actual bandlimited receiver-noise path through its exact
    # matched-filter variance; the covariance is computed from FIR coefficients.
    c = Channel(fixture())
    n, width = 200000, 16
    pulse = np.cos(2*np.pi*1500*np.arange(width)/RATE)
    pulse /= np.linalg.norm(pulse)
    shaped = c.noise.samples(0, n*width).reshape(n, width) @ pulse
    combined = np.convolve(coefficients().real, pulse[::-1])
    variance = float(np.sum(combined**2))
    standardized = shaped / math.sqrt(variance)
    bits = np.where(normal(c.noise_key, 10000000, n) >= 0, 1., -1.)
    rows = []
    # Correlation between adjacent correlators: thin by 32 to compute confidence
    # on effectively independent trials; use more raw trials for mean estimates.
    for db in (0, 3, 6):
        gamma = 10**(db/10)
        failures = bits*(bits + standardized/math.sqrt(2*gamma)) < 0
        trials = failures[::32]
        expected = float(ndtr(-math.sqrt(2*gamma)))
        count = int(sum(trials))
        lo = float(stats.beta.ppf(ALPHA/6, count, len(trials)-count+1)) if count else 0.
        hi = float(stats.beta.ppf(1-ALPHA/6, count+1, len(trials)-count)) if count < len(trials) else 1.
        rows.append(dict(ebn0_db=db, expected_ber=expected, measured_ber=float(np.mean(failures)),
                         independent_trials=len(trials), errors=count, simultaneous_99_interval=[lo, hi],
                         passed=lo <= expected <= hi))
    return dict(passed=all(r['passed'] for r in rows), detector='coherent BPSK, unit-energy sampled pulse',
                matched_noise_variance=variance, rows=rows)


def cdf_error(samples, cdf):
    x = np.sort(samples)
    f = cdf(x)
    return float(max(np.max(np.arange(1, len(x)+1)/len(x)-f), np.max(f-np.arange(len(x))/len(x))))


def validate_fading(progress=None):
    rows = []
    for model, (_, spread) in REFERENCE_PRESETS.items():
        seconds = max(6000/spread, 600)  # twice minimum to exceed 10k independent draws
        rate = 32*spread
        count = round(seconds*rate)
        streams = [[] for _ in range(4)]
        psds = [[] for _ in range(4)]
        acfs = [[] for _ in range(4)]
        powers = [[] for _ in range(4)]
        lag_indices = [0, 8, 16, 32, 64]
        for seed in range(10):
            for index, (direction, tap) in enumerate((('A->B', 0), ('A->B', 1), ('B->A', 0), ('B->A', 1))):
                t = Tap(fixture(model, replicate=seed, direction=direction), tap)
                x = t.native(0, count)
                streams[index].append(x[::64])  # R(2/spread)=exp(-2*pi²), negligible dependence
                powers[index].append(float(np.mean(abs(x)**2)))
                acfs[index].append([complex(np.vdot(x[:len(x)-lag] if lag else x, x[lag:])/(len(x)-lag)) for lag in lag_indices])
                f, p = signal.welch(x, fs=rate, window='hann', nperseg=8192, noverlap=4096,
                                    detrend=False, return_onesided=False, scaling='density')
                order = np.argsort(f)
                psds[index].append(p[order])
            if progress:
                progress(model, seed)
        f = f[order]
        thinned = [np.concatenate(s) for s in streams]
        for index, x in enumerate(thinned):
            power = float(np.mean(powers[index]))
            p = np.mean(psds[index], axis=0)
            centroid = float(np.sum(f*p)/sum(p))
            width = float(2*np.sqrt(np.sum((f-centroid)**2*p)/sum(p)))
            acf = np.mean(acfs[index], axis=0)/power
            expected = np.exp(-2*np.pi**2*(spread/2)**2*(np.array(lag_indices)/rate)**2)
            acf_error = float(max(abs(acf-expected)))
            envelope_error = cdf_error(abs(x), lambda r: -np.expm1(-r*r))
            phase_error = cdf_error((np.angle(x)+np.pi)/(2*np.pi), lambda u: u)
            # Compare integrated spectrum CDF rather than unstable tail ratios.
            psd_error = float(max(abs(np.cumsum(p)/sum(p) - ndtr((f+(f[1]-f[0])/2)/(spread/2)))))
            iq_corr = float(abs(np.corrcoef(x.real, x.imag)[0, 1]))
            mean = float(abs(np.mean(x)))
            imbalance = float(abs(np.var(x.real)-np.var(x.imag)))
            power_db = float(10*np.log10(power))
            pmean = float(np.mean(abs(x)**2))
            power_ci = [pmean-Z*float(np.std(abs(x)**2))/math.sqrt(len(x)), pmean+Z*float(np.std(abs(x)**2))/math.sqrt(len(x))]
            # Ten independent seed records supply block uncertainty for the
            # correlated spectral/ACF estimators. Student intervals use the
            # same predeclared Bonferroni family, not independent-sample errors.
            tcritical = float(stats.t.isf(ALPHA/(2*MULTIPLICITY), 9))
            def block_interval(values):
                values = np.asarray(values, dtype=float)
                center = np.mean(values, axis=0)
                half = tcritical*np.std(values, axis=0, ddof=1)/math.sqrt(len(values))
                return np.stack((center-half, center+half), axis=-1).tolist()
            centroids = [np.sum(f*spectrum)/sum(spectrum) for spectrum in psds[index]]
            spreads = [2*np.sqrt(np.sum((f-center)**2*spectrum)/sum(spectrum))
                       for center, spectrum in zip(centroids, psds[index])]
            seed_acfs = np.asarray(acfs[index])/np.asarray(powers[index])[:, None]
            rows.append(dict(model=model, stream=index, duration_per_seed_s=seconds, seeds=list(range(10)),
                             effective_samples=len(x), mean_power_error_db=power_db, ensemble_power=power,
                             power_simultaneous_99_interval=power_ci, complex_mean_magnitude=mean, iq_variance_difference=imbalance,
                             envelope_cdf_max_error=envelope_error, phase_cdf_max_error=phase_error,
                             cdf_simultaneous_99_half_band=float(math.sqrt(math.log(2*MULTIPLICITY/ALPHA)/(2*len(x)))),
                             centroid_hz=centroid, fitted_2sigma_hz=width, acf_max_error=acf_error, psd_cdf_max_error=psd_error,
                             centroid_simultaneous_99_interval=block_interval(centroids),
                             spread_simultaneous_99_interval=block_interval(spreads),
                             acf_simultaneous_99_intervals=dict(real=block_interval(seed_acfs.real), imag=block_interval(seed_acfs.imag)),
                             iq_correlation=iq_corr, passed=bool(abs(power_db) <= .2 and envelope_error <= .02 and phase_error <= .02 and
                             abs(centroid) <= max(.002, .02*spread) and abs(width/spread-1) <= .05 and acf_error <= .03 and
                             psd_error <= .02 and iq_corr < .03 and mean < .03 and imbalance < .03)))
        correlations = [float(abs(np.corrcoef(thinned[i], thinned[j])[0, 1])) for i in range(4) for j in range(i)]
        noise = normal(Channel(fixture()).noise_key, 0, len(thinned[0]))
        correlations += [float(abs(np.corrcoef(x, noise)[0, 1])) for x in thinned]
        # Bus interpolation checked over a complete tile boundary and all phases.
        t = Tap(fixture(model), 0)
        indices = np.arange(0, RATE*4)
        interpolated = t.samples(0, len(indices))
        native = t.native(-16, math.ceil(len(indices)/t.stride)+33)
        # Independent windowed-sinc reconstruction at sparse, irregular bus points.
        probes = indices[::137]
        u = probes/t.stride
        centers = np.floor(u).astype(int)
        offsets = np.arange(-15, 17)
        distance = u[:, None] - (centers[:, None]+offsets)
        weights = np.sinc(distance)*np.sinc(distance/16)
        weights /= np.sum(weights, axis=1)[:, None]
        reference = np.sum(native[centers[:, None]+offsets+16]*weights, axis=1)
        interp_error = float(np.sqrt(np.mean(abs(interpolated[probes]-reference)**2)))
        combined = (thinned[0]+thinned[1])/np.sqrt(2)
        combined_db = float(10*np.log10(np.mean(abs(combined)**2)))
        rows.append(dict(model=model, check='independence/interpolation/ensemble',
                         maximum_cross_correlation=max(correlations), correlation_simultaneous_99_half_band=Z/math.sqrt(len(noise)-3),
                         interpolation_rms_error=interp_error, combined_power_error_db=combined_db,
                         deep_fade_fraction=float(np.mean(abs(combined)**2 < .01)),
                         passed=bool(t.stride == round(RATE/(32*spread)) and max(correlations) < .03 and interp_error < .003 and abs(combined_db) < .2 and np.any(abs(combined)**2 < .001))))
    return dict(passed=all(r['passed'] for r in rows), simultaneous_confidence=.99,
                multiplicity_bound=MULTIPLICITY, thinning_interval_spread_units=2, rows=rows)



def validate_fading_output():
    """Sound the assembled path; constants below are independent reference tuples.

    Two orthogonal tones recover both time-varying gains from emitted real PCM.
    At flutter's 24-sample excess delay their second-path phases are -1 and +1.
    One-millisecond coherent integration retains its Gaussian Doppler spectrum.
    This bounded wiring check complements the long native-field ensemble check.
    """
    delays = []
    for model, (excess, _) in REFERENCE_PRESETS.items():
        for selected in (0, 1):
            channel = Channel(fixture(model, noise_enabled=False))
            # Replace the gain processes, never the delay/filter/output path.
            channel.taps = [SimpleNamespace(samples=lambda start, n, gain=float(index == selected):
                                           np.full(n, gain, complex)) for index in (0, 1)]
            emitted = channel.process(np.r_[.1, np.zeros(7999)])
            peak = int(np.argmax(abs(emitted)))
            delays.append(dict(model=model, tap=selected, peak_sample=peak,
                               expected_sample=2400+selected*excess,
                               passed=peak == 2400+selected*excess))
    channel = Channel(fixture('watterson-flutter/1', noise_enabled=False))
    recovered = []
    for second in range(121):
        indices = np.arange(second*RATE, (second+1)*RATE)
        oscillators = np.exp(2j*np.pi*np.array([1000, 2000])[:, None]*indices/RATE)
        emitted = channel.process(.03*np.sum(oscillators.real, axis=0))
        # Drop start-up; each tone's amplitude is recovered independently.
        if second:
            gains = (2*np.sqrt(2)/.03*(emitted*oscillators.conj()).reshape(2, -1, 48).mean(axis=2))
            recovered.append(np.array([(gains[0]+gains[1])/2, (gains[1]-gains[0])/2]))
    taps = np.concatenate(recovered, axis=1)
    spectra = []
    for x in taps:
        f, p = signal.welch(x, fs=1000, nperseg=16384, detrend=False, return_onesided=False)
        # Reject remote demodulator images without truncating the Doppler band.
        mask = abs(f) < 100
        f, p = f[mask], p[mask]
        center = float(np.sum(f*p)/sum(p))
        width = float(2*np.sqrt(np.sum((f-center)**2*p)/sum(p)))
        spectra.append(dict(fitted_2sigma_hz=width, centroid_hz=center,
                            passed=abs(width/10-1) < .05 and abs(center) < .3))
    correlation = float(abs(np.corrcoef(taps)[0, 1]))
    return dict(passed=all(r['passed'] for r in delays+spectra) and correlation < .1,
                delays=delays, spectra=spectra, maximum_tap_correlation=correlation,
                sounding_seconds=120, reference_spread_hz=10)


def sound_doppler(model):
    """Both path gains of one preset recovered from emitted PCM, against its reference tuple.

    Four tones on a 750 Hz grid complete one or more whole cycles in each 64-sample frame, so
    each frame's mean demodulated tone is g0 + g1·exp(-2πj·f·τ/Fs). No preset delay is a
    multiple of 64 samples, so least squares over the tones separates the gains. A record
    lasts 1200/spread seconds, the flutter fixture's 120 s at 10 Hz: duration times σ is 600.
    Each path's mean power must be 0.5. A complex Gaussian gain of autocorrelation
    exp(-2π²σ²τ²) averaged over T seconds has Var P̂/P² = 1/(2√π·σT), so the limit is Z of
    those deviations plus the receiver filter's 0.1 dB passband ripple.
    """
    excess, spread = REFERENCE_PRESETS[model]
    seconds = math.ceil(1200/spread)
    frame, tones = 64, 750*np.arange(1, 5)
    amplitude = .12/math.sqrt(2)
    channel = Channel(fixture(model, noise_enabled=False, horizon_samples=(seconds+1)*RATE,
                              realization_group=f'doppler-sounding/1:{model}'))
    steering = np.stack((np.ones(4), np.exp(-2j*np.pi*tones*excess/RATE)), axis=1)
    solve = np.linalg.pinv(steering)
    recovered = []
    for second in range(seconds+1):
        n = np.arange(second*RATE, (second+1)*RATE)
        emitted = channel.process(amplitude*np.cos(2*np.pi*tones[:, None]*n/RATE).sum(axis=0))
        # Drop start-up. The unfaded path peaks 2400 samples late, so tones are referred there.
        if second:
            mixed = emitted*np.exp(-2j*np.pi*tones[:, None]*(n-2400)/RATE)
            recovered.append(solve @ (2/amplitude*mixed.reshape(4, -1, frame).mean(axis=2)))
    taps = np.concatenate(recovered, axis=1)
    rate = RATE/frame
    segment = 1 << math.ceil(math.log2(rate*64/spread))  # Hann leakage adds under 0.1% to σ²
    power_limit_db = float(10*np.log10(1+Z/math.sqrt(2*math.sqrt(math.pi)*spread/2*seconds)))+.1
    spectra = []
    for x in taps:
        f, p = signal.welch(x, fs=rate, nperseg=segment, detrend=False, return_onesided=False)
        # Five spreads is ten σ; beyond lie interpolation images and tone leakage.
        mask = abs(f) < 5*spread
        f, p = f[mask], p[mask]
        center = float(np.sum(f*p)/sum(p))
        width = float(2*np.sqrt(np.sum((f-center)**2*p)/sum(p)))
        power_db = float(10*np.log10(np.mean(abs(x)**2)/.5))
        spectra.append(dict(fitted_2sigma_hz=width, centroid_hz=center, power_error_db=power_db,
                            passed=abs(width/spread-1) <= .05 and abs(center) <= .03*spread and abs(power_db) <= power_limit_db))
    correlation = float(abs(np.corrcoef(taps)[0, 1]))
    return dict(model=model, reference_spread_hz=spread, reference_excess_samples=excess, sounding_seconds=seconds,
                tones_hz=tones.tolist(), frame_samples=frame, spectra=spectra, tap_correlation=correlation,
                power_limit_db=power_limit_db,
                passed=all(r['passed'] for r in spectra) and correlation < .1)


def validate_doppler_sounding():
    rows = [sound_doppler(model) for model in SOUNDED]
    return dict(passed=all(r['passed'] for r in rows), rows=rows,
                limits=dict(spread_2sigma_relative=.05, centroid_spread_fraction=.03, tap_correlation=.1))


def class_a_cdf(x, A, gamma, variance):
    """P(|n| <= x) for one real Class A sample: a Poisson(A) mixture of Gaussians."""
    m = np.arange(int(A+12*math.sqrt(A)+20))
    sd = np.sqrt(variance*(m/A+gamma)/(1+gamma))
    return np.sum(stats.poisson.pmf(m, A)*special.erf(np.asarray(x)[:, None]/(sd*math.sqrt(2))), axis=1)


def validate_impulsive():
    """Emitted Class A noise against its parameters.

    Occupancy samples one emission length apart are independent Poisson(A) draws, so
    their histogram has exact binomial intervals; the arrival count is Poisson.
    Power is checked given the realized occupancy, so emission-count luck cancels. Its
    interval treats the output as Gaussian given occupancy: the variance of a mean of
    squares is 2*sum(c²)*sum(rho²)/sum(c)², with rho the filter's normalized ACF. The
    |n| CDF limit is an engineering tolerance; the reference-band figure is reported only.
    """
    rows = []
    seconds = 40
    count = RATE*seconds
    h = coefficients().real
    acf = np.correlate(h, h, 'full')
    rho2 = float(np.sum((acf/acf.max())**2))
    def interval_db(c):
        return float(10*np.log10(1+Z*math.sqrt(2*rho2*np.sum(c*c))/np.sum(c)))
    for parameters in (dict(A=.1, gamma=.1, emission_ms=2.), dict(A=1., gamma=.01, emission_ms=1.)):
        A, gamma = parameters['A'], parameters['gamma']
        c = Channel(fixture(impulsive=dict(model='middleton-class-a/1', **parameters)))
        noise = c.process(np.zeros(count))
        variance = c.noise_variance*float(np.sum(coefficients().real**2))
        m = c.impulsive.occupancy(0, count)
        duration = c.impulsive.duration
        arrivals = sum(len(c.impulsive.arrivals(k)) for k in range(count//c.impulsive.tile))
        expected_arrivals = A/duration*(count//c.impulsive.tile)*c.impulsive.tile
        arrival_interval = [float(stats.poisson.ppf(ALPHA/(2*MULTIPLICITY), expected_arrivals)),
                            float(stats.poisson.isf(ALPHA/(2*MULTIPLICITY), expected_arrivals))]
        independent = m[::duration]
        occupancy = []
        for k in range(4):
            p = float(stats.poisson.pmf(k, A))
            hits = int(np.sum(independent == k))
            lo = float(stats.binom.ppf(ALPHA/(2*MULTIPLICITY), len(independent), p))
            hi = float(stats.binom.isf(ALPHA/(2*MULTIPLICITY), len(independent), p))
            occupancy.append(dict(m=k, expected=p, measured=hits/len(independent), interval=[lo/len(independent), hi/len(independent)],
                                  passed=lo <= hits <= hi))
        weight = (m/A+gamma)/(1+gamma)
        power_db = float(10*np.log10(np.mean(noise*noise)/(variance*np.mean(weight))))
        power_limit_db = interval_db(weight)
        quiet = m == 0
        quiet_db = float(10*np.log10(np.mean(noise[quiet]**2)/(variance*gamma/(1+gamma))))
        quiet_limit_db = interval_db(np.ones(int(np.sum(quiet))))
        f, psd = signal.periodogram(noise, fs=RATE, detrend=False)
        band = (f >= 250) & (f <= 2750)
        reference = c.receipt()['reference_noise_power_after_gain']
        x = np.sort(abs(noise))
        probes = x[::max(1, len(x)//4000)]
        empirical = np.searchsorted(x, probes, side='right')/len(x)
        apd_error = float(np.max(abs(empirical-class_a_cdf(probes, A, gamma, variance))))
        levels_db = [0, 6, 12, 18]
        exceedance = [dict(level_db=db, measured=float(np.mean(abs(noise) > math.sqrt(variance)*10**(db/20))),
                           expected=float(1-class_a_cdf([math.sqrt(variance)*10**(db/20)], A, gamma, variance)[0]))
                      for db in levels_db]
        rows.append(dict(parameters=parameters, seconds=seconds, emission_samples=duration,
                         arrivals=arrivals, expected_arrivals=expected_arrivals, arrival_interval=arrival_interval,
                         occupancy=occupancy, conditional_power_error_db=power_db, conditional_power_limit_db=power_limit_db,
                         gaussian_power_error_db=quiet_db, gaussian_power_limit_db=quiet_limit_db, mean_power_vs_awgn_db=float(10*np.log10(np.mean(noise*noise)/variance)),
                         reference_band_power_vs_snr_db=float(10*np.log10(np.trapezoid(psd[band], f[band])/reference)),
                         apd_cdf_max_error=apd_error, exceedance=exceedance,
                         passed=bool(arrival_interval[0] <= arrivals <= arrival_interval[1] and all(o['passed'] for o in occupancy)
                                     and abs(power_db) <= power_limit_db and abs(quiet_db) <= quiet_limit_db and apd_error <= .01)))
    return dict(passed=all(r['passed'] for r in rows), law='middleton-class-a/1', rows=rows,
                filter_acf_squared_sum=rho2, apd_cdf_tolerance='engineering, 0.01',
                apd_variable='|n| of real output samples; variance is the AWGN variance at snr_db')


def validate_interferers():
    """Interferer power, frequency and keying measured from emitted PCM, noise off."""
    seconds = 8
    count = RATE*seconds
    center = 1500
    interior = slice(RATE, count-RATE)
    rows = []

    def emitted(interferer, sources=(), **kw):
        c = Channel(fixture(noise_enabled=False, headroom_profile='float-calibration/1',
                            interferers=(interferer,), **kw), sources)
        return c.process(np.zeros(count)), .12**2*10**(-interferer['sir_db']/10)

    for interferer in (dict(kind='cw/1', sir_db=10., offset_hz=-700.), dict(kind='cw/1', sir_db=-6., offset_hz=1250.)):
        y, power = emitted(interferer)
        angle = np.unwrap(np.angle(signal.hilbert(y)))[interior]
        frequency = float(np.polyfit(np.arange(len(angle))/RATE, angle, 1)[0]/(2*np.pi))
        power_db = float(10*np.log10(np.mean(y[interior]**2)/power))
        frequency_error = frequency-center-interferer['offset_hz']
        rows.append(dict(interferer, power_error_db=power_db, frequency_error_hz=frequency_error,
                         passed=abs(power_db) <= .1 and abs(frequency_error) <= .01))

    interferer = dict(kind='sweep/1', sir_db=0., offset_hz=-600., span_hz=1200., period_s=2.)
    y, power = emitted(interferer)
    n = np.arange(count)
    u = n % (2*RATE)/(2*RATE)
    law = center-600+1200*np.where(u < .5, 2*u, 2-2*u)
    # Instantaneous frequency from the phase slope over 10 ms, centred on each sample.
    angle = np.unwrap(np.angle(signal.hilbert(y)))
    w = 480
    instant = (angle[2*w:]-angle[:-2*w])/(2*w)*RATE/(2*np.pi)
    error = (instant-law[w:-w])[RATE:-RATE]
    turn = np.min(abs((n[w:-w][RATE:-RATE] % RATE)-np.array([[0], [RATE]])), axis=0) > w
    sweep_error = float(np.max(abs(error[turn])))
    power_db = float(10*np.log10(np.mean(y[interior]**2)/power))
    rows.append(dict(interferer, power_error_db=power_db, frequency_max_error_hz=sweep_error,
                     excluded='10 ms around each turning point',
                     passed=abs(power_db) <= .1 and sweep_error <= .5))

    t = np.arange(RATE*3)/RATE
    source = np.cos(2*np.pi*1000*t)+.5*np.cos(2*np.pi*1170*t+1)
    interferer = dict(kind='keyed-audio/1', sir_db=6., offset_hz=230., period_s=1., duty=.4,
                      source_sha256=source_sha256(source))
    y, power = emitted(interferer, [source])
    phase = n % RATE
    margin = RATE//20  # receiver filter half-length plus settling
    on = (phase >= margin) & (phase < .4*RATE-margin)
    off = (phase >= .4*RATE+margin) & (phase < RATE-margin)
    on_db = float(10*np.log10(np.mean(y[on]**2)/power))
    off_db = float(10*np.log10(np.mean(y[off]**2)/power))
    frames = (y[:count//480*480]**2).reshape(-1, 480).mean(axis=1)
    duty = float(np.mean(frames > power/2))
    segment = y[RATE+margin:RATE+margin+RATE//4]
    spectrum = abs(np.fft.rfft(segment*np.hanning(len(segment))))
    f = np.fft.rfftfreq(len(segment), 1/RATE)
    peaks = sorted(float(f[i]) for i in np.argsort(spectrum)[-1:-40:-1] if spectrum[i] > spectrum.max()/4)
    expected_peaks = [1000+230, 1170+230]
    peak_error = max(min(abs(p-e) for p in peaks) for e in expected_peaks)
    rows.append(dict({k: v for k, v in interferer.items()}, on_power_error_db=on_db, off_power_db=off_db,
                     measured_duty=duty, tone_peak_error_hz=peak_error,
                     passed=abs(on_db) <= .1 and off_db <= -60 and abs(duty-.4) <= .01 and peak_error <= 4))
    return dict(passed=all(r['passed'] for r in rows), rows=rows,
                level_policy='power before receive gain is reference signal power less sir_db, while keyed')


def streamed(process, x):
    """Uneven call sizes, so a check also covers block-size independence."""
    out, at, sizes = [], 0, itertools.cycle((480, 37, 1001, 1))
    while at < len(x):
        n = next(sizes)
        out.append(process(x[at:at+n]))
        at += n
    return np.concatenate(out)


def stepped_tone(levels_dbfs, seconds):
    """1 kHz tone with level steps. A rise lands on a positive peak, so the new level is
    seen at once; a fall lands one sample after a peak, so the old level's last sample
    is a peak. Returns the tone, its amplitude and the step edges."""
    edges, at = [0], 0.
    for before, after, length in zip(levels_dbfs, levels_dbfs[1:], seconds):
        at += length*RATE
        edges.append(round(at/48)*48+(after < before))
    edges.append(round((at+seconds[-1]*RATE)/48)*48)
    amplitude = np.repeat(10**(np.asarray(levels_dbfs)/20), np.diff(edges))
    return amplitude*np.cos(2*np.pi*np.arange(len(amplitude))/48), amplitude, edges


def gain_db(x, amplitude, y):
    """Applied gain from output over input, interpolated across samples near zero crossings."""
    n = np.flatnonzero(abs(x) > .05*amplitude)
    return np.interp(np.arange(len(x)), n, 20*np.log10(abs(y[n]/x[n])))


def attack_seconds(reduction, start, high):
    """Time from a step until the reduction reaches 1-1/e of its settled `high`, interpolated."""
    level = high*(1-math.exp(-1))
    k = int(np.argmax(reduction[start:] >= level))
    r = reduction[start+k-1:start+k+1]
    return (k+(level-r[1])/(r[1]-r[0]))/RATE+1/RATE


def decay(reduction, start, high):
    """Rate (dB/s) of a straight-line fall from `high`, and in samples after the old level's
    last sample (start-1) when that line leaves `high`."""
    fall = reduction[start:]
    middle = np.flatnonzero((fall <= .75*high) & (fall >= .25*high))
    slope, intercept = np.polyfit(middle, fall[middle], 1)
    return -slope*RATE, (high-intercept)/slope+1


def onset_samples(window, hang, attack_ms):
    """When a fall's straight line leaves its old value, after the old level's last sample.

    That sample leaves the peak window and hang after window+hang-1 more samples; a
    one-pole smoother with coefficient a trails a ramp by (1-a)/a samples."""
    a = -math.expm1(-1000/(attack_ms*RATE))
    return window+hang-1+(1-a)/a


def settled_peak_db(y, edges):
    """Output peak level over the last 10 ms of each segment."""
    return [float(20*np.log10(abs(y[e-480:e]).max())) for e in edges[1:]]


def by_definition(mask, span):
    """True where `mask` holds anywhere in the last `span`+1 samples, by running counts."""
    total = np.r_[0, np.cumsum(mask)]
    i = np.arange(len(mask))
    return total[i+1]-total[np.maximum(i-span, 0)] > 0


def runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False].astype(int)))
    return edges.reshape(-1, 2).tolist()


def validate_front_end():
    """Realised front-end responses against each named profile's declared parameters.

    The peak detector window (5 ms) and PTT hang (10 ms) are the documented values,
    restated here rather than read from the implementation.
    """
    window, ptt_hang = 240, 480
    if __package__:
        from .station_clock import ClockSpec
        from .front_end import ALC, AGC, PROFILES, Filter, Station, declare, resolve
        from .propagation_validation import fixture as fixture2, reference_count
    else:
        from station_clock import ClockSpec
        from front_end import ALC, AGC, PROFILES, Filter, Station, declare, resolve
        from propagation_validation import fixture as fixture2, reference_count
    rows = [dict(check='ideal', profile='ideal/1', declared_front_end=declare(dict(A='ideal/1', B='ideal/1')),
                 passed=declare(dict(A='ideal/1', B='ideal/1')) is None)]
    tolerance = dict(ripple_db=.02, peak_gain_db=.02, edge_hz=1., group_delay_spread=.02, ratio=.01, level_db=.05,
                     attack=.01, rate=.01, onset_samples=2, clock_ppm=.01)
    for name, profile in PROFILES.items():
        if not profile:
            continue
        p = profile['filter']
        impulse = np.r_[1., np.zeros((1 << 18)-1)]
        h = streamed(Filter(p).process, impulse)
        whole = Filter(p).process(impulse)
        response = np.fft.rfft(h)
        f = np.fft.rfftfreq(len(h), 1/RATE)
        with np.errstate(divide='ignore', invalid='ignore'):  # the bandpass zeros at DC and Nyquist
            db = 20*np.log10(abs(response))
            delay = np.real(np.fft.rfft(np.arange(len(h))*h)/response)/RATE*1000
        lo, hi = p['edges_hz']
        band = (f >= lo) & (f <= hi)
        level = -p['ripple_db']
        inside = np.flatnonzero(db >= level)
        i, j = inside[0], inside[-1]
        edges = [float(f[i-1]+(level-db[i-1])/(db[i]-db[i-1])*(f[i]-f[i-1])),
                 float(f[j]+(level-db[j])/(db[j+1]-db[j])*(f[j+1]-f[j]))]
        ripple, peak = float(np.ptp(db[band])), float(db[band].max())
        spread = float(np.ptp(delay[band]))
        at_1k = float(np.interp(1000, f, db))
        rows.append(dict(check='filter', profile=name, declared=p, measured_ripple_db=ripple, measured_peak_gain_db=peak,
                         measured_edges_hz=edges, measured_group_delay_ms=dict(low=float(delay[band].min()), high=float(delay[band].max())),
                         measured_group_delay_spread_ms=spread, block_size_independent=bool(np.array_equal(h, whole)),
                         passed=bool(abs(ripple-p['ripple_db']) <= tolerance['ripple_db'] and abs(peak) <= tolerance['peak_gain_db'] and
                                     max(abs(e-d) for e, d in zip(edges, p['edges_hz'])) <= tolerance['edge_hz'] and
                                     abs(spread/p['group_delay_spread_ms']-1) <= tolerance['group_delay_spread'] and
                                     np.array_equal(h, whole))))

        p = profile['alc']
        t = p['threshold_dbfs']
        x, amplitude, edges = stepped_tone([t-10, t+6, t+12, t-10], [.3, .3, .3, 1.5])
        r = -gain_db(x, amplitude, streamed(ALC(p).process, x))
        settled = [float(np.mean(r[e-480:e])) for e in edges[1:4]]
        ratio = 1/(1-(settled[2]-settled[1])/6)
        threshold = t+6-settled[1]/(1-1/ratio)
        attack = attack_seconds(r, edges[1], settled[1])
        release, onset = decay(r, edges[3], settled[2])
        expected_onset = onset_samples(window, 0, p['attack_ms'])
        rows.append(dict(check='alc', profile=name, declared=p, measured_ratio=ratio, measured_threshold_dbfs=threshold,
                         measured_below_threshold_reduction_db=settled[0], measured_attack_ms=attack*1000,
                         measured_release_db_per_s=release, measured_release_onset_samples=onset,
                         expected_release_onset_samples=expected_onset,
                         passed=bool(abs(ratio/p['ratio']-1) <= tolerance['ratio'] and abs(threshold-t) <= tolerance['level_db'] and
                                     abs(settled[0]) <= tolerance['level_db'] and
                                     abs(attack*1000/p['attack_ms']-1) <= tolerance['attack'] and
                                     abs(release/p['release_db_per_s']-1) <= tolerance['rate'] and
                                     abs(onset-expected_onset) <= tolerance['onset_samples'])))
        levels = [t-10, t+6, t+12]
        x, _, edges = stepped_tone(levels, [.3, .3, .3])
        measured = settled_peak_db(streamed(ALC(p).process, streamed(Filter(profile['filter']).process, x)), edges)
        expected = [level+at_1k-max(level+at_1k-t, 0)*(1-1/p['ratio']) for level in levels]
        rows.append(dict(check='filter then alc', profile=name, filter_gain_1khz_db=at_1k, input_dbfs=levels,
                         measured_output_dbfs=measured, expected_output_dbfs=expected,
                         passed=max(abs(m-e) for m, e in zip(measured, expected)) <= tolerance['level_db']))

        p = profile['agc']
        weak, middle = p['target_dbfs']-p['max_gain_db']-10, p['target_dbfs']+6
        strong = p['target_dbfs']-(p['max_gain_db']-p['range_db'])+10
        seconds = p['hang_ms']/1000+p['range_db']/p['decay_db_per_s']+.5
        x, amplitude, edges = stepped_tone([weak, middle, strong, weak], [.5, .5, .5, seconds])
        g = gain_db(x, amplitude, streamed(AGC(p).process, x))
        settled = [float(np.mean(g[e-480:e])) for e in edges[1:4]]
        target = middle+settled[1]
        attack = attack_seconds(settled[0]-g, edges[1], settled[0]-settled[1])
        rate, onset = decay(settled[0]-g, edges[3], settled[0]-settled[2])
        expected_onset = onset_samples(window, round(p['hang_ms']*RATE/1000), p['attack_ms'])
        rows.append(dict(check='agc', profile=name, declared=p, measured_max_gain_db=settled[0], measured_target_dbfs=target,
                         measured_range_db=settled[0]-settled[2], measured_attack_ms=attack*1000,
                         measured_decay_db_per_s=rate, measured_decay_onset_samples=onset, expected_decay_onset_samples=expected_onset,
                         passed=bool(abs(settled[0]-p['max_gain_db']) <= tolerance['level_db'] and
                                     abs(target-p['target_dbfs']) <= tolerance['level_db'] and
                                     abs(settled[0]-settled[2]-p['range_db']) <= tolerance['level_db'] and
                                     abs(attack*1000/p['attack_ms']-1) <= tolerance['attack'] and
                                     abs(rate/p['decay_db_per_s']-1) <= tolerance['rate'] and
                                     abs(onset-expected_onset) <= tolerance['onset_samples'])))
        levels = [weak, middle, strong]
        x, _, edges = stepped_tone(levels, [.5, .5, .5])
        measured = settled_peak_db(streamed(AGC(p).process, streamed(Filter(profile['filter']).process, x)), edges)
        expected = [level+at_1k+min(max(p['target_dbfs']-level-at_1k, p['max_gain_db']-p['range_db']), p['max_gain_db'])
                    for level in levels]
        rows.append(dict(check='filter then agc', profile=name, filter_gain_1khz_db=at_1k, input_dbfs=levels,
                         measured_output_dbfs=measured, expected_output_dbfs=expected,
                         passed=max(abs(m-e) for m, e in zip(measured, expected)) <= tolerance['level_db']))

        # The documented rules, evaluated directly: keyed while a nonzero TX sample lies in
        # the last 10 ms; the first key_up_ms of each keyed run silenced; nothing outside
        # keyed runs; RX silent while keyed within the last turnaround_ms.
        leads = dict(key_up_ms=30., turnaround_ms=20.)
        lead, turnaround = (round(leads[k]*RATE/1000) for k in ('key_up_ms', 'turnaround_ms'))
        station = Station(resolve(dict(profile=name, **leads)))
        tone = .1*np.cos(2*np.pi*1000*np.arange(RATE)/RATE+.3)
        tx = np.r_[np.zeros(4800), tone[:14400], np.zeros(2400), tone[:9600], np.zeros(9600)]
        rx_in = np.resize(tone, len(tx))
        y = np.concatenate([station.tx(tx[a:a+480]) for a in range(0, len(tx), 480)])
        heard = np.concatenate([station.rx(rx_in[a:a+480]) for a in range(0, len(tx), 480)])
        keyed = by_definition(tx != 0, ptt_hang)
        radiating = keyed.copy()
        for start, _ in runs(keyed):
            radiating[start:start+lead] = False
        rows.append(dict(check='key-up and turnaround', profile=name, declared=leads,
                         measured_radiating=runs(y != 0), expected_radiating=runs(radiating),
                         measured_rx_muted=runs(heard == 0), expected_rx_muted=runs(by_definition(keyed, turnaround)),
                         passed=runs(y != 0) == runs(radiating) and runs(heard == 0) == runs(by_definition(keyed, turnaround))))

    for a, b in ((50., 0.), (-30., 20.)):
        clock = ClockSpec(mean_ppm=a)
        s = fixture2(path_profile='short-path/1', delay_seconds=.01, clock_a=asdict(clock), clock_b=asdict(ClockSpec(mean_ppm=b)))
        c = Channel(s)
        parts, seconds = [], 10
        for begin in range(0, seconds*RATE, 480):
            first, last = (math.floor(reference_count(clock, 'A', n/RATE)) for n in (begin, begin+480))
            parts.append(c.process(.03*np.cos(2*np.pi*1300*np.arange(first, last)/RATE), bus_count=480))
        analytic = signal.hilbert(np.concatenate(parts))[RATE:-RATE]
        fit = np.polyfit(np.arange(len(analytic)), np.unwrap(np.angle(analytic)), 1)[0]*RATE/(2*np.pi)
        error = (fit/(1300*(1+a*1e-6)/(1+b*1e-6))-1)*1e6
        rows.append(dict(check='sound-card clock', clock_a_ppm=a, clock_b_ppm=b, measured_hz=float(fit),
                         realised_ratio_error_ppm=float(error), passed=bool(abs(error) <= tolerance['clock_ppm'])))
    return dict(passed=all(r['passed'] for r in rows), rows=rows, tolerances=tolerance,
                method='streamed impulse response FFT; 1 kHz tone level steps; keyed tone bursts; channel/2 station clocks')


def implementation_identity():
    names = ('channel_rng.py', 'channel_filters.py', 'interop_channel.py', 'channel_validation.py',
             'propagation.py', 'propagation_channel.py', 'station_clock.py', 'propagation_validation.py', 'front_end.py')
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() for name in names}


def validate(extended=False):
    checks = {name: fn() for name, fn in (('filters', validate_filters), ('awgn', validate_awgn),
                                        ('offset_drift', validate_translation), ('bpsk', validate_bpsk),
                                        ('fading_output', validate_fading_output), ('impulsive', validate_impulsive),
                                        ('interferers', validate_interferers), ('front_end', validate_front_end))}
    if extended:
        checks['fading'] = validate_fading()
        checks['doppler_sounding'] = validate_doppler_sounding()
        if __package__:
            from .propagation_validation import validate as validate_propagation
        else:
            from propagation_validation import validate as validate_propagation
        checks['propagation'] = validate_propagation()
    return dict(schema='hfinterop.channel-validation/2' if extended else 'hfinterop.channel-validation/1', passed=all(r['passed'] for r in checks.values()),
                references=REFERENCES, implementation=implementation_identity(), extended=extended,
                root_seed_hex=ROOT, realization_group='reference-statistics/1', checks=checks,
                environment=Channel(fixture()).receipt()['environment'])


def require_validation(path, fading=False, propagation=False):
    value = json.loads(Path(path).read_text())
    if (value.get('schema') not in ('hfinterop.channel-validation/1','hfinterop.channel-validation/2') or not value.get('passed') or
        value.get('implementation') != implementation_identity() or (fading and not value.get('extended'))):
        raise ValueError('matching successful simulator validation is required before a sweep')
    if propagation and (value.get('schema')!='hfinterop.channel-validation/2' or not value.get('extended') or not value.get('checks',{}).get('propagation',{}).get('passed')):
        raise ValueError('channel/2 requires successful extended propagation validation')
    if value.get('environment') != Channel(fixture()).receipt()['environment']:
        raise ValueError('simulator validation environment differs')
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--extended', action='store_true')
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args(sys.argv[2:] if argv is None else argv)
    if args.out.exists():
        p.error('validation output must be fresh')
    result = validate(args.extended)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x') as stream:
        stream.write(canonical(result).decode()+'\n')
    print(json.dumps(dict(passed=result['passed'], extended=args.extended, out=str(args.out))))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    if __package__:
        from .interop_kit import CAPS, lower_priority
    else:
        from interop_kit import CAPS, lower_priority
    import os
    for key in CAPS:
        os.environ[key] = '1'
    lower_priority()
    raise SystemExit(main(sys.argv[1:]))
