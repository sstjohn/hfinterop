# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Emission measurements against synthetic signals of known properties."""
import json
import math
from pathlib import Path

import numpy as np
import pytest
from scipy.signal import firwin, lfilter

from emissions import main, measure

R = 48000


def keyed(x, ramp):
    w = np.ones(len(x))
    if ramp:
        r = (1-np.cos(np.pi*np.arange(ramp)/ramp))/2
        w[:ramp], w[-ramp:] = r, r[::-1]
    return x*w


def tone(f, seconds, ramp=480, level=1.):
    return keyed(level*np.sin(2*np.pi*f*np.arange(int(seconds*R))/R), ramp)


def band_noise(lo, hi, seconds, seed=1):
    h = firwin(4095, [lo, hi], pass_zero=False, fs=R)
    y = lfilter(h, 1, np.random.default_rng(seed).standard_normal(int(seconds*R)+len(h)))[len(h):]
    return keyed(y/np.sqrt(np.mean(y**2)), 480)


def test_peer_free_pure_tone():
    row, _ = measure(tone(1500, 2), R, 0, necessary=2400, masks=['sm1541-fixed-hf-up-to-50w', 'sm1541-amateur-hf'])
    assert abs(row['centre_hz']-1500) < 1 and row['occupied']['width_hz'] < 20
    row, _ = measure(tone(1500, 2), R, 0, necessary=2400, centre=1500, masks=['sm1541-fixed-hf-up-to-50w', 'sm1541-amateur-hf'])
    assert row['envelope']['peak_db'] < .1
    [line] = row['lines']['strongest']
    assert abs(line['frequency_hz']-1500) < 1 and abs(line['level_dbc']) < .1 and line['within_necessary']
    fixed, amateur = row['verdicts']
    # BL 30 kHz puts every attenuation the fixed mask asks for beyond 24 kHz audio.
    assert fixed['passed'] is None and fixed['status'] == 'not testable within the audio bandwidth'
    assert row['masks']['sm1541-fixed-hf-up-to-50w']['base_hz'] == 30000
    assert amateur['passed'] is True and amateur['status'] == 'pass'
    covered = row['masks']['sm1541-amateur-hf']['covered_hz']
    assert covered == dict(lower=[0, 300], upper=[2700, 11500])


def test_peer_free_amateur_mask_against_pep():
    t = np.arange(R)/R
    x = keyed(np.sin(2*np.pi*1500*t)+.1*np.sin(2*np.pi*7000*t), 480)
    row, _ = measure(x, R, 0, necessary=2400, centre=1500, masks=['sm1541-amateur-hf'])
    result = row['masks']['sm1541-amateur-hf']
    # The spur sits 137.5% of BL from centre, where 31 dB below PEP is asked; PEP is (1+0.1)^2/2.
    assert result['status'] == 'fail' and abs(result['worst_hz']-7000) < 60
    assert abs(result['margin_db']-(-10*math.log10(.01/1.21)-31)) < .3


def test_peer_free_mask_profile_holds_the_worst_point():
    t = np.arange(R)/R
    x = keyed(np.sin(2*np.pi*1500*t)+.1*np.sin(2*np.pi*7000*t), 480)
    row, _ = measure(x, R, 0, necessary=2400, centre=1500, masks=['sm1541-amateur-hf'])
    result = row['masks']['sm1541-amateur-hf']
    worst = min((p for side in ('lower', 'upper') for p in result['profile'].get(side, ())), key=lambda p: -p[1]+p[2])
    assert abs(-worst[1]+worst[2]-result['margin_db']) < .01 and abs(worst[0]-5500) < 60


def test_peer_free_band_noise_bandwidth_and_adjacent_power():
    x = band_noise(1000, 2000, 4)
    row, _ = measure(x, R, 0, necessary=1000, channel=1000, band=1000, centre=1500)
    assert 970 < row['occupied']['width_hz'] < 1030
    assert 990 < row['x_db_26']['width_hz'] < 1080
    assert row['lines']['count'] == 0
    # Keep both noises clear of the band edges so neither leaks into the other's band.
    inner, upper = band_noise(1050, 1950, 4), band_noise(2100, 2900, 4, seed=2)*10**(-30/20)
    row, _ = measure(inner+upper, R, 0, necessary=1000, channel=1000, band=1000, centre=1500)
    ratio = {(a['side'], a['order']): a['ratio_db'] for a in row['adjacent']['rows']}
    assert abs(ratio['upper', 1]-10*math.log10(1.001/.001)) < .3
    assert ratio['lower', 1] > 50 and ratio['lower', 2] is None


