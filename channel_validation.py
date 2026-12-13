# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Independent statistical analysis of generated fixtures, never modem results.

References specify equations/settings; tolerances are bench engineering limits.
All seeds, durations, estimators and confidence multiplicity are fixed here.
No automatic seed replacement or reference regeneration after a failure.
"""
import argparse
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace
import sys

import numpy as np
from scipy import signal, stats
from scipy.special import ndtr

if __package__:
    from .channel_filters import RATE, coefficients, filter_receipt
    from .channel_rng import canonical, normal
    from .interop_channel import Channel, ChannelSpec, PRESETS, Tap
else:
    from channel_filters import RATE, coefficients, filter_receipt
    from channel_rng import canonical, normal
    from interop_channel import Channel, ChannelSpec, PRESETS, Tap

REFERENCES = {
    'gaussian_scatter': 'https://www.itu.int/dms_pubrec/itu-r/rec/f/R-REC-F.1487-0-200005-I!!PDF-E.pdf',
    'model_paper': 'https://doi.org/10.1109/TCOM.1970.1090438',
    'independent_description': 'https://www.w7ay.net/site/Applications/cocoaPath/Contents/technical.html',
    'flutter_and_verification': 'https://www.moetronix.com/ae4jy/files/pathsimtech100.pdf',
    'integer_known_answers': 'https://github.com/DEShawResearch/random123/blob/main/tests/kat_vectors',
}
# Fixed reference tuples, deliberately independent of simulator PRESETS.
REFERENCE_PRESETS = {
    'watterson-good/1': (24, .1), 'watterson-moderate/1': (48, .5),
    'watterson-poor-midlat/1': (96, 1.), 'watterson-poor-f520/1': (96, 1.5),
    'watterson-flutter/1': (24, 10.),
}
ROOT = '00000000000000000000000020261203'
# Familywise alpha=.01; union bound over at most 1000 scalar checks.
ALPHA, MULTIPLICITY = .01, 1000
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

def implementation_identity():
    names = ('channel_rng.py', 'channel_filters.py', 'interop_channel.py', 'channel_validation.py',
             'propagation.py', 'propagation_channel.py', 'station_clock.py', 'propagation_validation.py')
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() for name in names}


def validate(extended=False):
    checks = {name: fn() for name, fn in (('filters', validate_filters), ('awgn', validate_awgn),
                                        ('offset_drift', validate_translation), ('bpsk', validate_bpsk),
                                        ('fading_output', validate_fading_output))}
    if extended:
        checks['fading'] = validate_fading()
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
        from .interop_kit import CAPS
    else:
        from interop_kit import CAPS
    import os
    for key in CAPS:
        os.environ[key] = '1'
    # Never ask to raise priority: an unprivileged process already at 20 may not return to 19.
    os.setpriority(os.PRIO_PROCESS, 0, max(19, os.getpriority(os.PRIO_PROCESS, 0)))
    raise SystemExit(main(sys.argv[1:]))
