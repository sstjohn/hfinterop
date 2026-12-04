# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Seed admission and strict asymmetric recovery diagnostics."""
import numpy as np
import pytest

import interop_roundtrip as rt
from interop_tables import compare_v02


@pytest.mark.parametrize('worker_failure', [None, 'exit', 'cleanup', 'live'])
def test_peer_free_roundtrip_successful_sessions_publish_complete_seed(tmp_path, monkeypatch, worker_failure):
    import json
    import wave
    from types import SimpleNamespace
    import interop_receipts as receipts

    arrays = dict(whitener=np.array([0, 1]))
    worker = dict(returncode=0, error=None, live_processes=0)
    meta = dict(selected_exports={}, declared_assumptions=dict(name_space=rt.NAME_SPACE),
                payload_sha256='fixture', control=dict(seed_offset=0),
                profile=dict(name='hf-0.1.1-163', tables=dict(
                    whitener=dict(shape=[2], required=[True, True]))))
    receipts.write_json(tmp_path / 'generation.json', meta)
    monkeypatch.setattr(receipts, 'declared_profile', lambda: dict(whitener=[2]))
    monkeypatch.setattr(rt, 'generate', lambda *args: (meta, arrays, tmp_path, worker))
    monkeypatch.setattr(rt, 'load_kit', lambda _: SimpleNamespace(current=lambda: {}))
    def session(command, target, **kwargs):
        for side in ('a', 'b'):
            (target / side).mkdir()
            np.savez(target / side / 'selected.npz', **arrays)
            (target / side / 'control-offset.txt').write_text('0')
        for direction in ('a-to-b', 'b-to-a'):
            with wave.open(str(target / f'{direction}.wav'), 'wb') as wav:
                wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
                wav.writeframes(b'\x01\x00' * 100)
        receipts.write_json(target / 'result.json', dict(ok=True, payload_sha256='fixture'))
        return dict(worker, **({'returncode': 7} if worker_failure == 'exit' else
                             {'error': 'cleanup failed'} if worker_failure == 'cleanup' else
                             {'live_processes': 1} if worker_failure == 'live' else {}))
    monkeypatch.setattr(rt, 'run_process', session)
    score = compare_v02(arrays, arrays, dict(whitener=np.ones(2, bool)), relation='key-derived')
    score.update(error=None, worker=worker)
    monkeypatch.setattr(rt, 'recover', lambda *args, **kwargs:
                        dict(cells={'hfmodem': score, 'vara-by-ear': score}))
    row = rt.run_seed(1, tmp_path, 10, False)
    assert row['ok'] == row['pair_pass'] == (worker_failure is None)
    assert json.loads((tmp_path / 'roundtrip.json').read_text()) == row
    sessions = json.loads((tmp_path / 'sessions.json').read_text())['sessions']
    assert len(sessions) == 6 and len({s['cell'] for s in sessions}) == 6
    assert all(s['ok'] == (worker_failure is None) for s in sessions)
    answer, _ = receipts.bind(tmp_path)
    assert len(answer['audio']) == len(answer['audio_signal']) == 12
    assert all(r['nonzero_samples'] == 100 for r in answer['audio_signal'].values())
    if worker_failure is None:
        for path in tmp_path.glob('bw*/result.json'):
            assert set(json.loads(path.read_text())['answer_selection']) == {'a', 'b'}


