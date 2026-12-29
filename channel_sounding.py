# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Sound each channel simulator and compare it with ITU-R F.1487 and with the other.

A 49-tone comb repeating every 20 ms drives the simulator's public signal path.
Each frame's transfer at the tones, divided by the simulator's own unfaded
response, is fitted with two delayed paths. Each statistic of the path gains is
standardized by its deviation under the preset's model and checked against one
familywise limit; the simulators are compared the same way.
"""
import argparse
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
from scipy import fft, signal, stats
from scipy.special import hyp2f1

if __package__:
    from .channel_rng import key_for, normal
    from .interop_channel import Channel, ChannelSpec
else:
    from channel_rng import key_for, normal
    from interop_channel import Channel, ChannelSpec

SCHEMA = 'hfinterop.channel-sounding/2'
RATE, FRAME = 48000, 960
STEP = RATE/FRAME
TONES = np.arange(8, 57)*STEP
BINS = np.arange(8, 57)
SETTLE = 10
ROOT, GROUP = '00000000000000000000000020261222', 'channel-sounding/1'
# From ITU-R F.1487 Annex 3:
# (differential delay s, 2-sigma frequency spread Hz, clause).
STANDARD = {
    'watterson-good/1': (.5e-3, .1, 'ITU-R F.1487 Annex 3 §3.1, mid-latitude quiet (F.520 good)'),
    'watterson-moderate/1': (1e-3, .5, 'ITU-R F.1487 Annex 3 §3.2, mid-latitude moderate (F.520 moderate)'),
    'watterson-poor-midlat/1': (2e-3, 1., 'ITU-R F.1487 Annex 3 §3.3, mid-latitude disturbed'),
    'watterson-poor-f520/1': (2e-3, 1.5, 'ITU-R F.1487 Annex 3 §2.2, low-latitude moderate (F.520 poor)'),
}
# A record spans 60/spread seconds: duration times sigma is 30, the same statistical power for every preset.
SPAN = 60
RHO = {'acf_075': .75, 'spread_2sigma_hz': .5, 'acf_025': .25}
# The largest standardized deviation of one record is heavier-tailed than a normal. On 65,000
# null records (null_maxima) over the four presets, Z exceeds it in 0.07-0.15% of records,
# so a seven-preset run at one record raises a false alarm with probability 0.7%, under
# ALPHA. More records lighten the tail.
ALPHA, PRESET_RUN = .01, 7
Z = 4.4
DELAY_TOLERANCE_S = 1/RATE
RESIDUAL_TOLERANCE = .01
RECEIPT = Path(__file__).with_name('channel-sounding.json')
# The IONOS port's own constants (pinned commit): polar Box-Muller rejecting s < 0.1 leaves
# E[-ln s] = (0.9 + 0.1 ln 0.1)/0.9 per unit std^2 in each component, std = 4; its GAUSS
# FIR passes sum h^2 = 0.0194124; the Q15 Hilbert taps have mean-square gain 1.02769 over
# the probe tones; output is divided by PATH_SELECT*WGN_GAIN = 0.5*0.8498 against WGN at 0.8498.
_COMPONENT = (0.9+0.1*math.log(0.1))/0.9*16*0.0194124
IONOS_GAIN_DB = 10*math.log10(2*_COMPONENT*(1+1.02769)/0.8498**2)
IONOS_GAIN_DB_WITHOUT_HILBERT = 10*math.log10(2*_COMPONENT*2/0.8498**2)


def probe():
    k = np.arange(len(TONES))
    phase = -np.pi*k*k/len(TONES)
    n = np.arange(FRAME)
    x = np.sum(np.cos(2*np.pi*TONES[:, None]*n/RATE+phase[:, None]), axis=0)
    return .12*x/np.sqrt(np.mean(x*x))


def common(spec):
    return Channel(spec).process, lambda: None


def ionos(spec):
    """The port's own output, ahead of the Winlink screen's acceptance band-pass."""
    if __package__:
        from .winlink.ionos import IonosChannel
    else:
        from winlink.ionos import IonosChannel
    channel = IonosChannel(spec)
    return (lambda x: channel.exchange(x)[0]), channel.close


def ionos_unavailable():
    try:
        if __package__:
            from .winlink.ionos import selection
        else:
            from winlink.ionos import selection
        selection()
    except (ValueError, OSError) as error:
        return str(error)
    return None


# Each simulator, its presets, and the gain its own definition predicts.
SIMULATORS = {'hfinterop-channel/1': (common, tuple(STANDARD), 0.),
              'ionos-port': (ionos, ('watterson-good/1', 'watterson-moderate/1', 'watterson-poor-midlat/1'), IONOS_GAIN_DB)}
COMMON, PORT = SIMULATORS


def record_seconds(model):
    return SPAN/STANDARD[model][1]


def transfer(make, model, replicate, frames):
    """Per-frame complex transfer at the tones, frames x tones."""
    total = (SETTLE+frames)*FRAME
    # As the planner does, the model joins the group, so presets draw independent fades.
    spec = ChannelSpec(model=model, root_seed_hex=ROOT, realization_group=f'{GROUP}:{model}', replicate=replicate,
                       noise_enabled=False, signal_band_hz=(TONES[0], TONES[-1]), horizon_samples=total)
    x = probe()
    reference = fft.rfft(x)[BINS]
    block = np.tile(x, 50)
    process, close = make(spec)
    rows, at = [], 0
    try:
        while at < total:
            n = min(len(block), total-at)
            y = np.asarray(process(block[:n]), dtype=float).reshape(-1, FRAME)
            rows.append(fft.rfft(y, axis=1)[:, BINS]/reference)
            at += n
    finally:
        close()
    return np.concatenate(rows)[SETTLE:]


def steering(delays):
    return np.exp(-2j*np.pi*TONES[:, None]*np.asarray(delays, dtype=float)[None, :])


def captured(c, first, second):
    """Energy of the mean covariance c inside span{a(first), a(second)}, for each delay pair."""
    a, b = steering(first), steering(second)
    m_aa = np.einsum('kp,kl,lp->p', a.conj(), c, a).real
    m_bb = np.einsum('kp,kl,lp->p', b.conj(), c, b).real
    m_ab = np.einsum('kp,kl,lp->p', a.conj(), c, b)
    s = np.sum(a.conj()*b, axis=0)
    k = len(TONES)
    return (k*m_aa+k*m_bb-2*(s.conj()*m_ab).real)/(k*k-abs(s)**2)


def two_paths(h):
    """Least-squares delays of a two-path fit, coarse samples then 1/16 sample, and the path gains."""
    c = h.T@h.conj()/len(h)
    grid = np.arange(-48, 289)
    i, j = np.triu_indices(len(grid), 4)
    energy = captured(c, grid[i]/RATE, grid[j]/RATE)
    best = int(np.argmax(energy))
    fine = np.arange(-16, 17)/16
    u, v = np.meshgrid(grid[i[best]]+fine, grid[j[best]]+fine, indexing='ij')
    energy = captured(c, u.ravel()/RATE, v.ravel()/RATE)
    best = int(np.argmax(energy))
    delays = np.array([u.ravel()[best], v.ravel()[best]])/RATE
    a = steering(delays)
    gains = np.linalg.solve(a.conj().T@a, a.conj().T@h.T)
    return delays, gains, float(1-energy[best]/np.trace(c).real)


def lags(spread):
    sigma = spread/2
    return {name: max(1, round(math.sqrt(-math.log(rho)/2)/(math.pi*sigma*FRAME/RATE))) for name, rho in RHO.items()}


def moments(g, spread):
    p = float(np.mean(abs(g)**2))
    return dict(power=p, mean_amplitude=float(np.mean(abs(g))), fourth=float(np.mean(abs(g)**4)),
                acf={name: [float(z.real), float(z.imag)] for name, z in
                     ((name, np.vdot(g[:-lag], g[lag:])/(len(g)-lag)) for name, lag in lags(spread).items())})


def record(make, model, replicate):
    frames = round(record_seconds(model)*STEP)
    through = transfer(make, 'awgn/1', replicate, 16).mean(axis=0)
    h = transfer(make, model, replicate, frames)/through
    delays, gains, residual = two_paths(h)
    cross = np.vdot(gains[1], gains[0])/frames
    return dict(replicate=replicate, frames=frames, delays_s=delays.tolist(), two_path_residual=residual,
                cross=[float(cross.real), float(cross.imag)], paths=[moments(g, STANDARD[model][1]) for g in gains],
                gains_sha256=hashlib.sha256(gains.astype('<c16').tobytes()).hexdigest())


@lru_cache(maxsize=None)
def variances(spread, frames):
    """Asymptotic variances of one record's estimators under the preset's model.

    Moments of circular complex Gaussian taps with normalized autocorrelation r(k):
    Cov(|g_n|^2, |g_m|^2) = r^2 (Bartlett), Cov(|g_n|, |g_m|) = pi/4 (2F1(-1/2,-1/2;1;r^2) - 1),
    Cov(|g_n|, |g_m|^2) = sqrt(pi)/4 r^2, and the fourth-moment ratio has 4 r^4.
    """
    k = np.arange(-(frames-1), frames)
    w = (1-abs(k)/frames)/frames
    def r(shift):
        return np.exp(-2*(np.pi*spread/2*(k+shift)*FRAME/RATE)**2)
    r0 = r(0)
    power = float(np.sum(w*r0**2))
    a = math.sqrt(math.pi)/2
    amplitude = float(np.sum(w*math.pi/4*(hyp2f1(-.5, -.5, 1, r0**2)-1)))
    mixed = float(np.sum(w*r0**2))*math.sqrt(math.pi)/4
    v = dict(power=power, fourth_moment=float(np.sum(w*4*r0**4)),
             mean_over_rms=amplitude-a*mixed+a*a/4*power, acf={}, imag={})
    for name, lag in lags(spread).items():
        rho = float(np.exp(-2*(np.pi*spread/2*lag*FRAME/RATE)**2))
        same = float(np.sum(w*(r0**2+r(lag)*r(-lag))/2))
        zero = float(np.sum(w*r(lag)*r0))
        v['acf'][name] = (rho, same-2*rho*zero+rho*rho*power)
        v['imag'][name] = float(np.sum(w*(r0**2-r(lag)*r(-lag))/2))
    return v


def check(value, expected, sd):
    z = (value-expected)/sd if np.isfinite(value) else math.inf
    return dict(value=value, expected=expected, sd=sd, z=z, tolerance=Z*sd, within_tolerance=bool(abs(z) <= Z))


def bound(value, expected, tolerance):
    return dict(value=value, expected=expected, tolerance=tolerance, within_tolerance=bool(abs(value-expected) <= tolerance))


def summarize(model, records, gain_db=0.):
    """Pool equal-length records and check every estimate against the preset and the expected gain."""
    excess, spread, reference = STANDARD[model]
    count, frames = len(records), records[0]['frames']
    v = variances(spread, frames)
    dt = FRAME/RATE
    def pooled(path, key):
        return float(np.mean([r['paths'][path][key] for r in records]))
    power = [pooled(p, 'power') for p in (0, 1)]
    checks = dict(
        excess_delay_ms=bound(1e3*float(np.mean([np.diff(r['delays_s'])[0] for r in records])), 1e3*excess,
                              1e3*DELAY_TOLERANCE_S),
        two_path_residual=bound(max(r['two_path_residual'] for r in records), 0., RESIDUAL_TOLERANCE),
        path_power_ratio_db=check(10*math.log10(power[1]/power[0]), 0., 10/math.log(10)*math.sqrt(2*v['power']/count)),
        gain_db=check(10*math.log10(power[0]+power[1]), gain_db,
                      10/math.log(10)*math.sqrt(v['power']*(power[0]**2+power[1]**2)/count)/(power[0]+power[1])))
    # |c|^2 is exponential under independence; z is the normal deviate of the same tail probability.
    cross = np.mean([complex(*r['cross']) for r in records])/math.sqrt(power[0]*power[1])
    mean_square = v['power']/count
    z = float(stats.norm.isf(math.exp(-abs(cross)**2/mean_square)/2))
    checks['path_correlation'] = dict(value=float(abs(cross)), expected=0., z=z,
                                      tolerance=math.sqrt(-mean_square*math.log(2*stats.norm.sf(Z))),
                                      within_tolerance=bool(z <= Z))
    for p in (0, 1):
        checks[f'path{p}_mean_over_rms'] = check(pooled(p, 'mean_amplitude')/math.sqrt(power[p]), math.sqrt(math.pi)/2,
                                                 math.sqrt(v['mean_over_rms']/count))
        checks[f'path{p}_log_fourth_moment'] = check(math.log(pooled(p, 'fourth')/power[p]**2), math.log(2.),
                                                     math.sqrt(v['fourth_moment']/count)/2)
        for name, lag in lags(spread).items():
            rho, variance = v['acf'][name]
            c = complex(*np.mean([r['paths'][p]['acf'][name] for r in records], axis=0))/power[p]
            sd = math.sqrt(variance/count)
            if name == 'spread_2sigma_hz':
                width = 2*math.sqrt(-math.log(c.real)/2)/(math.pi*lag*dt) if c.real > 0 else math.inf
                checks[f'path{p}_{name}'] = check(width, spread, spread/2/(rho*abs(math.log(rho)))*sd)
                checks[f'path{p}_centroid_hz'] = check(math.atan2(c.imag, c.real)/(2*math.pi*lag*dt), 0.,
                                                       math.sqrt(v['imag'][name]/count)/(rho*2*math.pi*lag*dt))
            else:
                checks[f'path{p}_{name}'] = check(c.real, rho, sd)
    return dict(model=model, reference=reference, records=records, lags_frames=lags(spread), frame_seconds=dt,
                first_path_ms=1e3*float(np.mean([r['delays_s'][0] for r in records])),
                checks=checks, within_tolerance=all(c['within_tolerance'] for c in checks.values()))


def agreement(a, b):
    """Differences between two simulators' estimates, standardized by their combined deviation."""
    rows = {}
    for name, x in a['checks'].items():
        y = b['checks'][name]
        if name == 'excess_delay_ms':
            rows[name] = dict(values=[x['value'], y['value']], difference=x['value']-y['value'],
                              tolerance=1e3*DELAY_TOLERANCE_S)
        elif 'sd' in x and name != 'gain_db':
            sd = math.hypot(x['sd'], y['sd'])
            rows[name] = dict(values=[x['value'], y['value']], difference=x['value']-y['value'], sd=sd, tolerance=Z*sd)
    for row in rows.values():
        row['agrees'] = bool(abs(row['difference']) <= row['tolerance'])
    rows['first_path_ms'] = dict(values=[a['first_path_ms'], b['first_path_ms']], difference=a['first_path_ms']-b['first_path_ms'])
    return rows


