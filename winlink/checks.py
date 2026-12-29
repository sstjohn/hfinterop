# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free checks of the Winlink screen."""
import copy
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from winlink import standard as S
from winlink.apps import IntegrityFailure, MailApp, attachment, mail_message
from winlink.requirements import CHECKED, REQUIREMENTS

SEED = '0'*31+'1'
RATE = 48000


def won(seconds, size=120000, deadline=600):
    return S.judge(size, round(seconds*RATE), size, deadline)


def lost(size=120000, deadline=600):
    return S.judge(0, None, size, deadline)


def test_peer_free_targets_are_110_percent_of_the_chart_readings():
    for profile, row in S.REFERENCE.items():
        for snr, reading in row.items():
            assert S.SPEED_TARGETS[profile][snr]*10 == reading*11


def test_peer_free_matrix_sizes():
    assert len(S.matrix('speed')) == 9 and sum(r[2] for r in S.matrix('speed')) == 45
    assert [r[3] for r in S.matrix('weak')] == ['scored', 'scored', 'recorded']
    assert sum(r[2] for r in S.matrix('speed', 'validation')) == 180
    assert sum(r[2] for r in S.matrix('weak', 'validation')) == 45
    assert sum(r[3] == 'sweep' for r in S.matrix('speed', sweep=True)) == 12
    assert sum(r[3] == 'sweep' for r in S.matrix('weak', sweep=True)) == 18


def test_peer_free_the_deadline_sample_counts_and_the_next_does_not():
    limit = 600*RATE
    assert S.judge(120000, limit, 120000, 600)['success']
    late = S.judge(120000, limit+1, 120000, 600)
    assert late == dict(success=False, credited_bytes=0, charged_samples=limit)


def test_peer_free_partial_delivery_earns_nothing_and_is_charged_in_full():
    assert S.judge(119999, 10*RATE, 120000, 600) == dict(success=False, credited_bytes=0, charged_samples=600*RATE)
    with pytest.raises(ValueError):
        S.judge(120001, 10*RATE, 120000, 600)