def test_peer_free_roundtrip_rejects_matrix_wrong_identity(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from matrix_checks import synthetic_matrix
    from interop_receipts import write_json
    run_matrix = synthetic_matrix(monkeypatch, 'CONNECTED WRONG OTHER 5000')
    write_json(tmp_path/'generation.json', {})
    arrays = dict(whitener=np.array([0, 1]))
    meta = dict(selected_exports={}, declared_assumptions={})
    monkeypatch.setattr(rt, 'generate', lambda *args: (meta, arrays, tmp_path, {}))
    def worker(command, target, **kwargs):
        case = json.loads((target/'case.json').read_text())
        run_matrix(target, case['caller'], case['bw'])
        return dict(returncode=0, error=None, live_processes=0)
    monkeypatch.setattr(rt, 'run_process', worker)
    monkeypatch.setattr(rt, 'validate_corpus', lambda *args: {})
    monkeypatch.setattr(rt, 'load_kit', lambda _: SimpleNamespace(current=lambda: {}))
    monkeypatch.setattr(rt, 'export_answer', lambda *args: None)
    monkeypatch.setattr(rt, 'bind', lambda *args: ({}, {}))
    monkeypatch.setattr(rt, 'recheck', lambda *args: None)
    score = compare_v02(arrays, {}, {'whitener': np.ones(2, bool)}, relation='key-derived')
    score.update(error=None, worker=dict(returncode=0, error=None, live_processes=0))
    monkeypatch.setattr(rt, 'recover', lambda *args, **kwargs: dict(cells=dict(hfmodem=score, **{'vara-by-ear': score})))
    row = rt.run_seed(1, tmp_path, 10, False)
    assert len(row['sessions']) == 6 and not row['pair_pass'] and not row['ok']
    assert all(not s['ok'] for s in row['sessions'])


@pytest.mark.parametrize('failure', [None, 'disagree', 'diagnostic-mismatch', 'worker', 'interop', 'leak'])
def test_peer_free_unresolved_recovery_exit_status(tmp_path, monkeypatch, failure):
    import json
    from types import SimpleNamespace

    answer = {'whitener': np.array([0, 1, 0])}
    needed = {'whitener': np.ones(3, bool)}
    good = compare_v02(answer, answer, needed, relation='key-derived')
    limited = compare_v02(answer, {}, needed, relation='key-derived')
    for score in (good, limited):
        score.update(error=None, worker=dict(returncode=0, error=None, live_processes=0))
    if failure == 'disagree':
        limited['tables']['whitener']['status'] = 'disagree'
    elif failure == 'diagnostic-mismatch':
        limited['tables']['whitener']['mismatches'] = 1
    elif failure == 'worker':
        limited['worker']['returncode'] = 1
    elif failure == 'leak':
        limited['worker']['live_processes'] = 1
    cells = {'hfmodem': good, 'vara-by-ear': limited}
    outcomes = rt.recovery_outcomes(cells, rt.NAME_SPACE)
    if failure in (None, 'interop'):
        assert outcomes['vara-by-ear']['label'] == 'unresolved'
        assert rt.counts(limited) == dict(agree=0, disagree=0, unresolved=1)
        assert not limited['complete_key_pass']
    monkeypatch.setattr(rt, 'load_kit', lambda name: SimpleNamespace(validate=lambda: None, prepared=lambda: {}))

    def run_seed(seed, root, *args):
        pair_pass = failure != 'interop'
        return dict(seed=seed, pair_pass=pair_pass, analyzer_outcomes=outcomes,
                    counts={name: rt.counts(score) for name, score in cells.items()},
                    ok=pair_pass and all(row['ok'] for row in outcomes.values()))

    monkeypatch.setattr(rt, 'run_seed', run_seed)
    out = tmp_path / 'run'
    assert rt.main(['--seeds', '5', '--out', str(out)]) == int(failure is not None)
    report = json.loads((out / 'result.json').read_text())
    assert report['ok'] == (failure is None)
    if failure is None:
        assert 'unresolved' in (out / 'summary.txt').read_text()


@pytest.mark.parametrize('args', [ ['--seeds', '4'], ['--seeds', '0'],
    ['--seed', '1'] * 5, ['--seed', '-1'] + sum((['--seed', str(i)] for i in range(4)), [])])
def test_peer_free_bad_seed_set_starts_no_workers(args, tmp_path, monkeypatch):
    monkeypatch.setattr(rt, 'load_kit', lambda name: pytest.fail('kit started'))
    with pytest.raises(SystemExit):
        rt.main([*args, '--out', str(tmp_path / 'out')])
    assert not (tmp_path / 'out').exists()


@pytest.mark.parametrize('reverse', [False, True])
def test_peer_free_asymmetric_recovery_retains_exact_failure(reverse):
    answer = {'whitener': np.array([0, 1, 0])}
    needed = {'whitener': np.ones(3, bool)}
    good = compare_v02(answer, answer, needed, relation='key-derived')
    bad = compare_v02(answer, {'whitener': np.array([0, 0, 0])}, needed, relation='key-derived')
    cells = dict(zip(('hfmodem', 'vara-by-ear'), (bad, good) if reverse else (good, bad)))
    differences = rt.recovery_differences(cells)
    failed = differences['whitener']['hfmodem' if reverse else 'vara-by-ear']
    assert failed['status'] == 'disagree'
    assert failed['first_mismatch'] == [1]
    assert failed['first_entries'] == [dict(index=[1], left='1', right='0')]
    assert not bad['complete_key_pass']


def test_peer_free_seed_name_is_reproducible_and_distinct():
    assert rt.seed_name(1) == 'rt-00000001'
    assert rt.seed_name(1) != rt.seed_name(2)
    for bad in (-1, 2**32):
        with pytest.raises(ValueError):
            rt.seed_name(bad)


def test_peer_free_every_seed_name_lies_in_the_declared_space():
    space = rt.NAME_SPACE
    assert space['size'] == len(space['alphabet']) ** space['length'] == 2**32
    for seed in (0, 0xdeadbeef, space['size'] - 1):
        name = rt.seed_name(seed)
        assert name.startswith(space['prefix']) and len(name) == len(space['prefix']) + space['length']
        assert set(name[len(space['prefix']):]) <= set(space['alphabet'])


@pytest.mark.parametrize('declared,status,label', [
    ({'name space 2^32'}, 'agree', 'agree (assumption: name space 2^32)'),
    ({'name space 2^16'}, 'unresolved', 'unresolved (right: name space 2^32)'),
    (set(), 'unresolved', 'unresolved (right: name space 2^32)')])
def test_peer_free_only_a_declared_assumption_agrees(declared, status, label):
    answer = {'whitener': np.array([0, 1, 0])}
    report = compare_v02(answer, answer, {'whitener': np.ones(3, bool)}, relation='key-derived',
                         assumptions={'right': {'whitener': 'name space 2^32'}}, declared=declared)
    row = report['tables']['whitener']
    assert (row['status'], row['label']) == (status, label)
    assert report['complete_key_pass'] == (status == 'agree')


def test_peer_free_a_declared_assumption_never_hides_a_mismatch():
    answer = {'whitener': np.array([0, 1, 0])}
    report = compare_v02(answer, {'whitener': np.array([0, 0, 0])}, {'whitener': np.ones(3, bool)},
                         relation='key-derived', assumptions={'right': {'whitener': 'name space 2^32'}},
                         declared={'name space 2^32'})
    assert report['tables']['whitener']['status'] == 'disagree'


def test_peer_free_missing_direction_refuses_partial_corpus(tmp_path):
    audio = [(f'bw{bw}-caller-{caller}-{direction}.wav', direction)
             for bw in (500, 2300, 2750) for caller in ('a', 'b')
             for direction in ('a-to-b', 'b-to-a')]
    with pytest.raises(ValueError, match='all 12'):
        rt.validate_corpus(tmp_path, audio[:-1])


@pytest.mark.parametrize('rate,samples', [(8000, 100), (48000, 0)])
def test_peer_free_corpus_rejects_wrong_geometry_or_empty_audio(tmp_path, rate, samples):
    import wave
    audio = [(f'bw{bw}-caller-{caller}-{direction}.wav', direction)
             for bw in (500, 2300, 2750) for caller in ('a', 'b')
             for direction in ('a-to-b', 'b-to-a')]
    for name, _ in audio:
        with wave.open(str(tmp_path / name), 'wb') as wav:
            wav.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\0\0' * samples)
    with pytest.raises(ValueError, match='invalid session recording'):
        rt.validate_corpus(tmp_path, audio)


def test_peer_free_leak_audit_preserves_failed_cleanup(tmp_path, monkeypatch):
    import json
    (tmp_path / 'worker.json').write_text(json.dumps(dict(pid=123, live_processes=1)))
    def absent(pid, signal):
        raise ProcessLookupError
    monkeypatch.setattr(rt.os, 'killpg', absent)
    audit = rt.audit_workers(tmp_path)
    assert audit['live_processes'] == 1
    assert not audit['workers'][0]['alive']


def test_peer_free_unresolved_coverage_asymmetry_keeps_strict_verdicts():
    answer = {'whitener': np.array([0, 1, 0])}
    needed = {'whitener': np.ones(3, bool)}
    unsupported = {'right': {'whitener': 'unsupported family'}}
    missing = compare_v02(answer, {}, needed, relation='key-derived', unresolved=unsupported)
    recovered = compare_v02(answer, answer, needed, relation='key-derived', unresolved=unsupported)
    differences = rt.recovery_differences({'hfmodem': missing, 'vara-by-ear': recovered})
    assert 'whitener' in differences
    assert all(row['status'] == 'unresolved' for row in differences['whitener'].values())
    assert not missing['complete_key_pass'] and not recovered['complete_key_pass']


def test_peer_free_corpus_rejects_silent_transmitter(tmp_path):
    import wave
    audio = [(f'bw{bw}-caller-{caller}-{direction}.wav', direction)
             for bw in (500, 2300, 2750) for caller in ('a', 'b')
             for direction in ('a-to-b', 'b-to-a')]
    for name, _ in audio:
        with wave.open(str(tmp_path / name), 'wb') as wav:
            wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
            wav.writeframes(b'\0\0' * 100)
    with pytest.raises(ValueError, match='silent'):
        rt.validate_corpus(tmp_path, audio)


def test_peer_free_seed_exception_preserves_worker_cleanup_failure(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    monkeypatch.setattr(rt, 'load_kit', lambda name: SimpleNamespace(validate=lambda: None, prepared=lambda: {}))
    def failed(seed, root, *args):
        (root / 'worker.json').write_text(json.dumps(dict(live_processes=1)))
        raise ValueError('failed after worker cleanup')
    monkeypatch.setattr(rt, 'run_seed', failed)
    out = tmp_path / 'run'
    assert rt.main(['--seeds', '5', '--out', str(out)]) == 1
    report = json.loads((out / 'result.json').read_text())
    assert report['live_processes'] == 5
    assert not report['ok']
    assert all(r['live_processes'] == 1 and not r['ok'] for r in report['results'])


def test_peer_free_leak_audit_includes_partial_session_endpoints(tmp_path):
    import json
    cell = tmp_path / 'bw500-caller-a'
    cell.mkdir()
    (cell / 'result.json').write_text(json.dumps(dict(worker=dict(live_processes=0), live_processes=1)))
    assert rt.audit_workers(tmp_path)['live_processes'] == 1


def test_peer_free_asymmetric_unexpected_table_is_reported():
    answer = {'whitener': np.array([0, 1])}
    required = {'whitener': np.ones(2, bool)}
    bad = compare_v02(answer, dict(answer, unexpected=np.array([1])), required, relation='key-derived')
    good = compare_v02(answer, answer, required, relation='key-derived')
    report = rt.recovery_differences({'hfmodem': bad, 'vara-by-ear': good})
    assert report['unexpected']['hfmodem']['status'] == 'disagree'
    assert report['unexpected']['vara-by-ear'] is None


def test_peer_free_generated_answer_binds_complete_station_acquisition(tmp_path, monkeypatch):
    import json
    import shutil
    from types import SimpleNamespace
    import receipt_producers

    shapes = json.loads((rt.INTEROP / 'receipt_profile.json').read_text())
    arrays = {name: np.ones(shape, dtype='<c16' if name.endswith('_phasors') else '<i8')
              for name, shape in shapes.items()}
    kit = SimpleNamespace(validate=lambda: None, selection=lambda: {'keygen_path': 'keygen'},
                          PROBE='probe', provenance=lambda: {})
    monkeypatch.setattr(rt, 'load_kit', lambda name: kit)
    monkeypatch.setattr(receipt_producers, 'metadata', lambda *args: {'harness': {}})

    def worker(command, destination, timeout):
        (destination / 'worker.log').write_text('generated locally')
        (destination / 'worker.json').write_text('{}')
        if command[0] == 'keygen':
            (destination / 'generated/hf_keying').mkdir(parents=True)
        else:
            np.savez(destination / 'selected.npz', **arrays)
            (destination / 'control-offset.txt').write_text('17')
        return {}

    monkeypatch.setattr(rt, 'checked_worker', worker)
    meta, _, _, _ = rt.generate(1, tmp_path, 10)
    station = tmp_path / 'station'
    shutil.copytree(tmp_path / 'export', station)
    shutil.copytree(tmp_path / 'export', station / 'acquisition')
    assert rt.read_selection(station)[1] == meta['control']
    (station / 'acquisition/selected.npz').unlink()
    np.savez(station / 'acquisition/selected.npz', **dict(arrays, whitener=1-arrays['whitener']))
    assert rt.read_selection(station)[1] != meta['control']