def test_peer_free_keying_transients():
    hard, _ = measure(tone(1000, 1, ramp=0), R, 0)
    soft, _ = measure(tone(1000, 1, ramp=480), R, 0)
    h, s = hard['transients'], soft['transients']
    # A raised-cosine amplitude ramp of T crosses 10% and 90% 0.59 T apart.
    assert abs(s['rise_ms']-5.9) < .3 and abs(s['fall_ms']-5.9) < .3
    assert h['rise_ms'] < 1 and h['fall_ms'] < 1
    assert h['splatter']['onset_outside_dbc']-s['splatter']['onset_outside_dbc'] > 20
    assert h['splatter']['onset_occupied_hz'] > 2*s['splatter']['onset_occupied_hz']
    assert s['splatter']['onset_outside_dbc'] < -30


def test_peer_free_multitone_envelope_ccdf():
    rng = np.random.default_rng(3)
    n, symbols = 2048, 400
    bins = np.arange(round(600*n/R), round(2600*n/R))
    spectrum = np.zeros((symbols, n//2+1), dtype=complex)
    spectrum[:, bins] = np.exp(2j*np.pi*rng.random((symbols, len(bins))))
    x = np.fft.irfft(spectrum, n).ravel()
    row, _ = measure(x/np.std(x), R, 0)
    # Many independent tones make a complex Gaussian envelope: P(power > k mean) = exp(-k).
    expected = {p: 10*math.log10(math.log(1/p)) for p in (1e-2, 1e-3, 1e-4)}
    for point in row['envelope']['ccdf']:
        assert abs(point['papr_db']-expected[point['probability']]) < (.3 if point['probability'] > 1e-4 else .6)


def test_peer_free_known_spurs():
    x = band_noise(1000, 2000, 4)
    t = np.arange(len(x))/R
    spurs = x+10**(-40/20)*np.sqrt(2)*np.sin(2*np.pi*2600*t)+10**(-5/20)*np.sqrt(2)*np.sin(2*np.pi*1400*t)
    row, _ = measure(spurs, R, 0, necessary=1000, centre=1500)
    found = {round(line['frequency_hz']): line for line in row['lines']['strongest']}
    assert set(found) == {1400, 2600}
    total = 1+10**-4+10**-.5
    assert abs(found[2600]['level_dbc']-(-40-10*math.log10(total))) < .5 and not found[2600]['within_necessary']
    assert abs(found[1400]['level_dbc']-(-5-10*math.log10(total))) < .5 and found[1400]['within_necessary']


def test_peer_free_masks():
    points = ((0, 0.), (55, 0.), (120, 25.), (180, 40.), (250, 48.))
    row, _ = measure(tone(1500, 1, ramp=0), R, 0, necessary=1000, points=points, masks=['sm1541-fixed-hf-over-50w'])
    declared = row['masks']['declared']
    assert declared['passed'] is None and declared['boundary_hz'] == 2500 and declared['margin_db'] > 0
    over = row['masks']['sm1541-fixed-hf-over-50w']
    assert over['boundary_hz'] == 200000 and over['passed'] is None and over['covered_hz']['upper'][1] == 24000


def winlink_check(tmp_path, *bursts):
    gap = np.zeros(R//10)
    np.concatenate([gap, *(part for b in bursts for part in (b, gap))]).astype('<f8').tofile(tmp_path/'tx.f64le')
    code = main([str(tmp_path/'tx.f64le'), '--label', 'kit', '--mask', 'winlink-acceptance', '--out', str(tmp_path/'out')])
    [kit] = json.loads((tmp_path/'out'/'emissions.json').read_text())['implementations']
    return code, kit


def test_peer_free_command_line(tmp_path):
    code, kit = winlink_check(tmp_path, tone(1500, 2.5), band_noise(300, 3300, 1), tone(1000, .2))
    assert code == 0 and kit['label'] == 'kit' and kit['bursts_cut'] == 3 and kit['bursts'] == 2
    [short] = kit['too_short']
    assert abs(short['duration_s']-.2) < .01
    [verdict] = kit['verdicts']
    # The screen's split: only the 1 s burst is wider than the ceiling, and it is shorter than 2 s.
    assert verdict['status'] == 'short-bursts-above-ceiling' and verdict['passed'] is None
    assert '**3 bursts cut, 2 measured, 1 too short' in (tmp_path/'out'/'emissions.md').read_text()
    code, kit = winlink_check(tmp_path, band_noise(300, 3300, 2.5))
    assert code == 1 and kit['verdicts'][0]['status'] == 'above-ceiling'
    np.zeros(R).astype('<f8').tofile(tmp_path/'silent.f64le')
    assert main([str(tmp_path/'silent.f64le')]) == 2


def test_peer_free_silence_gate(tmp_path):
    floor = 1e-5*np.random.default_rng(4).standard_normal(R//10)
    np.concatenate((floor, tone(1500, 1), floor, tone(1500, 1), floor)).astype('<f8').tofile(tmp_path/'tx.f64le')
    counts = []
    for extra in ([], ['--silence-db', '-60']):
        main([str(tmp_path/'tx.f64le'), '--out', str(tmp_path/'out'), *extra])
        counts.append(json.loads((tmp_path/'out'/'emissions.json').read_text())['implementations'][0]['bursts_cut'])
    assert counts == [1, 2]


def test_peer_free_winlink_run(tmp_path):
    run = tmp_path/'run'
    run.mkdir()
    (run/'plan.json').write_text(json.dumps(dict(selection=dict(protocol='p', a='one', b='one', bandwidth_hz=2300),
                                                 trials=[dict(trial='t')], clean=[dict(trial='c')])))
    for name, attempt, valid in (('t', '000', False), ('t', '001', True), ('c', '000', True), ('stray', '000', True)):
        evidence = run/'trials'/name/attempt/'evidence'
        evidence.mkdir(parents=True)
        (evidence.parent/'result.json').write_text(json.dumps(dict(valid=valid)))
        for side in 'ab':
            np.concatenate((np.zeros(R//10), tone(1500, .5))).astype('<f8').tofile(evidence/f'tx-{side}.f64le')
    assert main(['--winlink-run', str(run), '--mask', 'sm1541-amateur-hf', '--out', str(tmp_path/'out')]) == 0
    report = json.loads((tmp_path/'out'/'emissions.json').read_text())
    [kit] = report['implementations']
    assert report['options']['necessary_hz'] == 2300 and kit['label'] == 'one' and kit['bursts'] == 4
    assert sorted({Path(r['source']).parts[-4:-2] for r in kit['rows']}) == [('c', '000'), ('t', '001')]
    (run/'plan.json').write_text('{"selection": {}}')
    assert main(['--winlink-run', str(run)]) == 2
    with pytest.raises(SystemExit):
        main([str(tmp_path/'x.f64le'), '--mask', 'sm1541-amateur-hf'])


def test_peer_free_passband_inside_straddling_outside():
    inside, _ = measure(band_noise(800, 2200, 1), R, 0, claim=dict(low_hz=300., high_hz=2700.))
    p = inside['passband']
    assert p['within'] and p['beyond_hz'] == dict(lower=0., upper=0.) and abs(p['centroid_hz']-1500) < 40
    assert 750 < p['occupied_lower_hz'] < p['occupied_upper_hz'] < 2250 and p['below_fraction'] + p['above_fraction'] < .01
    assert p['x_db_26_lower_hz'] <= p['occupied_lower_hz'] + 50 and inside['verdicts'][-1]['status'] == 'pass'
    straddle, _ = measure(band_noise(2000, 3200, 1), R, 0, claim=dict(low_hz=300., high_hz=2700.))
    p = straddle['passband']
    assert not p['within'] and p['beyond_hz']['lower'] == 0 and 450 < p['beyond_hz']['upper'] < 550
    assert .3 < p['above_fraction'] < .5 and straddle['verdicts'][-1]['passed'] is False
    outside, _ = measure(tone(3500, 1), R, 0, claim=dict(low_hz=1250., high_hz=1750.))
    p = outside['passband']
    assert p['above_fraction'] > .99 and abs(p['beyond_hz']['upper'] - 1750) < 10 and abs(p['centroid_hz']-3500) < 5
    below, _ = measure(tone(600, 1), R, 0, claim=dict(low_hz=1250., high_hz=1750.))
    assert abs(below['passband']['beyond_hz']['lower'] - 650) < 10 and below['passband']['below_fraction'] > .99


def test_peer_free_declared_width_alone():
    # Width alone says nothing about where the band sits: an off-centre band within its width passes.
    shifted, _ = measure(band_noise(2000, 3200, 1), R, 0, claim=dict(width_hz=1300.))
    p = shifted['passband']
    assert p['within'] and p['beyond_hz'] is None and p['excess_hz'] == 0
    assert abs((p['low_hz'] + p['high_hz']) / 2 - p['centroid_hz']) < .1 and abs(p['high_hz'] - p['low_hz'] - 1300) < .1
    assert shifted['verdicts'][-1]['limit'] == 'declared-width'
    wide, _ = measure(band_noise(300, 2900, 1), R, 0, claim=dict(width_hz=2300.))
    p = wide['passband']
    assert not p['within'] and 250 < p['excess_hz'] < 350 and wide['verdicts'][-1]['passed'] is False


def sweep_run(tmp_path, bursts):
    """A sweep run with one finished attempt per setting, holding the given transmit audio."""
    run = tmp_path/'run'
    cells = [dict(cell_id=f'c{hz}', bandwidth_hz=hz) for hz in bursts]
    (run/'attempts').mkdir(parents=True)
    (run/'plan.json').write_text(json.dumps(dict(cells=cells)))
    gap = np.zeros(R//10)
    for cell, parts in zip(cells, bursts.values()):
        attempt = run/'attempts'/cell['cell_id']/'0001'
        attempt.mkdir(parents=True)
        np.concatenate([gap, *(q for x in parts for q in (x, gap))]).astype('<f8').tofile(attempt/'tx-a.f64le')
        (attempt/'result.json').write_text('{}')
    return run


def test_peer_free_passband_from_a_sweep_run(tmp_path):
    run = sweep_run(tmp_path, {500: [band_noise(1300, 1700, 1)], 2300: [band_noise(300, 2900, 1)]})
    # An interrupted attempt has no result and may hold a torn write; it is not read.
    torn = run/'attempts'/'c500'/'0002'
    torn.mkdir()
    torn.joinpath('tx-a.f64le').write_bytes(b'\0' * 12)
    out = tmp_path/'out'
    code = main(['--sweep-run', str(run), '--passband-width', '500 Hz=500', '--passband-width', '2300 Hz=2300',
                 '--out', str(out)])
    narrow, wide = json.loads((out/'emissions.json').read_text())['implementations']
    assert code == 1 and (narrow['label'], wide['label']) == ('500 Hz', '2300 Hz') and len(narrow['sources']) == 1
    assert narrow['worst']['passband']['within'] and not wide['worst']['passband']['within']
    assert len(narrow['worst']['passband']['profile']) == 240 and 'profile' not in narrow['bands'][0]
    assert [v['limit'] for v in wide['verdicts']] == ['declared-width'] and wide['verdicts'][0]['failed'] == 1


def test_peer_free_passband_counts_short_bursts(tmp_path):
    # 0.3 s is under the 0.8 s a 10 Hz reference bandwidth needs; its 99% edges still count.
    run = sweep_run(tmp_path, {500: [band_noise(1300, 1700, 1), band_noise(500, 2500, .3)]})
    code = main(['--sweep-run', str(run), '--passband-width', '500 Hz=500', '--out', str(tmp_path/'out')])
    [kit] = json.loads((tmp_path/'out'/'emissions.json').read_text())['implementations']
    assert code == 1 and kit['bursts'] == 1 and len(kit['too_short']) == 1
    long, short = kit['bands']
    assert short['short'] and short['x_db_26_lower_hz'] is None and short['occupied_width_hz'] > 1500
    assert kit['verdicts'][0]['bursts'] == 2 and kit['verdicts'][0]['failed'] == 1 and not kit['worst']['passband']['within']


def test_peer_free_passband_without_a_claim_and_profile_reach(tmp_path):
    run = sweep_run(tmp_path, {500: [tone(5500, 1)]})
    assert main(['--sweep-run', str(run), '--out', str(tmp_path/'out')]) == 0
    [kit] = json.loads((tmp_path/'out'/'emissions.json').read_text())['implementations']
    band = kit['worst']['passband']
    assert kit['verdicts'] == [] and 'claim' not in band and abs(band['centroid_hz'] - 5500) < 5
    assert band['profile'][-1][0] > band['occupied_upper_hz']


@pytest.mark.parametrize('bad', [['--passband-width', '500 Hz=500', '--passband-width', '500 Hz=600'],
                                 ['--passband', '1:2', '--passband-width', '3'], ['--passband-width', 'inf'],
                                 ['--passband-width', '0'], ['--passband-width', 'nan'], ['--passband', '1:inf'],
                                 ['--passband', '9 Hz=1:2']])
def test_peer_free_passband_arguments_refused(tmp_path, bad):
    run = sweep_run(tmp_path, {500: [band_noise(1300, 1700, 1)]})
    with pytest.raises(SystemExit):
        main(['--sweep-run', str(run), *bad])
