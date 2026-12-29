# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Measure the emissions of recorded transmit audio, one keyed burst at a time.

The audio is read as the upper sideband of an ideal linear SSB transmitter: 0 Hz
sits on the suppressed carrier, nothing is emitted below it, and the RF envelope
is the magnitude of the audio's analytic signal.
"""
import argparse
import json
import math
from pathlib import Path
import sys

import numpy as np

from winlink.spectrum import RATE, SILENCE, STEADY, Bursts, half_percent
from winlink.standard import OCCUPIED_CEILING_HZ

SCHEMA = 'hfinterop.emissions/1'
SM1541 = 'Recommendation ITU-R SM.1541-7, Unwanted emissions in the out-of-band domain'
SM1539 = 'Recommendation ITU-R SM.1539-2, Variation of the boundary between the out-of-band and spurious domains'
FIXED_HF = ((0, 0.), (55, 0.), (120, 25.), (180, 40.), (250, 48.))
UNTESTABLE = 'not testable within the audio bandwidth'
LIMITS = {
    'sm1541-fixed-hf-up-to-50w': dict(
        points=FIXED_HF, lower_threshold_hz=30000,
        citation=f'{SM1541}, Annex 12 Table 38 (digital fixed service below 30 MHz); '
                 f'{SM1539}, Table 3 (fixed service 1.5-30 MHz, PT <= 50 W, BL 30 kHz)'),
    'sm1541-fixed-hf-over-50w': dict(
        points=FIXED_HF, lower_threshold_hz=80000,
        citation=f'{SM1541}, Annex 12 Table 38 (digital fixed service below 30 MHz); '
                 f'{SM1539}, Table 3 (fixed service 1.5-30 MHz, PT > 50 W, BL 80 kHz)'),
    # Figure 41 prints every level and the 120% and 225% offsets; the 50% and 250% steps lie on its labelled
    # grid lines. Its drawn 120% step sits near 112% on the axis; the printed 120% is used.
    'sm1541-amateur-hf': dict(
        steps=((50, 120, 10., 100.), (120, 225, 31., 100.), (225, 250, 38., 1000.)), lower_threshold_hz=4000,
        citation=f'{SM1541}, Annex 9 Figure 41 (amateur stations below 30 MHz, normal or narrow-band case), '
                 f'attenuation relative to PEP, breakpoints as printed on the figure; '
                 f'{SM1539}, Table 2 (150 kHz-30 MHz, BL 4 kHz)'),
    'winlink-acceptance': dict(
        occupied_ceiling_hz=OCCUPIED_CEILING_HZ,
        citation='Winlink HF Modem Acceptance Standard (3 December 2026), 99% occupied bandwidth'),
}
PROBABILITIES = (1e-2, 1e-3, 1e-4)
STEP_DB = .01
FLOOR_DB = -330.
GRID = np.arange(FLOOR_DB, 130., STEP_DB)
RELATIVE = np.arange(-200., 30., STEP_DB)
PIECE = 2**22


def read_audio(path, rate):
    path = Path(path)
    if path.suffix.lower() == '.wav':
        from scipy.io import wavfile
        rate, x = wavfile.read(path, mmap=True)
        if x.ndim != 1:
            raise ValueError(f'{path}: expected one channel')
        if x.dtype.kind in 'iu':
            info = np.iinfo(x.dtype)
            x = (np.asarray(x, dtype=float)-(info.max+info.min+1)/2)/(info.max-info.min+1)*2
        return np.asarray(x, dtype=float), rate
    if path.stat().st_size % 8:
        raise ValueError(f'{path}: not little-endian float64 samples')
    x = np.memmap(path, dtype='<f8', mode='r') if path.stat().st_size else np.empty(0)
    return x, rate


def segments(x, rate, *, gate=None, occupied=False):
    """Keyed bursts cut where the bench cuts them: at 20 ms of samples that are exactly zero, or below `gate`.

    At 48 kHz the blocks are the session's 480-sample bus blocks, so `occupied` gives
    the widths the Winlink screen records.
    """
    silence = round(SILENCE*rate/RATE)
    bursts = Bursts(measure=occupied, silence=silence)
    block = max(1, silence//2)
    for i in range(0, len(x), block):
        chunk = np.array(x[i:i+block], dtype=float)
        if not np.isfinite(chunk).all():
            raise ValueError('nonfinite audio')
        if gate is not None:
            chunk[np.abs(chunk) < gate] = 0.
        bursts.add(chunk)
    bursts.flush()
    return bursts.rows


def energy_spectrum(x, rate):
    """One-sided power per bin, summing to the burst's mean power; long bursts are summed in pieces."""
    n = 1 << (max(65536, min(len(x), PIECE))-1).bit_length()
    power = np.zeros(n//2+1)
    for i in range(0, len(x), PIECE):
        power += np.abs(np.fft.rfft(np.asarray(x[i:i+PIECE]), n))**2
    power[1:-1 if n % 2 == 0 else None] *= 2
    return power/(n*len(x)), rate/n


def sliding(power, bins):
    return np.convolve(power, np.ones(bins), 'same')


def x_db(banded, spacing, db):
    """x-dB bandwidth: outermost frequencies within `db` of the strongest reference-bandwidth power."""
    above = np.flatnonzero(banded >= banded.max()*10**(-db/10))
    return dict(lower_hz=float(above[0]*spacing), upper_hz=float(above[-1]*spacing), width_hz=float((above[-1]-above[0])*spacing))


def envelope(x, block=2**18, edge=4096):
    """RF envelope power of the ideal SSB emission, in blocks."""
    from scipy.signal import hilbert
    for s in range(0, len(x), block):
        a, b = max(0, s-edge), min(len(x), s+block+edge)
        e = np.abs(hilbert(np.asarray(x[a:b], dtype=float)))**2
        yield e[s-a:s-a+min(block, len(x)-s)]


def ccdf(histogram, count):
    """Level above the mean exceeded by each probability, from a relative-level histogram."""
    tail = np.cumsum(histogram[::-1])[::-1]
    points = []
    for p in PROBABILITIES:
        if count*p < 10:
            points.append(dict(probability=p, papr_db=None))
            continue
        i = int(np.flatnonzero(tail >= p*count)[-1])
        points.append(dict(probability=p, papr_db=round(float(RELATIVE[i]), 2)))
    return points


def papr(x):
    histogram, total, peak = np.zeros(len(GRID), dtype=np.int64), 0., 0.
    for e in envelope(x):
        total += float(e.sum())
        peak = max(peak, float(e.max()))
        histogram += np.bincount(np.clip(((10*np.log10(np.maximum(e, 1e-300))-FLOOR_DB)/STEP_DB).astype(np.int64), 0, len(GRID)-1),
                                 minlength=len(GRID))
    mean = total/len(x)
    shift = int(round((10*math.log10(mean)-FLOOR_DB)/STEP_DB))
    relative = np.zeros(len(RELATIVE), dtype=np.int64)
    origin = int(round(-RELATIVE[0]/STEP_DB))
    for i in np.flatnonzero(histogram):
        j = min(max(i-shift+origin, 0), len(RELATIVE)-1)
        relative[j] += histogram[i]
    return dict(peak_db=round(10*math.log10(peak/mean), 2), ccdf=ccdf(relative, len(x))), relative


def smoothed_amplitude(x, width):
    e = np.concatenate(list(envelope(x)))
    return np.sqrt(np.maximum(np.convolve(e, np.ones(width)/width, 'same'), 0))


def edge_times(x, rate, reference, window):
    """10-90% rise and 90-10% fall of the smoothed envelope amplitude, relative to the burst's RMS envelope."""
    span = min(len(x), int(.2*rate))
    pad = np.zeros(4*window)
    head = smoothed_amplitude(np.concatenate((pad, x[:span])), window)[len(pad):]
    tail = smoothed_amplitude(np.concatenate((x[len(x)-span:], pad)), window)[:span][::-1]

    def through(a):
        low = np.flatnonzero(a >= .1*reference)
        if not len(low):
            return None
        high = np.flatnonzero(a[low[0]:] >= .9*reference)
        return None if not len(high) else 1e3*high[0]/rate
    return through(head), through(tail)


def windowed_power(x, n):
    w = np.hanning(len(x))
    p = np.abs(np.fft.rfft(x*w, n))**2
    return p/p.sum() if p.sum() > 0 else p


def splatter(x, rate, window):
    """Energy share of edge-centred windows beyond the steady-state 99% band, widened by a guard of 4/window each side."""
    if len(x) < 3*window:
        return None
    n = 1 << (4*window-1).bit_length()
    starts = range(window, len(x)-2*window+1, window//2)
    starts = starts[::max(1, len(starts)//512)]
    steady = sum(windowed_power(np.asarray(x[s:s+window]), n) for s in starts)/len(starts)
    spacing = rate/n
    lo, hi, width = half_percent(steady, spacing)
    guard = 4*rate/window
    keep = np.abs(np.arange(len(steady))*spacing-(lo+hi)/2) <= (hi-lo)/2+guard

    def outside(p):
        return round(10*math.log10(max(float(p[~keep].sum()), 1e-30)), 2)
    half = np.zeros(window//2)
    onset = windowed_power(np.concatenate((half, x[:window-len(half)])), n)
    release = windowed_power(np.concatenate((x[len(x)-(window-len(half)):], half)), n)
    return dict(window_ms=1e3*window/rate, guard_hz=guard, steady_occupied_hz=width,
                onset_occupied_hz=half_percent(onset, spacing)[2], release_occupied_hz=half_percent(release, spacing)[2],
                steady_outside_dbc=outside(steady), onset_outside_dbc=outside(onset), release_outside_dbc=outside(release))


def lines(power, banded, spacing, bins, threshold_db, centre, necessary, limit=64):
    """Discrete lines standing `threshold_db` above the local spectrum, in reference-bandwidth power."""
    from scipy.ndimage import maximum_filter, median_filter
    step = max(1, bins//2)
    coarse = banded[::step]
    floor = np.interp(np.arange(len(banded)), np.arange(len(coarse))*step, median_filter(coarse, size=41, mode='nearest'))
    peaks = np.flatnonzero((maximum_filter(banded, size=2*bins+1, mode='nearest') == banded) &
                           (banded >= floor*10**(threshold_db/10)) & (banded > 1e-12*power.sum()))
    total, found, taken = power.sum(), [], []
    for k in peaks[np.argsort(banded[peaks])[::-1]]:
        if any(abs(k-t) <= bins for t in taken):
            continue
        taken.append(k)
        lo = max(0, k-bins//2)
        f = (lo+int(np.argmax(power[lo:k+bins//2+1])))*spacing
        found.append(dict(frequency_hz=round(f, 2), level_dbc=round(10*math.log10((banded[k]-floor[k])/total), 2),
                          above_local_db=round(10*math.log10(banded[k]/floor[k]), 2) if floor[k] > 0 else None,
                          within_necessary=None if necessary is None else bool(abs(f-centre) <= necessary/2)))
    return dict(threshold_db=threshold_db, count=len(found), strongest=found[:limit])


def adjacent(power, spacing, channel, width, centre, nyquist):
    """Adjacent band power ratios (P over the band's power), N = 1 and 2 each side."""
    total, rows = power.sum(), []
    for side in (-1, 1):
        for order in (1, 2):
            mid = centre+side*order*channel
            lo, hi = mid-width/2, mid+width/2
            row = dict(side='upper' if side > 0 else 'lower', order=order, lower_hz=lo, upper_hz=hi, ratio_db=None)
            if lo >= 0 and hi <= nyquist:
                band = power[int(math.ceil(lo/spacing)):int(hi/spacing)+1].sum()
                row['ratio_db'] = round(10*math.log10(total/band), 2) if band > 0 else None
                row['band_empty'] = not band > 0
            rows.append(row)
    return dict(channel_hz=channel, band_hz=width, rows=rows)


def asked(spec, pct):
    """Attenuation a mask asks for at offsets in percent of its base bandwidth, and its reference bandwidth there."""
    if 'steps' in spec:
        attenuation, rbw = np.zeros(len(pct)), np.zeros(len(pct))
        for lo, hi, db, width in spec['steps']:
            on = (pct > lo) & (pct <= hi)
            attenuation[on], rbw[on] = db, width
        return attenuation, rbw
    points, db = map(np.array, zip(*spec['points']))
    return np.interp(pct, points, db), None


def mask(spec, power, banded, spacing, centre, necessary, pep):
    """Margin under an attenuation mask over the out-of-band domain this audio reaches.

    Point masks are in dBsd on the burst's reference bandwidth; step masks are relative
    to PEP in each step's own reference bandwidth.
    """
    freq = np.arange(len(power))*spacing
    offset = np.abs(freq-centre)
    base = max(necessary, spec.get('lower_threshold_hz', 0))
    edge = spec['steps'][-1][1] if 'steps' in spec else spec['points'][-1][0]
    strictest = max(s[2] for s in spec['steps']) if 'steps' in spec else max(d for _, d in spec['points'])
    boundary = edge/100*base
    domain = (offset > necessary/2) & (offset <= boundary)
    psd = 10*np.log10(np.maximum(banded, 1e-300)/banded[offset <= necessary/2].max())
    need, rbw = asked(spec, offset/base*100)
    if rbw is None:
        level = psd
    else:
        level = np.full(len(power), -np.inf)
        for width in np.unique(rbw[domain]):
            on = domain & (rbw == width)
            bins = min(len(power), max(1, round(width/spacing)))
            level[on] = 10*np.log10(np.maximum(sliding(power, bins)[on], 1e-300)/pep)
    nyquist = freq[-1]
    covered = {side: [max(0., min(nyquist, a)), max(0., min(nyquist, b))] for side, (a, b) in
               dict(lower=(centre-boundary, centre-necessary/2), upper=(centre+necessary/2, centre+boundary)).items()}
    covered = {side: span if span[1] > span[0] else None for side, span in covered.items()}
    testable = bool(np.any(domain)) and need[domain].max() > 0 and need[domain].max() >= strictest
    result = dict(base_hz=base, boundary_hz=boundary, domain_hz=dict(lower=[centre-boundary, centre-necessary/2],
                  upper=[centre+necessary/2, centre+boundary]), covered_hz=covered,
                  reference='pep' if rbw is not None else 'dBsd', worst_hz=None, margin_db=None,
                  passed=None, status=UNTESTABLE,
                  beyond_boundary_peak_dbsd=round(float(psd[offset > boundary].max()), 2) if np.any(offset > boundary) else None)
    if np.any(domain):
        margin = -level[domain]-need[domain]
        i = int(np.argmin(margin))
        result.update(worst_hz=round(float(freq[domain][i]), 2), margin_db=round(float(margin[i]), 2),
                      profile=profile(offset, level, need, domain, freq < centre))
        if testable:
            result.update(passed=bool(margin[i] >= 0), status='pass' if margin[i] >= 0 else 'fail')
    return result


def profile(offset, level, need, domain, below, buckets=160):
    """Level and limit against offset from the centre on each side: the least-margin bin of each bucket."""
    sides = {}
    for side, on in (('lower', domain & below), ('upper', domain & ~below)):
        index = np.flatnonzero(on)
        if not len(index):
            continue
        rows = []
        for part in np.array_split(index, min(buckets, len(index))):
            j = part[np.argmin(-level[part]-need[part])]
            rows.append([round(float(offset[j]), 2), round(float(max(level[j], FLOOR_DB)), 2), round(float(-need[j]), 2)])
        sides[side] = sorted(rows)
    return sides


def passband(power, spacing, claim=None, x26=None):
    """A burst's 99% occupied edges and centroid; against a claim, its edges where declared, else its width alone,
    about the measured centroid. The edges need no reference bandwidth, so short bursts count; only the -26 dB edges do."""
    f = np.arange(len(power))*spacing
    total = float(power.sum())
    lower, upper, width = half_percent(power, spacing)
    centroid = float(np.dot(f, power))/total
    result = dict(occupied_lower_hz=lower, occupied_upper_hz=upper, occupied_width_hz=width,
                  x_db_26_lower_hz=x26 and x26['lower_hz'], x_db_26_upper_hz=x26 and x26['upper_hz'],
                  centroid_hz=round(centroid, 2))
    top = 1.25*upper
    if claim:
        if 'width_hz' in claim:
            low, high = centroid-claim['width_hz']/2, centroid+claim['width_hz']/2
            beyond, excess = None, round(max(0., width-claim['width_hz']), 2)
        else:
            low, high = claim['low_hz'], claim['high_hz']
            beyond = dict(lower=round(max(0., low-lower), 2), upper=round(max(0., upper-high), 2))
            excess = max(beyond.values())
        result.update(claim=dict(claim), low_hz=round(low, 2), high_hz=round(high, 2),
                      below_fraction=float(power[f < low].sum())/total, above_fraction=float(power[f > high].sum())/total,
                      beyond_hz=beyond, excess_hz=excess, within=not excess)
        top = max(top, 1.25*high)
    result['profile'] = psd_profile(power, spacing, max(4000., top))
    return result


def psd_profile(power, spacing, top_hz, buckets=240):
    """Level in dB relative to the strongest bin, the highest bin of each span up to `top_hz`."""
    level = 10*np.log10(np.maximum(power/power.max(), 1e-30))
    edges = np.linspace(0, min(top_hz, (len(power)-1)*spacing), buckets+1)
    out = []
    for a, b in zip(edges, edges[1:]):
        part = level[int(a/spacing):max(int(a/spacing)+1, int(b/spacing))]
        out.append([round(float((a+b)/2), 1), round(float(max(part.max(), -120.)), 2)])
    return out


def passband_verdict(claim):
    if 'width_hz' in claim:
        return 'declared-width', '99% occupied width within the declared width', f"declared width {claim['width_hz']:g} Hz"
    return ('declared-passband', '99% occupied band within the declared passband',
            f"declared passband {claim['low_hz']:g}-{claim['high_hz']:g} Hz")


def measure(x, rate, start, *, necessary=None, centre=None, masks=(), points=None, channel=None, band=None,
            rbw=None, threshold_db=10., transient_ms=1., splatter_ms=10., claim=None):
    power, spacing = energy_spectrum(x, rate)
    bins = min(len(power), max(1, round(reference_bandwidth(rbw, necessary)/spacing)))
    banded = sliding(power, bins)
    lo, hi, width = half_percent(power, spacing)
    centre = (lo+hi)/2 if centre is None else centre
    rms = math.sqrt(float(np.dot(x, x))/len(x))
    envelope_result, histogram = papr(x)
    pep = rms**2*10**(envelope_result['peak_db']/10)
    rise, fall = edge_times(x, rate, math.sqrt(2)*rms, max(1, round(transient_ms*rate/1e3)))
    row = dict(start_s=start/rate, duration_s=len(x)/rate, rms=rms, centre_hz=round(centre, 2), reference_bandwidth_hz=round(bins*spacing, 3),
               occupied=dict(lower_hz=lo, upper_hz=hi, width_hz=width), x_db_26=x_db(banded, spacing, 26),
               envelope=envelope_result,
               transients=dict(rise_ms=rise, fall_ms=fall, smoothing_ms=transient_ms,
                               splatter=splatter(x, rate, max(4, round(splatter_ms*rate/1e3)))),
               lines=lines(power, banded, spacing, bins, threshold_db, centre, necessary),
               adjacent=None, masks={}, verdicts=[])
    if channel:
        row['adjacent'] = adjacent(power, spacing, channel, band or width, centre, rate/2)
    row['passband'] = result = passband(power, spacing, claim, row['x_db_26'])
    if claim:
        limit, what, said = passband_verdict(claim)
        row['verdicts'].append(dict(limit=limit, measure=what, value=result['excess_hz'], passed=result['within'],
                                    status='pass' if result['within'] else 'fail', citation=said))
    if necessary:
        for name in masks:
            spec = LIMITS[name]
            if 'lower_threshold_hz' in spec:
                row['masks'][name] = result = mask(spec, power, banded, spacing, centre, necessary, pep)
                row['verdicts'].append(dict(limit=name, measure='out-of-band mask margin (dB)', value=result['margin_db'],
                                            passed=result['passed'], status=result['status'], citation=spec['citation']))
        if points:
            row['masks']['declared'] = mask(dict(points=points), power, banded, spacing, centre, necessary, pep) | dict(
                passed=None, status='declared, not judged')
    return row, histogram


def reference_bandwidth(rbw, necessary):
    return rbw or (necessary/100 if necessary else 10.)


def winlink_verdict(rows):
    """The Winlink screen's occupied-bandwidth verdict over the bench's own burst widths."""
    spec = LIMITS['winlink-acceptance']
    ceiling = spec['occupied_ceiling_hz']
    wide = [r for r in rows if r.get('width_hz') is not None]
    top = max((r['width_hz'] for r in wide), default=None)
    steady = max((r['width_hz'] for r in wide if r['samples'] >= STEADY), default=None)
    if top is None:
        status = 'incomplete'
    elif top <= ceiling:
        status = 'within-ceiling'
    elif steady is not None and steady <= ceiling:
        status = 'short-bursts-above-ceiling'
    else:
        status = 'above-ceiling'
    return dict(limit='winlink-acceptance', measure='99% occupied bandwidth (Hz)', citation=spec['citation'], ceiling=ceiling,
                widest_hz=top, widest_steady_hz=steady, bursts=len(wide), failed=sum(r['width_hz'] > ceiling for r in wide),
                status=status, passed=dict([('within-ceiling', True), ('above-ceiling', False)]).get(status))


def implementation(label, sources, rate, *, gate=None, **options):
    """Every burst in every source, and the worst case over them."""
    winlink = 'winlink-acceptance' in options['masks']
    rows, cut, short, bands = [], [], [], []
    pooled, samples, seconds = np.zeros(len(RELATIVE), dtype=np.int64), 0, 0.
    for source in sources:
        x, file_rate = read_audio(source, rate)
        if winlink and (file_rate != RATE or gate is not None):
            raise ValueError('winlink-acceptance reads the bench cut: 48 kHz audio and exact-zero silence')
        found = segments(x, file_rate, gate=gate, occupied=winlink)
        cut += found
        for b in found:
            start, length = b['start_sample'], b['samples']
            needed = 8*file_rate/reference_bandwidth(options['rbw'], options['necessary'])
            burst = np.asarray(x[start:start+length], dtype=float)
            if length < needed:
                short.append(dict(source=str(source), start_s=start/file_rate, duration_s=length/file_rate,
                                  needed_s=needed/file_rate))
                bands.append(dict(source=str(source), start_s=start/file_rate, duration_s=length/file_rate, short=True,
                                  **passband(*energy_spectrum(burst, file_rate), options.get('claim'))))
                continue
            row, histogram = measure(burst, file_rate, start, **options)
            rows.append(dict(source=str(source)) | row)
            bands.append(dict(source=str(source), start_s=start/file_rate, duration_s=length/file_rate, short=False,
                              **row.pop('passband')))
            pooled += histogram
            samples += length
            seconds += length/file_rate
    worst = summarize(rows)
    worst['envelope_ccdf'] = ccdf(pooled, samples) if samples else None
    # Only the least-margin burst keeps its mask profile, so the record stays small.
    worst['mask_profile'] = {}
    for name in sorted({name for row in rows for name in row['masks']}):
        held = [row for row in rows if row['masks'].get(name, {}).get('margin_db') is not None]
        if held:
            row = min(held, key=lambda r: r['masks'][name]['margin_db'])
            result = row['masks'][name]
            worst['mask_profile'][name] = dict(source=row['source'], start_s=row['start_s'], reference=result['reference'],
                                               margin_db=result['margin_db'], **result['profile'])
    claim = options.get('claim')
    if bands:
        band = max(bands, key=lambda b: (b.get('excess_hz', 0), b['occupied_width_hz']))
        worst['passband'] = dict(band)
    for band in bands:
        band.pop('profile')
    for row in rows:
        for result in row['masks'].values():
            result.pop('profile', None)
    verdicts = {}
    for row in rows:
        for v in row['verdicts']:
            if v['limit'] in ('declared-width', 'declared-passband'):
                continue
            seen = verdicts.setdefault(v['limit'], dict(limit=v['limit'], measure=v['measure'], citation=v['citation'],
                                                         bursts=0, failed=0, untestable=0))
            seen['bursts'] += 1
            seen['failed'] += v['passed'] is False
            seen['untestable'] += v['passed'] is None
    for v in verdicts.values():
        v['passed'] = None if v['untestable'] == v['bursts'] else v['failed'] == 0
        v['status'] = UNTESTABLE if v['passed'] is None else 'pass' if v['passed'] else 'fail'
    if claim:
        limit, what, said = passband_verdict(claim)
        failed = sum(not b['within'] for b in bands)
        passed = (not failed) if bands else None
        verdicts[limit] = dict(limit=limit, measure=what, citation=said, bursts=len(bands), failed=failed, untestable=0,
                               passed=passed, status='not testable: no measurable burst' if passed is None else 'pass' if passed else 'fail')
    if winlink:
        verdicts['winlink-acceptance'] = winlink_verdict(cut)
    return dict(label=label, sources=[str(s) for s in sources], bursts_cut=len(cut), bursts=len(rows), too_short=short,
                keyed_seconds=seconds, worst=worst, verdicts=list(verdicts.values()), rows=rows, bands=bands)


def summarize(rows):
    def most(values, pick=max):
        values = [v for v in values if v is not None]
        return pick(values) if values else None
    return dict(
        occupied_hz=most(r['occupied']['width_hz'] for r in rows),
        x_db_26_hz=most(r['x_db_26']['width_hz'] for r in rows),
        peak_db=most(r['envelope']['peak_db'] for r in rows),
        rise_ms=most((r['transients']['rise_ms'] for r in rows), min),
        fall_ms=most((r['transients']['fall_ms'] for r in rows), min),
        onset_outside_dbc=most(r['transients']['splatter'] and r['transients']['splatter']['onset_outside_dbc'] for r in rows),
        release_outside_dbc=most(r['transients']['splatter'] and r['transients']['splatter']['release_outside_dbc'] for r in rows),
        lines=most(r['lines']['count'] for r in rows),
        adjacent_ratio_db=most((a['ratio_db'] for r in rows if r['adjacent'] for a in r['adjacent']['rows']), min),
        mask_margin_db={name: most((r['masks'][name]['margin_db'] for r in rows if name in r['masks']), min)
                        for name in dict.fromkeys(n for r in rows for n in r['masks'])})


def winlink_sources(run):
    """Transmit evidence of the attempts a Winlink report reads, grouped by the kit that keyed it."""
    from winlink.runner import Store
    store, groups = Store(run), {}
    try:
        plan = store.plan(check=False)
        selection, names = plan['selection'], [t['trial'] for t in plan['trials']+plan['clean']]
        bandwidth = selection['bandwidth_hz']
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f'{run}: not a Winlink run plan: {error!r}') from None
    for name in names:
        path, _ = store.selected(name)
        for side in 'ab':
            audio = path/'evidence'/f'tx-{side}.f64le' if path else None
            if audio and audio.is_file():
                groups.setdefault(selection[side], []).append(audio)
    if not groups:
        raise ValueError(f'{run}: no counted attempt kept its transmit audio')
    return groups, bandwidth


def sweep_sources(run):
    """Transmit audio of every finished attempt of a sweep run, grouped by its bandwidth setting."""
    plan = json.loads((Path(run)/'plan.json').read_text())
    if plan.get('retention', 'all-audio') != 'all-audio':
        raise ValueError(f"{run}: retention {plan['retention']} deletes transmit audio; measure an all-audio run")
    groups = {}
    for cell in plan['cells']:
        for attempt in sorted((Path(run)/'attempts'/cell['cell_id']).glob('*')):
            if not (attempt/'result.json').is_file():
                continue
            for side in 'ab':
                audio = attempt/f'tx-{side}.f64le'
                if audio.is_file() and audio.stat().st_size:
                    groups.setdefault(f"{cell['bandwidth_hz']} Hz", []).append(audio)
    if not groups:
        raise ValueError(f'{run}: no attempt kept its transmit audio')
    return groups


def labelled(text, parse, usage):
    label, _, value = text.rpartition('=')
    try:
        return label or None, parse(value)
    except ValueError:
        raise argparse.ArgumentTypeError(usage) from None


def passband_argument(text):
    def parse(value):
        low, high = map(float, value.split(':'))
        if not (math.isfinite(high) and 0 <= low < high):
            raise ValueError
        return dict(low_hz=low, high_hz=high)
    return labelled(text, parse, 'give [LABEL=]LOW:HIGH in Hz, 0 <= LOW < HIGH')


def width_argument(text):
    def parse(value):
        width = float(value)
        if not (math.isfinite(width) and width > 0):
            raise ValueError
        return dict(width_hz=width)
    return labelled(text, parse, 'give [LABEL=]HZ, a finite positive width')


def claims_of(passbands, widths):
    """Each label's one claim; None labels the claim for every group."""
    claims = {}
    for label, claim in [*passbands, *widths]:
        if label in claims:
            raise ValueError(f'{label or "every group"} has more than one declared passband or width')
        claims[label] = claim
    return claims


def markdown(report):
    def show(v, unit=''):
        return '-' if v is None else (f'{v:.2f}{unit}' if isinstance(v, float) else f'{v}{unit}')
    o = report['options']
    out = ['# Emissions', '',
           f"Necessary bandwidth {show(o['necessary_hz'], ' Hz')}, limits {', '.join(o['masks']) or 'none'}, "
           f"adjacent channel {show(o['channel_hz'], ' Hz')}. Bursts are cut at 20 ms of "
           + (f"samples below {o['silence_db']:g} dBFS." if o['silence_db'] is not None else 'exactly zero samples.'), '']
    for imp in report['implementations']:
        w = imp['worst']
        ccdf_text = ', '.join(f"{p['probability']:g}: {show(p['papr_db'], ' dB')}" for p in w['envelope_ccdf'] or [])
        out += [f"## {imp['label']}", '',
                f"**{imp['bursts_cut']} bursts cut, {imp['bursts']} measured, {len(imp['too_short'])} too short for the reference bandwidth.** "
                f"{imp['keyed_seconds']:.1f} s measured. Worst case over measured bursts:", '',
                '| Measure | Value |', '|---|---|',
                f"| 99% occupied bandwidth | {show(w['occupied_hz'], ' Hz')} |",
                f"| -26 dB bandwidth | {show(w['x_db_26_hz'], ' Hz')} |",
                f"| Envelope peak over mean | {show(w['peak_db'], ' dB')} |",
                f"| Envelope CCDF (pooled) | {ccdf_text or '-'} |",
                f"| Fastest rise / fall | {show(w['rise_ms'], ' ms')} / {show(w['fall_ms'], ' ms')} |",
                f"| Key-up / key-down energy beyond the steady band | {show(w['onset_outside_dbc'], ' dBc')} / {show(w['release_outside_dbc'], ' dBc')} |",
                f"| Discrete lines in one burst | {show(w['lines'])} |",
                f"| Lowest adjacent band power ratio | {show(w['adjacent_ratio_db'], ' dB')} |"]
        out += [f"| Mask margin, {name} | {show(v, ' dB')} |" for name, v in w['mask_margin_db'].items()]
        if w.get('passband'):
            b = w['passband']
            out.append(f"| 99% band, worst burst | {b['occupied_lower_hz']:.1f}-{b['occupied_upper_hz']:.1f} Hz |")
        if imp['verdicts']:
            out += ['', '| Limit | Measure | Bursts | Over the limit | Verdict | Source |', '|---|---|---|---|---|---|']
            out += [f"| {v['limit']} | {v['measure']} | {v['bursts']} | {v['failed']} | {v['status']} | {v['citation']} |"
                    for v in imp['verdicts']]
        out.append('')
    return '\n'.join(out)


def points_argument(text):
    pairs = [tuple(map(float, p.split(':'))) for p in text.split(',')]
    if len(pairs) < 2 or any(b[0] <= a[0] for a, b in zip(pairs, pairs[1:])):
        raise argparse.ArgumentTypeError('give OFFSET%:DB pairs in rising offset order')
    return tuple(pairs)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='hfinterop emissions', description=__doc__.splitlines()[0])
    parser.add_argument('audio', nargs='*', type=Path, help='Transmit audio: .f64le samples or a mono .wav.')
    parser.add_argument('--winlink-run', type=Path, help='Measure the transmit evidence of a completed Winlink run.')
    parser.add_argument('--sweep-run', type=Path, help='Measure the transmit audio of a sweep run, grouped by bandwidth setting.')
    parser.add_argument('--label', help='Implementation name for all AUDIO. Default: each file stem.')
    parser.add_argument('--rate', type=int, default=RATE, help='Sample rate of .f64le audio. Default: 48000.')
    parser.add_argument('--necessary-hz', type=float, help='Declared necessary bandwidth. A Winlink run defaults to its bandwidth.')
    parser.add_argument('--centre-hz', type=float, help='Audio frequency of the emission centre. Default: middle of each burst\'s 99%% band.')
    parser.add_argument('--mask', action='append', default=[], choices=sorted(LIMITS), help='Written limit set to judge against; repeatable.')
    parser.add_argument('--mask-points', type=points_argument, metavar='PCT:DB,...',
                        help='Declared attenuation mask over offset from centre as %% of the necessary bandwidth; its margin carries no verdict.')
    parser.add_argument('--passband', type=passband_argument, action='append', default=[], metavar='[LABEL=]LOW:HIGH',
                        help='Declared passband edges in audio Hz, for every group or for the group LABEL; repeatable.')
    parser.add_argument('--passband-width', type=width_argument, action='append', default=[], metavar='[LABEL=]HZ',
                        help='Declared width alone, judged about the measured centroid; repeatable.')
    parser.add_argument('--channel-hz', type=float, help='Channel separation for adjacent band power ratios.')
    parser.add_argument('--adjacent-hz', type=float, help='Adjacent band width. Default: the burst\'s 99%% occupied bandwidth.')
    parser.add_argument('--rbw-hz', type=float, help='Reference bandwidth. Default: 1%% of the necessary bandwidth, else 10 Hz.')
    parser.add_argument('--line-threshold-db', type=float, default=10., help='Line detection threshold over the local spectrum. Default: 10.')
    parser.add_argument('--transient-ms', type=float, default=1., help='Envelope smoothing for rise and fall times. Default: 1.')
    parser.add_argument('--splatter-ms', type=float, default=10., help='Edge and steady window length for splatter. Default: 10.')
    parser.add_argument('--silence-db', type=float, metavar='DBFS',
                        help='Treat samples below this level as silence when cutting bursts, for recorded or dithered audio. '
                             'Default: only exact zeros.')
    parser.add_argument('--out', type=Path, help='Write emissions.json and emissions.md here.')
    args = parser.parse_args(argv)
    if bool(args.audio) + bool(args.winlink_run) + bool(args.sweep_run) != 1:
        parser.error('give one of AUDIO files, --winlink-run or --sweep-run')
    try:
        return run(parser, args)
    except (ValueError, OSError) as error:
        print(f'emissions: {error}', file=sys.stderr)
        return 2


def run(parser, args):
    necessary = args.necessary_hz
    if args.winlink_run:
        groups, declared = winlink_sources(args.winlink_run)
        necessary = necessary or float(declared)
    elif args.sweep_run:
        groups = sweep_sources(args.sweep_run)
    elif args.label:
        groups = {args.label: args.audio}
    else:
        groups = {}
        for path in args.audio:
            groups.setdefault(path.stem, []).append(path)
    if (args.mask_points or any('lower_threshold_hz' in LIMITS[m] for m in args.mask)) and not necessary:
        parser.error('a mask needs --necessary-hz')
    gate = None if args.silence_db is None else 10**(args.silence_db/20)
    try:
        claims = claims_of(args.passband, args.passband_width)
    except ValueError as error:
        parser.error(str(error))
    if set(claims) - {None} - set(groups):
        parser.error(f'a claim names no measured group: {", ".join(sorted(set(claims) - {None} - set(groups)))}')
    options = dict(necessary=necessary, centre=args.centre_hz, masks=args.mask, points=args.mask_points,
                   channel=args.channel_hz, band=args.adjacent_hz, rbw=args.rbw_hz, threshold_db=args.line_threshold_db,
                   transient_ms=args.transient_ms, splatter_ms=args.splatter_ms)
    report = dict(schema=SCHEMA, options=dict(necessary_hz=necessary, centre_hz=args.centre_hz, masks=args.mask,
                                              mask_points=args.mask_points, channel_hz=args.channel_hz, adjacent_hz=args.adjacent_hz,
                                              rbw_hz=args.rbw_hz, line_threshold_db=args.line_threshold_db,
                                              transient_ms=args.transient_ms, splatter_ms=args.splatter_ms,
                                              silence_db=args.silence_db,
                                              winlink_run=str(args.winlink_run) if args.winlink_run else None,
                                              sweep_run=str(args.sweep_run) if args.sweep_run else None,
                                              passbands=[dict(label=k, **v) for k, v in claims.items()]),
                  implementations=[implementation(label, sources, args.rate, gate=gate, claim=claims.get(label, claims.get(None)), **options)
                                   for label, sources in groups.items()])
    if not any(i['bursts_cut'] for i in report['implementations']):
        raise ValueError('no keyed bursts in the audio')
    text = markdown(report)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out/'emissions.json').write_text(json.dumps(report, indent=1, default=lambda o: o.item())+'\n')
        (args.out/'emissions.md').write_text(text+'\n')
    print(text)
    return 1 if any(v['passed'] is False for i in report['implementations'] for v in i['verdicts']) else 0


if __name__ == '__main__':
    sys.exit(main())