def gain_difference(pairs, expected):
    """Gain of the first simulator less the second, pooled over presets, against the difference their constants give."""
    differences = [a['checks']['gain_db']['value']-b['checks']['gain_db']['value'] for a, b in pairs]
    sd = math.sqrt(sum(a['checks']['gain_db']['sd']**2+b['checks']['gain_db']['sd']**2 for a, b in pairs))/len(pairs)
    return dict(check(float(np.mean(differences)), expected, sd), presets=len(pairs), per_preset=differences)


def null_records(model, count, first=0, group='channel-sounding-null/1'):
    """Records whose path gains follow the preset's model exactly, power one-half each, at the frame rate."""
    excess, spread, _ = STANDARD[model]
    frames, dt = round(record_seconds(model)*STEP), FRAME/RATE
    t = np.arange(-math.ceil(.6/(spread/2*dt)), math.ceil(.6/(spread/2*dt))+1)*dt
    h = np.exp(-4*(np.pi*spread/2*t)**2)
    h /= np.sqrt(np.sum(h*h))
    rows = []
    for replicate in range(first, first+count):
        g = []
        for path in (0, 1):
            z = [normal(key_for(root_seed_hex=ROOT, realization_group=f'{group}:{model}', replicate=replicate,
                                direction='A->B', component=f'path{path}', quadrature=q), 0, frames+len(h)-1) for q in 'IQ']
            g.append(signal.fftconvolve(z[0]+1j*z[1], h, 'valid')/2)
        cross = np.vdot(g[1], g[0])/frames
        rows.append(dict(frames=frames, delays_s=[0., excess], two_path_residual=0.,
                         cross=[float(cross.real), float(cross.imag)], paths=[moments(x, spread) for x in g]))
    return rows