def test_peer_free_goodput_exactly_at_target_qualifies_and_one_sample_more_does_not():
    total = 600000*60*RATE//24200
    trials = [S.judge(120000, total//5, 120000, 600) for _ in range(4)]
    trials.append(S.judge(120000, total-4*(total//5), 120000, 600))
    point = S.score_point(trials, path='speed', profile='MPP', snr=20, calibrated=True)
    assert point['verdict'] == 'qualifies'
    slow = trials[:4]+[S.judge(120000, total-4*(total//5)+1, 120000, 600)]
    assert S.score_point(slow, path='speed', profile='MPP', snr=20, calibrated=True)['verdict'] == 'below-target'
    exact = [won(1280, 32000, 2400)]*5
    point = S.score_point(exact, path='weak', profile='MPG', snr=0, calibrated=True)
    assert point['goodput_exact'] == [1500, 1] and point['verdict'] == 'qualifies'
    over = exact[:4]+[S.judge(32000, 1280*RATE+1, 32000, 2400)]
    assert S.score_point(over, path='weak', profile='MPG', snr=0, calibrated=True)['verdict'] == 'below-target'


def test_peer_free_speed_screen_needs_five_of_five_however_fast():
    point = S.score_point([won(60)]*4+[lost()], path='speed', profile='MPP', snr=20, calibrated=True)
    assert Fraction(*point['goodput_exact']) == Fraction(240000, 7)
    assert point['met'] == dict(deliveries=False, goodput=True) and point['verdict'] == 'below-target'


def test_peer_free_weak_screen_four_of_five():
    point = S.score_point([won(680, 32000, 2400)]*4+[lost(32000, 2400)], path='weak', profile='MPP', snr=0,
                          calibrated=True)
    assert point['goodput_exact'] == [1500, 1] and point['verdict'] == 'qualifies'
    point = S.score_point([won(681, 32000, 2400)]*4+[lost(32000, 2400)], path='weak', profile='MPP', snr=0,
                          calibrated=True)
    assert point['met'] == dict(deliveries=True, goodput=False) and point['verdict'] == 'below-target'
    point = S.score_point([won(60, 32000, 2400)]*3+[lost(32000, 2400)]*2, path='weak', profile='MPP', snr=0,
                          calibrated=True)
    assert point['met'] == dict(deliveries=False, goodput=False)


def test_peer_free_validation_counts_18_and_19_of_20():
    good = [won(1013, 32000, 2400)]*18+[lost(32000, 2400)]*2
    kw = dict(path='weak', profile='MPG', snr=0, series='validation', calibrated=True)
    assert S.score_point(good, **kw)['verdict'] == 'qualifies'
    assert S.score_point(good[1:18]+[lost(32000, 2400)]*3, **kw)['met']['deliveries'] is False
    kw = dict(path='speed', profile='WGN', snr=30, series='validation', calibrated=True)
    assert S.score_point([won(132)]*19+[lost()], **kw)['verdict'] == 'qualifies'
    assert S.score_point([won(133)]*19+[lost()], **kw)['verdict'] == 'below-target'
    assert S.score_point([won(60)]*18+[lost()]*2, **kw)['met'] == dict(deliveries=False, goodput=True)


def test_peer_free_missing_extra_or_uncalibrated_evidence_is_incomplete():
    kw = dict(path='speed', profile='WGN', snr=30)
    assert S.score_point([won(60)]*4, calibrated=True, **kw)['verdict'] == 'incomplete'
    assert S.score_point([won(60)]*6, calibrated=True, **kw)['verdict'] == 'incomplete'
    for flag in (False, None, 1, 'yes'):
        assert S.score_point([won(60)]*5, calibrated=flag, **kw)['verdict'] == 'incomplete'
    assert S.score_point([], calibrated=True, **kw)['verdict'] == 'incomplete'


def points(speed):
    return [dict(profile=p, snr_db=s, verdict=v) for p, row in speed.items() for s, v in zip((20, 25, 30), row)]


def test_peer_free_a_path_needs_two_of_three_points_in_every_profile():
    q, b, i = 'qualifies', 'below-target', 'incomplete'
    assert S.score_path(points(dict(WGN=(q, q, b), MPG=(b, q, q), MPP=(q, b, q))), path='speed')['verdict'] == 'pass'
    assert S.score_path(points(dict(WGN=(q, q, q), MPG=(q, q, q), MPP=(q, b, b))), path='speed')['verdict'] == 'fail'
    assert S.score_path(points(dict(WGN=(q, q, q), MPG=(q, q, q), MPP=(q, q, i))), path='speed')['verdict'] == 'incomplete'
    assert S.score_path(points(dict(WGN=(q, q), MPG=(q, q), MPP=(q, q))), path='speed')['verdict'] == 'incomplete'
    assert S.score_path(points(dict(WGN=(q, q, q), MPG=(q, q, q), MPP=(q, b, i))), path='speed')['verdict'] == 'incomplete'
    assert S.score_path(points(dict(WGN=(q, q, q), MPG=(b, b, i), MPP=(i, i, i))), path='speed')['verdict'] == 'fail'
    assert S.score_path([], path='speed')['verdict'] == 'incomplete'
    assert S.score_path([], path='weak')['verdict'] == 'incomplete'


def test_peer_free_weak_wgn_is_recorded_and_never_decides():
    point = S.score_point([lost(32000, 2400)]*5, path='weak', profile='WGN', snr=0, calibrated=True)
    assert point['verdict'] == 'recorded' and point['met'] is None
    rows = [dict(profile=p, snr_db=0, verdict='qualifies') for p in ('MPG', 'MPP')]+[point]
    assert S.score_path(rows, path='weak')['verdict'] == 'pass'
    assert S.score_path(rows[:2], path='weak')['verdict'] == 'incomplete'
    assert S.score_path(rows[:2]+[dict(point, verdict='incomplete')], path='weak')['verdict'] == 'incomplete'


def test_peer_free_passband_covers_signal_and_noise():
    from scipy import signal
    from winlink.channel import bench, coefficients, filter_receipt
    f = np.array([150., 240., 300., 1000., 3300., 3360., 3500.])
    _, r = signal.freqz(coefficients().real, worN=f, fs=RATE)
    db = 20*np.log10(abs(r))
    assert abs(db[2:5]).max() < .05 and db[[0, 1, 5, 6]].max() < -60
    assert filter_receipt()['skirt_noise_db'] < .1
    n = 6*RATE
    pair = bench('WGN', 0, seed=SEED, replicate=1, horizon=n)
    heard = np.concatenate([pair.advance(np.zeros(480), np.zeros(480))[1] for _ in range(n//480)])
    f, p = signal.welch(heard, RATE, nperseg=8192)
    outside = (f < 230) | (f > 3370)
    assert p[outside].sum() < 1e-4*p.sum()


def test_peer_free_noise_power_meets_the_dialled_snr_in_3_khz():
    from winlink.calibrate import noise_power
    for snr in (0, 20):
        for level in noise_power(snr, (0., 0.), seed=SEED, index=snr+1, backend='bench'):
            assert abs(10*math.log10(.12**2/level)-snr) < .2


def test_peer_free_channel_does_not_depend_on_block_sizes_and_keeps_the_path_delay():
    from winlink.channel import AcceptanceChannel, channel_spec
    rng = np.random.default_rng(0)
    x = np.zeros(20000)
    x[1000:9000] = .12*rng.standard_normal(8000)

    def run(sizes, **kw):
        c, out, i = AcceptanceChannel(channel_spec(**dict(dict(profile='MPP', snr_db=10, seed=SEED, replicate=0,
                                                              horizon=len(x)), **kw))), [], 0
        while i < len(x):
            n = min(sizes(i), len(x)-i)
            out.append(c.process(x[i:i+n]))
            i += n
        return np.concatenate(out)
    assert np.array_equal(run(lambda i: 480), run(lambda i: 1+i*7 % 480))
    x[:] = 0
    x[100] = 1
    y = run(lambda i: 480, profile='WGN', noise=False)
    assert np.argmax(abs(y)) == 2500


def test_peer_free_directions_and_trials_never_share_a_channel():
    from winlink.channel import bench
    keys = set()
    for replicate in range(3):
        pair = bench('MPG', 20, seed=SEED, replicate=replicate, horizon=480)
        for c in (pair.ab, pair.ba):
            keys |= {c.noise_key, *(k for t in c.taps for k in t.keys.values())}
    assert len(keys) == 3*2*5


def test_peer_free_calibration_corrects_a_quiet_modem_and_refuses_a_noisy_estimate():
    from winlink.calibrate import Calibration

    def calibrate(audio, points, levels=None, workers=1, **kw):
        return Calibration(audio, seed=SEED, **kw).measure(list(dict.fromkeys(p for p, _ in points)), workers).finish(points, levels)
    t = np.arange(3*RATE)/RATE
    tone = np.sqrt(2)*np.cos(2*np.pi*1500*t)
    station = dict(A=.06*tone, B=.12*tone)
    quiet = dict(A=station, B=station)
    result = calibrate(quiet, [('WGN', 20)])
    assert result['trims']['B']['WGN+20'] == {'A->B': 6., 'B->A': 0.} and result['passed'] and not result['by_role']
    for row in result['points'][0]['senders']['A'].values():
        assert abs(row['error_db']) < .2
    data, answers = .12*10**(-.2)*tone, .12*tone
    result = calibrate(dict(A=dict(A=data, B=answers), B=dict(A=answers, B=data)), [('WGN', 20)], workers=2)
    assert result['by_role'] and result['passed']
    assert result['trims'] == dict(A={'WGN+20': {'A->B': 4., 'B->A': 0.}}, B={'WGN+20': {'A->B': 0., 'B->A': 4.}})
    audio = dict(A=dict(A=data, B=answers), B=dict(A=answers, B=data))
    top = 20*math.log10(.12)
    result = calibrate(audio, [('WGN', 20)], {'WGN+20': dict(sends=top-2.5, answers=top)})
    assert result['trims']['A']['WGN+20'] == {'A->B': 2.5, 'B->A': 0.} and result['passed']
    rough = calibrate(quiet, [('MPG', 20)], fades=8, most=8)
    assert not rough['passed']


def test_peer_free_payloads_are_incompressible_and_unique():
    import zlib
    a = attachment(SEED, 'x', 'A', 32000)
    assert len(zlib.compress(a, 9)) >= len(a)
    assert a != attachment(SEED, 'x', 'B', 32000) != attachment(SEED, 'y', 'B', 32000)


def mail_pair(data, **receiver):
    message = mail_message('N0CALL', 'N1CALL', seed=SEED, trial='t', side='A', data=data)
    return (MailApp('A', call='N0CALL', remote='N1CALL', calling=True, outbox=[message]),
            MailApp('B', call='N1CALL', remote='N0CALL', calling=False,
                    expect={message.mid: [hashlib.sha256(data).hexdigest()]}, **receiver))


def exchange(a, b, limit=None):
    to_a, to_b, moved = a.connected(), b.connected(), 0
    to_b, to_a = to_a, to_b
    while (to_a or to_b) and (limit is None or moved < limit):
        part, to_b = (to_b, b'') if limit is None else (to_b[:limit-moved], b'')
        moved += len(part)
        to_a += b.data(part) if part else b''
        part, to_a = to_a, b''
        to_b += a.data(part) if part else b''


def test_peer_free_b2f_hosts_deliver_and_close():
    a, b = mail_pair(attachment(SEED, 't', 'A', 4000))
    exchange(a, b)
    assert b.verified and b.verified_bytes == 4000 and a.done and b.done
    assert [p['status'] for p in a.receipt()['proposals']] == ['sent']


def test_peer_free_b2f_hosts_reject_a_changed_attachment():
    a, b = mail_pair(attachment(SEED, 't', 'A', 4000))
    b.expect = {k: ['0'*64] for k in b.expect}
    with pytest.raises(IntegrityFailure):
        exchange(a, b)


def test_peer_free_bandwidth_cuts_half_a_percent_each_side_and_is_never_narrower_than_the_bench():
    from scipy import signal
    from throughput_admission import burst_measurement
    from winlink.spectrum import Bursts, occupied
    rng = np.random.default_rng(3)
    x = signal.lfilter(*signal.butter(4, [500, 2500], 'band', fs=RATE), rng.standard_normal(30000))
    x *= .12/np.sqrt(np.mean(x*x))
    old = burst_measurement(x)
    lo, hi, width = occupied(x)
    f, power = signal.periodogram(np.pad(x, 480), RATE, 'boxcar', 65536, detrend=False)
    for side in (power[f < lo], power[f > hi]):
        assert .0045 < side.sum()/power.sum() <= .005
    assert old['width_hz'] <= width+RATE/65536 and width < old['width_hz']*1.1
    pieces = Bursts(limit=20000)
    for i in range(0, len(x), 480):
        pieces.add(x[i:i+480])
    receipt = pieces.receipt()
    assert receipt['widest']['width_hz'] == pytest.approx(width, rel=.02) and receipt['bursts'] == 1
    assert receipt['widest']['samples'] == len(x)
    assert receipt['papr_db'] == pytest.approx(20*math.log10(np.max(np.abs(x))/.12))
    bursts, s = Bursts(measure=False), np.zeros(20000)
    s[1000:4000], s[4500:6000], s[9000:9100] = 1, .5, .2
    for i in range(0, len(s), 333):
        bursts.add(s[i:i+333])
    bursts.flush()
    assert [(r['start_sample'], r['samples']) for r in bursts.rows] == [(1000, 5000), (9000, 100)]


@pytest.fixture
def planned(monkeypatch, tmp_path):
    from winlink import plan as P
    from winlink.runner import Store
    descriptor = dict(status='ready', reason=None, surface='test', bandwidths_hz=[2300], source_receipt=dict(),
                      worker=dict(kind='synthetic', clock_contract='staged-sample/1'))
    monkeypatch.setattr(P, 'resolve_modem', lambda protocol, kit: descriptor)

    def make(path='speed', **kw):
        plan = P.build('vara', 'stand-in', 2300, path, root_seed=SEED, **kw)
        return Store.create(tmp_path/f'run{len(list(tmp_path.iterdir()))}', plan), plan
    return make


FLOOR = 1e-4


def heard(snr, keyed_db=0., noise_db=0.):
    """One direction's channel receipt, offset from the calibrated keyed level and noise of the fixture below."""
    signal, noise = FLOOR*10**((snr+.5+keyed_db)/10), FLOOR*10**(noise_db/10)
    return dict(samples=600*RATE, measured=dict(snr_db=10*math.log10(signal/noise), signal_mean_square=signal,
                                               noise_mean_square=noise, headroom_db=10.))


def calibration(plan, *, bad=()):
    points = dict.fromkeys((t['profile'], t['snr_db']) for t in plan['trials'])
    row = lambda p, s: dict(set_db=s, dialled_db=s, measured_db=s+(1.1 if (p, s) in bad else .5), error_db=0., standard_error_db=.2,
                             keyed_level_db=-18.4, signal_mean_square=FLOOR*10**((s+.5)/10), noise_mean_square=FLOOR)
    return dict(plan_sha256=plan['plan_sha256'], by_role=False,
                trims={who: {f'{p}{s:+03d}': {'A->B': 0., 'B->A': 0.} for p, s in points} for who in 'AB'},
                routing=dict(passed=True, rows=[dict(trial=t['trial'], largest_difference=dict(a=0., b=0.),
                                                     keyed_samples=dict(a=9, b=9)) for t in plan['clean']]),
                points=[dict(profile=p, snr_db=s, passed=True,
                             senders={who: {'A->B': row(p, s), 'B->A': row(p, s)} for who in 'AB'})
                        for p, s in points], passed=True)


def put(store, plan, trial, seconds, *, valid=True, detail=None, kind='trials', **fields):
    from interop_sweep import artifact_inventory, exclusive_json
    trial = dict(trial) if 'trim_db' in trial else dict(trial, trim_db=[0., 0.])
    control = store.begin(plan, trial, kind)
    (control/'evidence').mkdir()
    (control/'evidence'/'events.jsonl').write_text('{}\n')
    measured = heard(trial['snr_db'], -.2) if trial['noise'] else dict(measured=dict(snr_db=None, headroom_db=10.))
    exclusive_json(control/'result.json', dict(
        trial=trial, plan_sha256=plan['plan_sha256'], valid=valid, detail=detail, infrastructure='ok' if valid else 'bench-fault',
        outcome='complete' if seconds else 'deadline', elapsed_samples=round(seconds*RATE) if seconds else None,
        completion_seconds=seconds, reached_seconds=12., environment=dict(platform='Fixture-1', python='3.13.0 (fixture)'),
        verified_bytes=trial['payload_bytes'] if seconds else 0, acquisition_seconds=5., teardown=dict(status='closed'),
        channels={'A->B': measured, 'B->A': measured}, clipped=[],
        transmit={s: dict(level_db=-18.4, widest=dict(width_hz=2300., lower_hz=350., upper_hz=2650., samples=96000)) for s in 'AB'},
        artifacts=artifact_inventory(control/'evidence')) | fields)
    store.finished(control)
    return control


def bench_ready(store, plan, cal=None):
    from interop_kit import sha256
    from interop_sweep import exclusive_json
    for trial in plan['clean']:
        put(store, plan, trial, 30)
    exclusive_json(store.root/'calibration.json', cal or calibration(plan))
    store.log(event='calibrated', sha256=sha256(store.root/'calibration.json'))


def test_peer_free_plan_alternates_senders_and_gives_every_trial_its_own_seed(planned):
    _, plan = planned()
    rows = plan['trials']
    assert len(rows) == 45 and len({r['replicate'] for r in rows}) == 45 and len({r['payload_sha256'] for r in rows}) == 45
    assert [r['sender'] for r in rows[:5]] == list('ABABA')
    assert {r['deadline_seconds'] for r in rows} == {600} and {r['payload_bytes'] for r in rows} == {120000}
    _, one = planned(only=['MPG:20'])
    assert one['trials'] == [r for r in rows if (r['profile'], r['snr_db']) == ('MPG', 20)] and len(one['cells']) == 9
    with pytest.raises(ValueError):
        planned(only=['MPG:0'])


def test_peer_free_no_module_left_out_of_the_plan_hash_runs_in_a_trial():
    import subprocess
    from winlink.plan import HERE, READERS, harness_identity
    code = ('import pathlib, sys; root = pathlib.Path(sys.argv[1]); sys.path.insert(0, str(root)); '
            'import winlink.trial, winlink.session, winlink.channel, winlink.ionos, winlink.runner, winlink.calibrate, '
            'winlink.stations, winlink.apps, throughput_runner, sweep_backends, interop_sweep; '
            'print(*sorted(pathlib.Path(m.__file__).resolve().relative_to(root).as_posix() for m in list(sys.modules.values()) '
            'if getattr(m, "__file__", None) and pathlib.Path(m.__file__).resolve().is_relative_to(root)))')
    loaded = subprocess.run([sys.executable, '-c', code, str(HERE.parent)], capture_output=True, text=True,
                            check=True).stdout.split()
    assert 'winlink/session.py' in loaded and 'throughput_cpu.py' in loaded
    assert not {f'winlink/{n}' for n in READERS} & set(loaded)
    assert set(loaded)-{'winlink/__init__.py'} <= set(harness_identity())


def test_peer_free_one_drive_setting_adds_a_pilot_per_cell():
    from winlink.plan import clean_rows, pilot_rows, trial_rows
    from winlink.stations import fixed_drive
    assert fixed_drive(dict(calibration=dict(policy='fixed-tx-peak-019/1')))
    assert not fixed_drive(dict(calibration=dict(policy='per-frame-rms-012/1'))) and not fixed_drive({})
    trials = trial_rows(SEED, 'speed', 'screen')
    pilots = pilot_rows(SEED, trials)
    assert len(pilots) == 9 and pilots[0]['trial'] == 'pilot-WGN+20'
    assert not {p['replicate'] for p in pilots} & {t['replicate'] for t in trials}
    assert not {p['payload_sha256'] for p in pilots} & {t['payload_sha256'] for t in trials}
    assert [(r['payload_bytes'], r['deadline_seconds']) for r in clean_rows(SEED)] == [(4096, 600)]*2


def test_peer_free_bandwidth_verdict_separates_short_answers_from_steady_bursts(planned):
    from winlink.report import build
    burst = lambda width, seconds: dict(width_hz=float(width), lower_hz=300., upper_hz=300.+width, samples=round(seconds*RATE))
    for short, steady, verdict in ((2380, 2350, 'within-ceiling'), (2418, 2350, 'short-bursts-above-ceiling'),
                                   (2418, 2410, 'above-ceiling'), (2418, None, 'above-ceiling')):
        store, plan = planned(only=['WGN:20'])
        put(store, plan, plan['trials'][0], 100, transmit=dict(A=dict(
            level_db=-18.4, widest=burst(short, .4), widest_steady=burst(steady, 9) if steady else None)))
        assert build(store)['occupied_bandwidth']['verdict'] == verdict


def test_peer_free_a_torn_ledger_line_is_dropped_and_the_run_goes_on(planned):
    store, plan = planned()
    store.log(event='started', kind='trials', trial='WGN+20-01', attempt='000')
    path = store.root/'ledger.jsonl'
    whole = path.read_bytes()
    with path.open('ab') as stream:
        stream.write(b'{"event": "fini')
    assert [r['attempt'] for r in store.ledger()] == ['000'] and path.read_bytes() == whole
    store.log(event='started', kind='trials', trial='WGN+20-01', attempt='001')
    assert [r['attempt'] for r in store.ledger()] == ['000', '001']


def test_peer_free_ionos_clone_follows_the_pin(tmp_path):
    import subprocess
    from winlink.ionos import checkout

    def git(*args, cwd=tmp_path/'up'):
        return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args], cwd=cwd, check=True,
                              capture_output=True, text=True).stdout.strip()
    (tmp_path/'up').mkdir()
    git('init', '-q')
    commits = []
    for text in 'ab':
        (tmp_path/'up'/'f').write_text(text)
        git('add', 'f')
        git('commit', '-qm', text)
        commits.append(git('rev-parse', 'HEAD'))
    root = tmp_path/'clone'
    head = lambda: git('rev-parse', 'HEAD', cwd=root)
    checkout(dict(repository=str(tmp_path/'up'), commit=commits[0]), root)
    assert head() == commits[0]
    (root/'f').write_text('edited')
    checkout(dict(repository=str(tmp_path/'up'), commit=commits[1]), root)
    assert head() == commits[1] and (root/'f').read_text() == 'b'
    # Git writes its objects read-only, which Windows will not delete.
    shutil.rmtree(root/'.git', onexc=lambda remove, path, _: (Path(path).chmod(0o700), remove(path)))
    checkout(dict(repository=str(tmp_path/'up'), commit=commits[0]), root)
    assert head() == commits[0] and (root/'f').read_text() == 'a'


def test_peer_free_changed_plan_is_refused(planned):
    from winlink.plan import verify
    _, plan = planned()
    changed = copy.deepcopy(plan)
    changed['trials'][0]['deadline_seconds'] = 601
    with pytest.raises(ValueError, match='changed'):
        verify(changed)


def test_peer_free_plan_with_other_filter_coefficients_is_refused(planned):
    from interop_sweep import digest
    from winlink.plan import verify
    _, plan = planned()
    other = {k: v for k, v in copy.deepcopy(plan).items() if k != 'plan_sha256'}
    other['channel']['filter']['coefficient_sha256'] = '0'*64
    with pytest.raises(ValueError, match='channel changed'):
        verify(other | dict(plan_sha256=digest(other)))


def finish(store, plan, seconds, cal=None):
    bench_ready(store, plan, cal)
    for trial in plan['trials']:
        put(store, plan, trial, seconds(trial))


def rewrite(path, change):
    value = json.loads(path.read_text())
    change(value)
    path.write_text(json.dumps(value))


def test_peer_free_record_passes_only_on_complete_evidence(planned):
    from winlink.report import build, write
    store, plan = planned()
    finish(store, plan, lambda t: 100)
    base, record = write(store)
    assert record['verdict'] == 'pass'
    text = (base/'SCREENING-RECORD.md').read_text()
    assert 'validation on a hardware IONOS bench' in text and 'A Winlink Express peer-to-peer session log' in text
    path, _ = store.selected('WGN+20-01')
    (path/'evidence'/'events.jsonl').write_text('{"edited": 1}\n')
    again = build(store)
    point = next(p for p in again['score']['points'] if (p['profile'], p['snr_db']) == ('WGN', 20))
    assert point['verdict'] == 'incomplete' and again['trials'][0]['status'] == 'rejected'
    assert again['verdict'] == 'incomplete'


def test_peer_free_supplementary_statistics_sit_beside_an_unchanged_verdict(planned, monkeypatch):
    import winlink.report as R
    store, plan = planned(sweep=True)
    base = dict(WGN=0, MPG=5, MPP=10)
    finish(store, plan, lambda t: 100 if t['snr_db'] > base[t['profile']]+4*(t['number']-3) else None)
    out, record = R.write(store)
    extra = record['supplementary']
    assert record['verdict'] == 'pass' and extra['scope'].startswith('supplementary')
    assert len(extra['points']) == 9
    assert extra['points'][0]['lower_bound'] == pytest.approx(.05**.2)
    assert extra['points'][0]['simultaneous_lower_bound'] == pytest.approx((.05/9)**.2)
    assert {name: fit['status'] for name, fit in extra['thresholds'].items()} == dict.fromkeys(base, 'fitted')
    for name, fit in extra['thresholds'].items():
        half = fit['estimates'][0]
        assert fit['clusters'] == 0 and half['interval_db'][0] < half['snr_db'] < half['interval_db'][1]
        assert abs(half['snr_db']-base[name]) < 4
    text = (out/'SCREENING-RECORD.md').read_text()
    assert '## Supplementary statistics' in text and 'Not part of the standard' in text
    assert extra['family'] == 9 and all(q['verdict'] == 'qualifies' for q in extra['points'])
    def broken(*args):
        raise FloatingPointError('fixture')
    monkeypatch.setattr(R, 'threshold', broken)
    out, failed = R.write(store)
    assert failed['score'] == record['score'] and failed['verdict'] == record['verdict']
    assert failed['supplementary']['error'] == 'FloatingPointError: fixture'
    assert 'Not computed: FloatingPointError: fixture.' in (out/'SCREENING-RECORD.md').read_text()
    monkeypatch.setattr(R, 'supplementary', lambda *args: dict(points=[], thresholds={}))
    plain = R.build(store)
    assert plain['score'] == record['score'] and plain['verdict'] == record['verdict']
    assert '## Supplementary statistics' not in R.markdown(plain, store.plan(check=False))


def test_peer_free_a_loss_cannot_be_edited_or_deleted_away(planned):
    from winlink.report import build
    store, plan = planned()
    lose = {'MPP+20-01', 'MPP+25-01'}
    finish(store, plan, lambda t: None if t['trial'] in lose else 100)
    assert build(store)['verdict'] == 'fail'
    first, _ = store.selected('MPP+20-01')
    rewrite(first/'result.json', lambda r: r.update(verified_bytes=120000, elapsed_samples=100*RATE, outcome='complete'))
    second, _ = store.selected('MPP+25-01')
    (second/'result.json').unlink()
    record = build(store)
    assert record['verdict'] == 'incomplete'
    why = {r['trial']: r.get('problem') for r in record['trials'] if r['trial'] in lose}
    assert why == {'MPP+20-01': 'a result was changed', 'MPP+25-01': 'a result was removed'}
    put(store, plan, next(t for t in plan['trials'] if t['trial'] == 'MPP+25-01'), 60)
    assert build(store)['verdict'] == 'incomplete'


def test_peer_free_a_result_the_ledger_missed_is_entered_as_it_stands(planned):
    store, plan = planned(only=['WGN:30'])
    control = put(store, plan, plan['trials'][0], None)
    ledger = store.root/'ledger.jsonl'
    ledger.write_text(''.join(x+'\n' for x in ledger.read_text().splitlines() if 'finished' not in x))
    assert store.audit('WGN+30-01') == 'a result is missing from the ledger'
    store.adopt()
    assert store.audit('WGN+30-01') is None and store.selected('WGN+30-01')[0] == control


def test_peer_free_calibration_is_judged_on_its_measurements(planned):
    from winlink.report import build
    store, plan = planned()
    finish(store, plan, lambda t: 100, calibration(plan, bad={('MPP', 20)}))
    record = build(store)
    assert record['verdict'] == 'incomplete' and record['score']['path']['profiles']['MPP']['open_points'] == 1
    rewrite(store.root/'calibration.json', lambda c: c['points'][6]['senders']['A']['A->B'].update(measured_db=20.))
    assert build(store)['bench_problem'] == 'the calibration was changed or replaced'
    (store.root/'calibration.json').unlink()
    assert build(store)['verdict'] == 'incomplete'


def test_peer_free_no_clean_transfer_no_score(planned):
    import shutil
    from winlink.report import build
    store, plan = planned()
    finish(store, plan, lambda t: 100)
    shutil.rmtree(store.root/'trials/clean-B')
    record = build(store)
    assert record['verdict'] == 'incomplete' and 'clean-B' in record['bench_problem']
    assert record['supplementary']['points'] == [] and record['supplementary']['thresholds'] == {}


def test_peer_free_white_noise_trials_must_sit_on_the_set_level(planned):
    from winlink.report import build
    store, plan = planned(only=['WGN:20', 'MPP:20'])
    bench_ready(store, plan)
    off = {'A->B': heard(20, -1.6), 'B->A': heard(20, -.5)}
    for trial in plan['trials']:
        put(store, plan, trial, 100, channels=off)
    status = {r['trial']: r['status'] for r in build(store)['trials']}
    assert status['WGN+20-01'] == 'rejected' and status['MPP+20-01'] == 'scored'


def test_peer_free_a_station_keyed_off_its_calibrated_level_is_refused_named_and_not_run_again(planned, monkeypatch):
    from winlink import runner
    from winlink.report import build, markdown
    store, plan = planned(only=['WGN:30'])
    bench_ready(store, plan)
    first, *rest = plan['trials']
    put(store, plan, first, None, channels={'A->B': heard(30), 'B->A': heard(30, -2.)})
    for trial in rest:
        put(store, plan, trial, 60)
    started = []
    monkeypatch.setattr(runner, 'execute', lambda store, plan, todo, **kw: started.extend(todo))
    runner.run(store, plan, report=lambda text: None)
    assert not started and len(store.attempts('WGN+30-01')) == 1
    record = build(store)
    refused = record['trials'][0]
    assert refused['status'] == 'rejected' and refused['problem'] == 'receive SNR was 28.5 dB B->A'
    cut = refused['snr_attribution']['B->A']
    assert (cut['station'], cut['cause']) == ('B', 'station')
    assert cut['keyed_offset_db'] == pytest.approx(-2.) and cut['noise_offset_db'] == pytest.approx(0., abs=1e-12)
    assert cut['keyed_offset_db']-cut['noise_offset_db']+cut['calibration_error_db'] == pytest.approx(28.5-30)
    assert set(refused['snr_attribution']) == {'B->A'} and .05 < cut['noise_tolerance_db'] < .25
    text = markdown(record, plan)
    assert ('- WGN+30-01, B->A: 28.5 dB measured against +30 dB set. Station B keyed -2.00 dB from its calibrated '
            "level; noise was +0.00 dB from calibration (tolerance 0.15 dB); calibration read +0.50 dB. "
            "The station's keyed level accounts for the miss.") in text


def test_peer_free_noise_off_its_calibrated_power_is_recorded_as_a_bench_fault(planned):
    from winlink.report import build
    store, plan = planned(only=['WGN:30'])
    bench_ready(store, plan)
    put(store, plan, plan['trials'][0], 60, channels={'A->B': heard(30, 0., 2.), 'B->A': heard(30)})
    cut = build(store)['trials'][0]['snr_attribution']['A->B']
    assert cut['cause'] == 'noise' and cut['noise_offset_db'] == pytest.approx(2.) and cut['keyed_offset_db'] == pytest.approx(0.)


def test_peer_free_a_cell_sent_at_another_power_is_not_calibrated(planned):
    from winlink.report import build
    store, plan = planned(only=['MPP:20', 'MPP:25'])
    bench_ready(store, plan)
    wide = dict(width_hz=2300., lower_hz=350., upper_hz=2650., samples=96000)
    for trial in plan['trials']:
        louder = 1. if trial['snr_db'] == 20 else .3
        put(store, plan, trial, 100, transmit={s: dict(level_db=-18.4+louder, widest=wide) for s in 'AB'})
    points = {p['snr_db']: p for p in build(store)['score']['points'] if p['profile'] == 'MPP'}
    assert points[20]['verdict'] == 'incomplete' and points[20]['snr_error_db'] == pytest.approx(1.5)
    assert points[25]['verdict'] == 'qualifies' and points[25]['snr_error_db'] == pytest.approx(.8)


def test_peer_free_clipping_is_refused_and_not_run_again(planned):
    from winlink.report import build
    store, plan = planned(only=['WGN:30'])
    bench_ready(store, plan)
    put(store, plan, plan['trials'][0], 60, clipped=['A->B'])
    assert store.selected('WGN+30-01')[1] is not None
    assert build(store)['trials'][0]['problem'] == 'the bench clipped A->B'


def test_peer_free_other_scoring_rules_refuse_an_old_run(planned, monkeypatch):
    from winlink import report
    store, _ = planned()
    monkeypatch.setattr(report, 'sha256', lambda path: '0'*64)
    with pytest.raises(ValueError, match='scoring rules changed'):
        report.build(store)


def test_peer_free_bench_faults_are_listed_and_do_not_replace_a_loss(planned):
    from winlink.report import build, markdown
    store, plan = planned(only=['WGN:30'])
    bench_ready(store, plan)
    first = plan['trials'][0]
    put(store, plan, first, None, valid=False, detail='recording: no space')
    put(store, plan, first, None)
    put(store, plan, first, 60)
    for trial in plan['trials'][1:]:
        put(store, plan, trial, 60)
    record = build(store)
    point = next(p for p in record['score']['points'] if (p['profile'], p['snr_db']) == ('WGN', 30))
    assert point['deliveries'] == 4 and point['verdict'] == 'below-target'
    assert [a['valid'] for a in record['trials'][0]['attempts']] == [False, True, True]
    text = markdown(record, plan)
    assert 'recording: no space (after 12 s)' in text and 'limited to WGN:30' in text
    assert '- System: Fixture-1, Python 3.13.0\n' in text
    for t in record['trials']:
        t.pop('environment', None)
    assert '- System: no trial has run\n' in markdown(record, plan)
    legacy = dict(plan, platform=dict(system='Fixture-0', machine='arm64', python='3.13.0'))
    assert '- System: Fixture-0, Python 3.13.0\n' in markdown(record, legacy)
    assert record['verdict'] == 'incomplete'


class StandInSession:
    facts_reason, call_error, close_error = 'deadline', None, None

    def __init__(self, cell, bench, directory, **kw):
        self.now, self.feeders = 0, {}
        self.facts = None

    def advance(self, until):
        self.now = until

    def call(self, sender, apps, *, deadline):
        if self.call_error:
            raise self.call_error
        self.now += deadline
        return dict(call_sample=RATE, reason=self.facts_reason, detail='why', verified_samples=dict(A=None, B=None),
                    connected_samples=dict(A=None, B=None))

    def hang_up(self, side):
        if self.close_error:
            raise self.close_error
        return dict(status='closed', clean=True)

    def close(self):
        pass

    def receipt(self):
        return dict(channels={d: dict(linear_valid=False) for d in ('A->B', 'B->A')}, workers=dict(A=dict(ok=False)))


@pytest.mark.parametrize('change, valid, infrastructure', [
    (dict(), True, 'ok'),
    (dict(facts_reason='station-fault'), True, 'ok'),
    (dict(close_error=KeyboardInterrupt()), True, 'ok'),
    (dict(close_error=EOFError('gone')), True, 'ok'),
    (dict(call_error=KeyboardInterrupt()), False, 'cancelled'),
    (dict(call_error='bench'), False, 'bench-fault'),
])
def test_peer_free_an_outcome_is_final_and_a_bench_fault_is_not_one(planned, monkeypatch, tmp_path, change, valid, infrastructure):
    import sweep_backends
    from interop_channel import environment
    from winlink import session, trial
    _, plan = planned()
    if change.get('call_error') == 'bench':
        change = dict(call_error=session.HarnessFault('no space'))
    monkeypatch.setattr(session, 'Session', type('Changed', (StandInSession,), change))
    monkeypatch.setattr(sweep_backends, 'revalidate', lambda cell: None)
    out = tmp_path/'evidence'
    out.mkdir()
    row = trial.run(plan, dict(plan['trials'][0], trim_db=[0., 0.]), out)
    assert (row['valid'], row['infrastructure']) == (valid, infrastructure)
    # The host is evidence of the run, not part of what was planned.
    assert 'platform' not in plan and row['environment'] == environment()
    assert not row['valid'] or row['verified_bytes'] == 0 and row['elapsed_samples'] is None


@pytest.mark.parametrize('clipped', [False, True])
def test_peer_free_a_clipped_call_keeps_no_delivery_diagnosis(planned, monkeypatch, tmp_path, clipped):
    import sweep_backends
    from types import SimpleNamespace
    from winlink import integration, session, trial
    diagnosis = {'A->B': dict(category='complete')}
    channels = {'A->B': dict(linear_valid=not clipped), 'B->A': dict(linear_valid=True)}

    class Diagnosed(StandInSession):
        def call(self, sender, apps, *, deadline):
            return dict(super().call(sender, apps, deadline=deadline), delivery_diagnosis=dict(diagnosis))

        def receipt(self):
            return dict(super().receipt(), channels=channels)
    monkeypatch.setattr(session, 'Session', Diagnosed)
    monkeypatch.setattr(sweep_backends, 'revalidate', lambda cell: None)
    _, plan = planned()
    (tmp_path/'trial').mkdir()
    row = trial.run(plan, dict(plan['trials'][0], trim_db=[0., 0.]), tmp_path/'trial')
    assert row['infrastructure'] == 'ok' and row['clipped'] == (['A->B'] if clipped else [])
    assert row['call']['delivery_diagnosis'] == (None if clipped else diagnosis)

    class Bench:
        def __init__(self, plan, name, directory):
            self.session = SimpleNamespace(facts={}, now=0, close=lambda: None, receipt=lambda: dict(channels=channels))
    monkeypatch.setattr(integration, 'Bench', Bench)
    monkeypatch.setattr(integration, 'mail', lambda b: [dict(scenario='mail', requirement='-', verdict='pass', detail='',
                                                             facts=dict(call=dict(delivery_diagnosis=dict(diagnosis))))])
    (tmp_path/'integration').mkdir()
    row = integration.scenario(plan, 'mail', tmp_path/'integration')
    assert row['infrastructure'] == ('bench-fault' if clipped else 'ok')
    assert row['checks'][0]['facts']['call']['delivery_diagnosis'] == (None if clipped else diagnosis)


def test_peer_free_host_trouble_is_told_from_a_stopped_station():
    from winlink.session import host_trouble
    assert host_trouble(OSError(28, 'no space')) and host_trouble(MemoryError())
    assert not any(map(host_trouble, (EOFError(), BrokenPipeError(), ValueError(), RuntimeError(), TimeoutError())))


def test_peer_free_a_station_that_stops_answering_is_charged(monkeypatch):
    from types import SimpleNamespace
    from winlink import session

    def hung(*args):
        raise TimeoutError('adapter IPC watchdog')
    monkeypatch.setattr(session, 'feeder', lambda *args: None)
    fake = SimpleNamespace(now=0, cell={}, emit=None, ends={s: SimpleNamespace(got=[]) for s in 'AB'},
                           clock=SimpleNamespace(finished=False), command=hung, killed=lambda: '',
                           note=lambda *args, **kw: None, link_mode=None)
    facts = session.Session.call(fake, 'A', {}, deadline=1)
    assert facts['reason'] == 'station-fault' and 'adapter IPC watchdog' in facts['detail']
    assert facts['delivery_diagnosis'] == {}


@pytest.mark.parametrize('link, seconds, expected', [
    ('moving', 1, dict(category='incomplete-open', delivered_prefix_bytes=9900, last_progress_sample=48000,
                       quiet_seconds_at_end=0., longest_earlier_gap_seconds=.01)),
    ('stalled', 31, dict(category='incomplete-open', delivered_prefix_bytes=100, last_progress_sample=960,
                         quiet_seconds_at_end=30.98, longest_earlier_gap_seconds=None)),
    ('dropped', 31, dict(category='truncated-then-closed', delivered_prefix_bytes=100, last_progress_sample=960,
                         quiet_seconds_at_end=.01, longest_earlier_gap_seconds=None)),
    ('flipped', 1, dict(category='corrupted', first_difference_offset=50, delivered_bytes=100)),
    ('burst', 1, dict(category='incomplete-open', delivered_prefix_bytes=70000, last_progress_sample=960,
                      quiet_seconds_at_end=.98, longest_earlier_gap_seconds=None)),
])
def test_peer_free_a_call_diagnoses_each_direction_from_its_link_bytes(monkeypatch, link, seconds, expected):
    import io
    from types import SimpleNamespace
    from winlink import session
    from winlink.session import Session
    message = attachment(SEED, 't', 'A', 80000)

    class Feeder:
        """Host flow control that takes every queued byte at once."""
        def __init__(self, stream):
            self.stream, self.unaccepted, self.reserved_bytes, self.queued_bytes = stream, b'', 0, 0

        @property
        def offered(self):
            return self.stream.size

    class Link:
        """Stands in for the sample clock and both stations: moves A's B2F bytes to B as `link` says."""
        finished, quantum, now, moved = False, 480, 0, 0

        def command(self, side, line, at):
            if line == 'CONNECT':
                for end in ends.values():
                    end.connected_sample = at

        def finish(self):
            pass

        def step(self, limit):
            self.now = min(limit, self.now+480)
            sent = call.streams['A'].data
            count = 100 if link == 'moving' else (70000 if link == 'burst' else 100) if self.now == 960 else 0
            blob = bytearray(sent[self.moved:self.moved+count])
            if link == 'flipped' and blob:
                blob[50] ^= 1
            if link == 'dropped' and self.now == 1440:
                ends['B'].disconnected_sample = self.now
            ends['B'].got.extend(blob)
            self.moved += len(blob)
            Session.check(call)

    monkeypatch.setattr(session, 'feeder', lambda cell, stream, end, emit, bound: Feeder(stream))
    ends = {s: SimpleNamespace(got=bytearray()) for s in 'AB'}
    call = Session.__new__(Session)
    call.__dict__.update(cell={}, ends=ends, clock=Link(), link_mode=None, pactor=False, journal=io.StringIO(),
                         stray=dict(A=0, B=0), dropped=dict(A=None, B=None), phase='initialization')
    apps = dict(A=SimpleNamespace(connected=lambda: message, data=lambda blob: b'', verified=False, done=False, awaiting=True),
                B=SimpleNamespace(connected=lambda: b'', data=lambda blob: b'', verified=False, done=False, awaiting=True))
    facts = Session.call(call, 'A', apps, deadline=seconds*RATE)
    assert facts['reason'] == dict(dropped='link-lost', flipped='deadline').get(link, 'deadline')
    assert facts['delivery_diagnosis'] == {'A->B': expected}


@pytest.mark.skipif(sys.platform == 'win32', reason='raises POSIX signals in the station; Windows has exit codes only')
def test_peer_free_a_station_killed_from_outside_is_a_bench_fault_and_a_crash_is_not():
    # SIGUSR1 stands in for a crash: a real SIGSEGV makes macOS file a crash report.
    import signal
    import subprocess
    from types import SimpleNamespace
    from winlink.session import Session
    for number, killed in ((signal.SIGKILL, 'A'), (signal.SIGTERM, 'A'), (signal.SIGUSR1, ''), (None, '')):
        child = [sys.executable, '-c', f'import os; os.kill(os.getpid(), {int(number)})' if number else 'raise SystemExit(1)']
        ends = dict(A=SimpleNamespace(process=subprocess.Popen(child)),
                    B=SimpleNamespace(native=SimpleNamespace(process=SimpleNamespace(p=subprocess.Popen([sys.executable, '-c', ''])))))
        session = SimpleNamespace(ends=ends)
        assert Session.killed(session) == killed
        if number == signal.SIGTERM:
            ends['A'].process.wait()
            assert Session.killed(session) == ''


def test_peer_free_a_stopped_command_is_never_a_loss(monkeypatch):
    import signal
    from types import SimpleNamespace
    from winlink import session
    before = signal.getsignal(signal.SIGTERM)

    def gone(*args):
        try:
            signal.raise_signal(signal.SIGTERM)
        except KeyboardInterrupt:
            pass
        raise EOFError('adapter ended inside response')
    monkeypatch.setattr(session, 'feeder', lambda *args: None)
    fake = SimpleNamespace(now=0, cell={}, emit=None, ends={s: SimpleNamespace(got=[]) for s in 'AB'},
                           clock=SimpleNamespace(finished=False), command=gone, killed=lambda: '', link_mode=None)
    try:
        with session.stoppable(), pytest.raises(KeyboardInterrupt):
            session.Session.call(fake, 'A', {}, deadline=1)
        assert signal.getsignal(signal.SIGTERM) == before
    finally:
        session.STOPPED.clear()


class StandInStation:
    def __init__(self, directory, *, keys_at=None, gives_up=None, told=False):
        from types import SimpleNamespace
        self.now, self.keys_at, self.gives_up = 0, keys_at, gives_up
        self.directory = directory
        (directory/'events.jsonl').write_text(json.dumps(dict(endpoint='A', sample=1, event='EVENT ["modem_busy", [true], []]'))+'\n'
                                              if told else '')
        self.journal = SimpleNamespace(flush=lambda: None)
        self.burst = SimpleNamespace(last_active=None, start=None, rows=[], flush=lambda: None)
        self.bursts = dict(A=self.burst)

    def advance(self, until):
        self.now = until

    def step(self, limit):
        self.now += 480
        if self.keys_at is not None and self.now >= self.ordered+self.keys_at*RATE and self.burst.last_active is None:
            self.burst.last_active = self.burst.start = self.now
            self.burst.rows = [dict(start_sample=self.now)]

    def call(self, caller, apps, *, deadline, stop):
        self.ordered = self.now
        while not stop():
            if self.gives_up is not None and self.now >= self.ordered+self.gives_up*RATE:
                return dict(reason='connect-failed')
            self.step(None)
        return dict(reason='stopped')


@pytest.mark.parametrize('station, quiet, verdict', [
    (dict(keys_at=31), 1., 'pass'),
    (dict(keys_at=0), 1., 'fail'),
    (dict(keys_at=0, told=True), 1., 'not-shown'),
    (dict(keys_at=35, gives_up=2), 1., 'not-shown'),
    (dict(), 1., 'not-shown'),
    (dict(keys_at=31), 20., 'not-shown'),
    (dict(keys_at=31), None, 'not-shown'),
])
def test_peer_free_busy_check_needs_a_held_call_that_then_goes(tmp_path, station, quiet, verdict):
    from types import SimpleNamespace
    from winlink.integration import busy
    bench = SimpleNamespace(session=StandInStation(tmp_path, **station), pair=SimpleNamespace(overlay={}), apps=lambda who: {})
    assert [c['verdict'] for c in busy(bench, np.zeros(480), quiet)] == [verdict]


def test_peer_free_a_station_that_stops_fails_the_check_it_was_in():
    from winlink import integration as I
    for name in I.SCENARIOS:
        row = dict(checks=[I.check(name, 'x', 'pass', 'so far'), I.check(name, 'y', 'fail', 'before that')])
        I.stopped(row, name, 'EOFError: gone', 48000)
        assert row['valid'] and [c['verdict'] for c in row['checks']] == ['fail', 'fail']
        assert 'EOFError: gone' in row['checks'][-1]['detail']


def test_peer_free_stale_integration_results_are_not_shown(planned):
    from winlink import integration as I
    store, plan = planned()
    row = dict(checks=[I.check('mail', 'mail-exchange', 'pass', 'fine')], code_sha256=I.code())
    scenario = dict(trial='mail', scenario='mail', snr_db=20, noise=True, payload_bytes=1, profile='WGN')
    control = put(store, plan, scenario, 1, kind='integration', **row)
    assert [c['verdict'] for c in I.collect(store, plan)] == ['pass']
    rewrite(control/'result.json', lambda r: r.update(code_sha256='0'))
    assert [c['verdict'] for c in I.collect(store, plan)] == ['not-shown']
    store, plan = planned()
    put(store, plan, scenario, 1, kind='integration', **(row | dict(code_sha256='0')))
    assert [c['verdict'] for c in I.collect(store, plan)] == ['not-shown'] and I.current(store, 'mail')[1] is None
    put(store, plan, scenario, 1, kind='integration', **(row | dict(checks=[I.check('mail', 'mail-exchange', 'fail', 'no')])))
    put(store, plan, scenario, 1, kind='integration', **row)
    assert [c['verdict'] for c in I.collect(store, plan)] == ['fail']


@pytest.mark.parametrize('line, busy', [
    ('EVENT ["modem_busy", [true], []]', True), ('EVENT ["modem_busy", [false], []]', False),
    ('CMD BUSY TRUE', True), ('BUSY ON', True), ('BUSY OFF', False), ('CMD BUSYDET 5', None), ('PTT ON', None)])
def test_peer_free_busy_reports_are_read_from_each_kind_of_host(tmp_path, line, busy):
    from winlink.integration import reported_busy
    rows = [dict(endpoint='B', sample=5, event='BUSY ON'), dict(endpoint='A', sample=10, event=line),
            dict(endpoint='A', sample=99, event='BUSY ON')]
    (tmp_path/'events.jsonl').write_text('\n'.join(map(json.dumps, rows)))
    assert reported_busy(tmp_path, 50) is busy


def test_peer_free_every_requirement_has_one_owner():
    assert len({r['id'] for r in REQUIREMENTS}) == len(REQUIREMENTS)
    for r in REQUIREMENTS:
        assert (r['coverage'] == CHECKED) == (r['evidence_needed'] is None), r['id']


def test_peer_free_stations_are_offered_more_than_the_throughput_bench_gives():
    from throughput_workload import Feeder, Payload
    from winlink.stations import QUEUE, feeder

    class Station:
        def __init__(self):
            self.pending = self.arq = 0

        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending, native_arq=self.arq,
                        native_free=65536-self.pending-self.arq)

        def offer(self, blob, offset, at):
            self.pending += len(blob)
            return dict(host_ack_sample=at, accepted=len(blob), admission_sample=at)
    station = Station()
    f = feeder(dict(protocol='vara'), Payload('A', 120000), station, lambda e: None, 65536)
    f.stage(480, deadline=10**9)
    assert station.pending == f.offered == QUEUE == 49152
    station.pending, station.arq = QUEUE-16000, 16000
    f.stage(960, deadline=10**9)
    assert station.pending == QUEUE and f.receipt()['high_watermark'] == QUEUE
    station = Station()
    Feeder(Payload('A', 120000), station, lambda e: None, native_bound=65536).stage(480, deadline=10**9)
    assert station.pending == 16384


def test_peer_free_window_feeder_keeps_a_bounded_unconfirmed_queue():
    from types import SimpleNamespace
    from winlink.apps import Outgoing
    from winlink.stations import WINDOW, WindowFeeder
    sent = []
    station = SimpleNamespace(native=SimpleNamespace(buffer=None), command=lambda line, at: sent.append(bytes.fromhex(line[5:])))
    stream = Outgoing()
    data = attachment(SEED, 'x', 'A', 120000)
    stream.data.extend(data)
    f = WindowFeeder(stream, station, None)
    f.stage(480, deadline=10**9)
    assert f.offered == WINDOW
    f.stage(960, deadline=10**9)
    assert f.offered == WINDOW
    station.native.buffer = 40000
    f.stage(1440, deadline=10**9)
    assert f.offered == WINDOW+WINDOW-40000
    station.native.buffer = 0
    f.stage(10**9, deadline=10**9)
    assert f.offered == 2*WINDOW-40000
    f.stage(1920, deadline=10**9)
    assert b''.join(sent) == data and f.offered == 120000 and f.receipt()['largest_unconfirmed'] == WINDOW


@pytest.fixture
def gqtor(monkeypatch):
    from interop_kit import load_kit
    kit = load_kit('signum')
    monkeypatch.setattr(kit, 'validate', lambda threads=4: None)
    monkeypatch.setattr(kit, 'read_receipt', lambda path: dict(build='fixture'))
    return kit


def test_peer_free_gqtor_is_a_signum_station_on_the_staged_clock(gqtor):
    from sweep_backends import resolve
    from throughput_runner import endpoint_class
    from winlink.plan import resolve_modem
    from winlink.stations import feeding, fixed_drive
    from signum.endpoint import Endpoint
    d = resolve_modem('gqtor', 'signum')
    assert d['bandwidths_hz'] == [2400] and d['setting']['link_mode'] == 'GQTor' and d['setting']['level'] == 4
    assert d['setting']['native_commands'][-1] == 'GQTor 1' and d['worker']['protocol'] == 'pactor'
    assert endpoint_class(d) is Endpoint and feeding('gqtor', 'signum', d)['status'] == 'ready' and fixed_drive(d)
    assert resolve('gqtor', 'shrike', 'adapter-default')['status'] == 'not-applicable'
    assert 'link_mode' not in resolve('pactor3', 'signum', 'adapter-default')['setting']


@pytest.mark.parametrize('path, trials', [('speed', 45), ('weak', 15)])
@pytest.mark.parametrize('protocol, bandwidth', [('pactor1', 500), ('pactor2', 500), ('pactor3', 2400), ('gqtor', 2400)])
def test_peer_free_signum_plans_pilots_and_clean_transfers_it_can_carry(gqtor, path, trials, protocol, bandwidth):
    from winlink import plan as P
    from winlink.stations import fixed_drive
    plan = P.build(protocol, 'signum', bandwidth, path, root_seed=SEED)
    assert fixed_drive(plan['endpoints'][0])
    assert plan['selection'] == dict(protocol=protocol, a='signum', b='signum', bandwidth_hz=bandwidth)
    assert len(plan['trials']) == trials and len(plan['pilots']) == len(plan['cells'])
    assert {p['payload_bytes'] for p in plan['pilots']} == {S.PATHS[path]['payload_bytes']}
    # PACTOR-1 at 200 Bd carries 20 bytes a 1.25 s cycle; half of that leaves room for the call and the B2F exchange.
    assert all(c['payload_bytes'] <= 8*c['deadline_seconds'] for c in plan['clean'])
    with pytest.raises(ValueError):
        P.build(protocol, 'signum', 500 if bandwidth == 2400 else 2400, path, root_seed=SEED)


def test_peer_free_gqtor_plans_a_single_cell(gqtor):
    from winlink import plan as P
    for path, cell in (('speed', 'WGN:30'), ('weak', 'MPG:0')):
        assert P.build('gqtor', 'signum', 2400, path, root_seed=SEED, only=[cell])['trials']


@pytest.mark.parametrize('reported, reason', [
    (dict(A='GQTor', B='GQTor'), 'complete'),
    (dict(A='GQTor', B='PACTOR-3'), 'link-mode-fallback'),
    (dict(A='PACTOR-3', B='PACTOR-3'), 'link-mode-fallback'),
])
def test_peer_free_a_delivery_counts_only_on_the_link_mode_the_kit_names(monkeypatch, reported, reason):
    from types import SimpleNamespace as N
    from winlink import session
    monkeypatch.setattr(session, 'feeder', lambda *args: None)
    ends = {s: N(got=[], pactor_state={}) for s in 'AB'}
    apps = {s: N(verified=False, done=False) for s in 'AB'}
    fake = N(now=0, cell={}, emit=None, ends=ends, clock=N(finished=False), link_mode='GQTor', killed=lambda: '',
             note=lambda *a, **k: None, command=lambda *a: 0, turn=lambda: None, fed=lambda side: True)

    def step(limit):
        fake.now += 480
        if fake.now == 960:
            fake.linked.update(A=True, B=True)
            for end in ends.values():
                end.pactor_state = dict(state='CONNECTED', protocol='PACTOR-3')
        if fake.now == 1440:
            for side, mode in reported.items():
                ends[side].pactor_state = dict(state='CONNECTED', protocol=mode)
        if fake.now == 1920:
            apps['B'].verified = apps['A'].done = apps['B'].done = True
    fake.step = step
    facts = session.Session.call(fake, 'A', apps, deadline=10**6)
    assert facts['reason'] == reason and facts['link_modes'] == reported
    assert (facts['verified_samples']['B'] is None) == (reason != 'complete')


def test_peer_free_a_link_mode_fallback_is_a_scored_loss_that_keeps_its_modes(planned, monkeypatch, tmp_path):
    import sweep_backends
    from winlink import session, trial
    from winlink.report import build
    store, plan = planned(only=['WGN:30'])
    bench_ready(store, plan)
    modes = dict(A='GQTor', B='PACTOR-3')
    spans = dict(A=[], B=[dict(sample=0, mode=None, bytes=0), dict(sample=2*RATE, mode='PACTOR-3', bytes=9000)])

    class Fallback(StandInSession):
        facts_reason = 'link-mode-fallback'

        def call(self, sender, apps, *, deadline):
            return dict(super().call(sender, apps, deadline=deadline), link_modes=modes, end_sample=RATE+deadline)

        def receipt(self):
            return dict(super().receipt(), link_spans=spans)
    monkeypatch.setattr(session, 'Session', Fallback)
    monkeypatch.setattr(sweep_backends, 'revalidate', lambda cell: None)
    first = plan['trials'][0]
    (tmp_path/'evidence').mkdir()
    row = trial.run(plan, dict(first, trim_db=[0., 0.]), tmp_path/'evidence')
    assert row['valid'] and row['outcome'] == 'link-mode-fallback' and row['verified_bytes'] == 0
    assert row['call']['link_modes'] == modes and row['link_spans'] == spans
    put(store, plan, first, None, **{k: row[k] for k in ('outcome', 'call', 'link_spans')})
    record = build(store)['trials'][0]
    assert (record['status'], record['outcome'], record['judged']['success']) == ('scored', 'link-mode-fallback', False)
    assert record['link_modes'] == {'PACTOR-3': dict(bytes=9000, seconds=599., first_seconds=1., share=1.,
                                                     bytes_per_minute=9000*60/599)}


def test_peer_free_a_call_that_changes_link_mode_reports_each_modes_share_beside_the_standards_rate(planned):
    from winlink.report import build, markdown
    store, plan = planned(only=['WGN:30'])
    bench_ready(store, plan)
    for trial in plan['trials']:
        receiver = 'B' if trial['sender'] == 'A' else 'A'
        spans = [dict(sample=0, mode=None, bytes=0), dict(sample=5*RATE, mode='PACTOR-3', bytes=10000),
                 dict(sample=35*RATE, mode='GQTor', bytes=110000)]
        put(store, plan, trial, 100, link_spans={receiver: spans},
            call=dict(call_sample=0, verified_samples={receiver: 100*RATE}, end_sample=101*RATE))
    record = build(store)
    p3, gq = (dict(bytes=10000, seconds=30., first_seconds=5., share=1/12, bytes_per_minute=20000.),
              dict(bytes=110000, seconds=65., first_seconds=35., share=11/12, bytes_per_minute=110000*60/65))
    for r in record['trials']:
        assert r['link_modes'] == {'PACTOR-3': p3, 'GQTor': gq} and r['bytes_per_minute'] == 72000.
    cell = next(p for p in record['score']['points'] if (p['profile'], p['snr_db']) == ('WGN', 30))
    assert cell['goodput_bytes_per_minute'] == 72000.
    assert cell['link_modes'] == {'GQTor': dict(bytes=550000, seconds=325., median_share=11/12, bytes_per_minute=110000*60/65),
                                  'PACTOR-3': dict(bytes=50000, seconds=150., median_share=1/12, bytes_per_minute=20000.)}
    text = markdown(record, plan)
    assert '## Link modes, supplementary' in text and '| WGN | +30 | GQTor | 550000 | 0.92 | 325.0 | 101,538 | 72,000 |' in text
    assert '| WGN+30-01 | PACTOR-3 | 10000 | 0.08 | 5.0 | 30.0 | 20,000 | 72,000 |' in text


def test_peer_free_gqtor_is_refused_outside_the_winlink_screen():
    from types import SimpleNamespace
    from interop_sweep import expand
    import throughput
    with pytest.raises(ValueError, match='winlink only'):
        expand(dict(schema='hfinterop.sweep/1', protocol='gqtor'))
    with pytest.raises(ValueError, match='winlink only'):
        throughput.selections(SimpleNamespace(setting=None, selection=None, pair=['gqtor:signum:signum']))