def largest_deviation(summary):
    return max(abs(c['z']) for c in summary['checks'].values() if 'z' in c)


def null_maxima(model, count, first=0):
    return np.array([largest_deviation(summarize(model, [r])) for r in null_records(model, count, first)])


def identity(name):
    if name == 'ionos-port':
        if __package__:
            from .winlink.ionos import selection
        else:
            from winlink.ionos import selection
        value = selection()
        return {k: value[k] for k in ('commit', 'repository', 'firmware', 'toolchain', 'binary_sha256', 'adapter_sha256')}
    if __package__:
        from .channel_validation import implementation_identity
    else:
        from channel_validation import implementation_identity
    spec = ChannelSpec(root_seed_hex=ROOT, realization_group=GROUP)
    return dict(sources=implementation_identity(), environment=Channel(spec).receipt()['environment'])


def leaves(value, prefix=''):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, f'{prefix}/{key}')
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from leaves(item, f'{prefix}/{index}')
    else:
        yield prefix, value


def replay(fresh, frozen):
    """Compare a regenerated record with a published one: integers exactly, floats within 1e-6."""
    old = dict(leaves(frozen))
    deviation = 0.
    for key, value in leaves(fresh):
        if key == '/gains_sha256':
            continue
        if isinstance(value, float) and isinstance(old.get(key), float):
            deviation = max(deviation, abs(value-old[key])/max(abs(old[key]), 1e-9))
        elif value != old.get(key):
            return dict(replays=False, field=key, exact=False)
    return dict(replays=deviation <= 1e-6, max_relative_deviation=deviation,
                exact=fresh['gains_sha256'] == frozen['gains_sha256'])


def published(name, model, path=RECEIPT):
    """A preset's summary in a sounding receipt, or None."""
    return json.loads(path.read_text())['simulators'].get(name, {}).get('presets', {}).get(model)


def sound(records=1, models=None):
    result = dict(schema=SCHEMA, root_seed_hex=ROOT, realization_group=f'{GROUP}:MODEL', records=records,
                  probe=dict(tones_hz=[TONES[0], TONES[-1], STEP], frame_samples=FRAME, rms=.12,
                             phases='-pi*k^2/49', sha256=hashlib.sha256(probe().astype('<f8').tobytes()).hexdigest()),
                  record_seconds='60/spread', settle_frames=SETTLE, through='awgn/1 without noise, 16 frames',
                  familywise_alpha=ALPHA, presets_per_run=PRESET_RUN, z=Z, delay_tolerance_s=DELAY_TOLERANCE_S,
                  residual_tolerance=RESIDUAL_TOLERANCE,
                  standard={m: dict(excess_delay_s=d, spread_2sigma_hz=s, reference=ref) for m, (d, s, ref) in STANDARD.items()},
                  expected_gain_db={name: gain for name, (_, _, gain) in SIMULATORS.items()},
                  simulators={}, agreement={}, known_answers={})
    for name, (make, supported, gain) in SIMULATORS.items():
        reason = ionos_unavailable() if make is ionos else None
        if reason:
            result['simulators'][name] = dict(skipped=reason)
            continue
        presets = {m: summarize(m, [record(make, m, r) for r in range(records)], gain)
                   for m in supported if not models or m in models}
        result['simulators'][name] = dict(identity=identity(name), presets=presets)
        if RECEIPT.exists():
            for model, summary in presets.items():
                frozen = {r['replicate']: r for r in (published(name, model) or {}).get('records', [])}
                for fresh in summary['records']:
                    old = frozen.get(fresh['replicate'])
                    if old is not None:
                        result['known_answers'].setdefault(name, {}).setdefault(model, []).append(
                            dict(replay(fresh, old), replicate=fresh['replicate']))
    sounded = {n: v['presets'] for n, v in result['simulators'].items() if 'presets' in v}
    if len(sounded) == 2:
        both = [m for m in STANDARD if all(m in presets for presets in sounded.values())]
        for model in both:
            result['agreement'][model] = dict(simulators=[COMMON, PORT],
                                              rows=agreement(sounded[COMMON][model], sounded[PORT][model]))
        if both:
            result['agreement']['gain_db'] = dict(simulators=[COMMON, PORT], **gain_difference(
                [(sounded[COMMON][m], sounded[PORT][m]) for m in both], SIMULATORS[COMMON][2]-SIMULATORS[PORT][2]))
    def replays(name):
        return all(k['replays'] for rows in result['known_answers'].get(name, {}).values() for k in rows)
    result['common_channel'] = dict(conforms=all(p['within_tolerance'] for p in sounded[COMMON].values()),
                                    replays=replays(COMMON))
    result['ionos_port'] = dict(skipped=result['simulators'][PORT]['skipped']) if PORT not in sounded else dict(
        within_tolerance_at_records=records if all(p['within_tolerance'] for p in sounded[PORT].values()) else None,
        outside_tolerance={m: [k for k, c in p['checks'].items() if not c['within_tolerance']]
                           for m, p in sounded[PORT].items() if not p['within_tolerance']},
        replays=replays(PORT))
    result['passed'] = result['common_channel']['conforms'] and result['common_channel']['replays']
    return result


def main(argv=None):
    p = argparse.ArgumentParser(prog='hfinterop channel-sound', description=__doc__)
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--records', type=int, default=1, help='records per preset, replicates 0..N-1 (default 1)')
    p.add_argument('--model', action='append', choices=list(STANDARD), help='sound only this preset; repeatable')
    args = p.parse_args(sys.argv[2:] if argv is None else argv)
    if args.out.exists():
        p.error('sounding output must be fresh')
    if args.records < 1:
        p.error('--records must be at least 1')
    result = sound(args.records, args.model)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('x') as stream:
        stream.write(json.dumps(result, indent=1, sort_keys=True)+'\n')
    print(json.dumps(dict(passed=result['passed'], common_channel=result['common_channel'],
                          ionos_port=result['ionos_port'], out=str(args.out))))
    return 0 if result['passed'] else 1
