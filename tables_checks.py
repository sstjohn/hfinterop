# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Table agreement tests use arrays and fake workers, never recording fixtures."""
import json
import importlib.util
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

import interop_tables as t


def verdict(a, b, name='whitener', **tolerances):
    return t.compare({name: np.asarray(a)}, {name: np.asarray(b)}, {name},
                     atol=tolerances.get('atol', 1e-7), rtol=tolerances.get('rtol', 1e-6))[name]


@pytest.mark.parametrize('a,b', [([0, 1], [0, 0]), ([0, 1], [0, 1, 0]), ([[0, 1]], [0, 1]),
                               ([1, 0], [0, 1]), ([0., 1.], [0., 1.]), ([], [])])
def test_peer_free_exact_tables_reject_bit_index_shape_dtype_and_empty_errors(a, b):
    assert not verdict(a, b, atol=100, rtol=100)['agree']


def test_peer_free_float_tolerance_is_symmetric_and_preserves_shape():
    for name in ('psk_phasors', 'ofdm_phasors'):
        assert verdict([[1, 1j]], [[1, 1j + 1e-8]], name)['agree']
        assert not verdict([[1, 1j]], [[1, 1j + .01]], name)['agree']
        assert not verdict([[1j]], [1j], name)['agree']
        assert verdict([[1, 1j]], [[1, 1.1j]], name, atol=0, rtol=.095)['agree']
        assert verdict([[1, 1.1j]], [[1, 1j]], name, atol=0, rtol=.095)['agree']


def test_peer_free_psk_row_rotations_agree_but_ofdm_remains_absolute():
    phases = np.exp(2j * np.pi * np.array([[0, 11, 50], [29, 9, 100]]) / 128)
    rotated = phases * np.exp(2j * np.pi * np.array([[17], [83]]) / 128)
    row = verdict(phases, rotated, 'psk_phasors')
    assert row['agree'] and row['mismatches'] == 0
    assert row['comparison'] == 'adjacent-pair products'
    assert row['coverage']['cells'] == dict(known=6, total=6)
    assert row['coverage']['pairs'] == dict(known=4, total=4)
    assert not verdict(phases, rotated, 'ofdm_phasors')['agree']


def test_peer_free_psk_phase_error_disagrees_with_pair_evidence():
    a = np.array([[1, 1j, -1]], complex)
    b = a.copy()
    b[0, 1] *= np.exp(2j * np.pi / 128)
    rows = t.compare(dict(psk_phasors=a), dict(psk_phasors=b), {'psk_phasors'},
                     atol=1e-7, rtol=1e-6)
    assert rows['psk_phasors']['status'] == 'disagree'
    assert rows['psk_phasors']['mismatches'] == 2
    detail = t.first_differences(dict(psk_phasors=a), dict(psk_phasors=b), rows,
                                 atol=1e-7, rtol=1e-6)['psk_phasors']
    assert detail['comparison'] == 'adjacent-pair products'
    assert detail['coverage'] == rows['psk_phasors']['coverage']
    assert detail['comparable_entries'] == detail['mismatches'] == 2
    assert detail['first_entries'][0]['index'] == [0, 0]
    assert detail['first_entries'][0]['hfmodem'] == '1j'


@pytest.mark.parametrize('side', ['hfmodem', 'vara-by-ear', 'both'])
def test_peer_free_psk_reciprocal_gains_disagree_with_cell_location(side):
    phases = np.array([[1, 1j, -1, -1j]], complex)
    scaled = phases * [2, .5, 2, .5]
    left = dict(psk_phasors=scaled if side in ('hfmodem', 'both') else phases)
    right = dict(psk_phasors=scaled if side in ('vara-by-ear', 'both') else phases)
    # Products alone are identical, even when both workers have the same defect.
    np.testing.assert_array_equal(scaled[:, :-1].conj() * scaled[:, 1:],
                                  phases[:, :-1].conj() * phases[:, 1:])
    rows = t.compare(left, right, set(left), atol=1e-7, rtol=1e-6)
    row = rows['psk_phasors']
    assert row['status'] == 'disagree' and not row['agree']
    assert row['comparison'] == 'unit magnitude'
    assert row['mismatches'] == 4 and row['first_mismatch'] == [0, 0]
    assert 'non-unit' in row['reason'] and '[0, 0]' in row['reason']
    detail = t.first_differences(left, right, rows, atol=1e-7, rtol=1e-6)['psk_phasors']
    assert detail['comparison'] == 'unit magnitude'
    assert detail['first_entries'][0]['index'] == [0, 0]
    assert detail['nonunit_sides'] == (['hfmodem', 'vara-by-ear'] if side == 'both' else [side])


def test_peer_free_psk_unit_check_uses_shared_cells_and_configured_tolerance():
    a = [[np.nan, 1, 1j]]
    assert verdict(a, [[2, 1 + 1e-8, 1j]], 'psk_phasors')['agree']
    row = verdict(a, [[2, 1 + 1e-4, 1j]], 'psk_phasors')
    assert row['status'] == 'disagree' and row['first_mismatch'] == [0, 1]
    assert verdict(a, [[2, 1 + 1e-4, 1j]], 'psk_phasors', atol=.001)['agree']


def test_peer_free_psk_partial_coverage_uses_only_shared_adjacent_cells():
    a = [[1, 1j, np.nan, -1], [np.nan, 1, -1, np.nan]]
    b = [[1j, -1, 1, np.nan], [1, -1j, 1j, -1]]
    row = verdict(a, b, 'psk_phasors')
    assert row['agree']
    assert row['coverage'] == dict(hfmodem=dict(known=5, total=8),
                                   vara_by_ear=dict(known=7, total=8),
                                   cells=dict(known=4, total=8), pairs=dict(known=2, total=6))
    assert '4/8 cells' in row['reason'] and '2/6 adjacent pairs' in row['reason']
    b[1][2] *= np.exp(2j * np.pi / 128)
    row = verdict(a, b, 'psk_phasors')
    assert row['status'] == 'disagree' and row['mismatches'] == 1


@pytest.mark.parametrize('a,b', [([[1.]], [[1j]]),
                               ([[1., np.nan, 1]], [[1., 1, np.nan]]),
                               ([[1.], [1]], [[1.], [-1]])])
def test_peer_free_psk_without_comparable_pairs_is_unresolved(a, b):
    row = verdict(a, b, 'psk_phasors')
    assert not row['agree'] and row['status'] == 'unresolved'
    assert row['coverage']['pairs']['known'] == 0


@pytest.mark.parametrize('value', [np.nan, np.inf, -np.inf, complex(0, np.nan)])
def test_peer_free_nonfinite_values_never_agree(value):
    assert not verdict([[1, value]], [[1, value]], 'psk_phasors')['agree']


def test_peer_free_missing_tables_cannot_produce_a_vacuous_pass():
    rows = t.compare({}, {}, t.table_names([500]), atol=0, rtol=0)
    assert len(rows) == 48 and not any(r['agree'] for r in rows.values())
    assert len(t.table_names([500, 2300, 2750])) == 163
    assert rows['whitener']['missing'] == ['hfmodem', 'vara-by-ear']
    assert all(r['status'] == 'unresolved' for r in rows.values())


@pytest.mark.parametrize('side', ['hfmodem', 'vara-by-ear'])
@pytest.mark.parametrize('right', [[0, 1], [1, 0]])
def test_peer_free_ambiguity_never_becomes_agreement_or_disagreement(right, side):
    rows = t.compare({'whitener': np.array([0, 1])}, {'whitener': np.array(right)},
                     {'whitener'}, atol=0, rtol=0,
                     unresolved={side: {'whitener': 'ambiguous: 2 candidates'}})
    assert rows['whitener']['status'] == 'unresolved'
    assert rows['whitener']['agree'] is False
    assert 'ambiguous: 2 candidates' in rows['whitener']['reason']


@pytest.mark.parametrize('assumed_bw,full_scan,bandwidths', [
    (500, False, [500, 2300, 2750]), (2300, False, [500, 2300, 2750]),
    (500, False, [2750]), (None, True, [500, 2300, 2750]),
    (500, True, [500, 2300, 2750]),
])
def test_peer_free_hf_resolution_survives_worker_and_comparison(
        monkeypatch, tmp_path, capsys, assumed_bw, full_scan, bandwidths):
    import tables_hf as hf
    from hfmodem.kestrel.banks import observe, recover

    audio = tmp_path / 'input.wav'
    audio.touch()
    out = tmp_path / 'out'
    chain = dict(status='pinned', bandwidths={
        str(bw): dict(status='pinned' if bw == 500 or bw == assumed_bw else 'shared', head=1)
        for bw in t.LADDER})
    if assumed_bw:
        chain['bandwidths'][str(assumed_bw)].update(status='assumed', assumes='randomize-class')
        chain['assumes'] = dict(heads=[str(assumed_bw)], what='randomize-class')
    stream = dict(status='pinned', seed=123)
    searches = []

    def recover_chain(frames, initial_stream, full_scan=False):
        searches.append(full_scan)
        return chain, stream

    monkeypatch.setattr(recover, 'fast_chain', recover_chain)
    monkeypatch.setattr(observe, 'observe', lambda *a, **kw: None)
    monkeypatch.setattr(recover, 'observation_frames', lambda *a: [])
    monkeypatch.setattr(hf, 'validate_kestrel_imports', lambda: None)
    monkeypatch.setattr(hf, 'kestrel_provenance', lambda: {})
    fake = SimpleNamespace(prepared=lambda: dict(python=sys.executable), HERE=tmp_path,
                           SOURCE=tmp_path, REQUIREMENTS=(), worker_env=lambda: {})
    monkeypatch.setattr(t, 'load_kit', lambda name: fake)

    def worker(command, destination, env, timeout):
        if destination.name == 'hfmodem':
            with monkeypatch.context() as patch:
                patch.setattr(sys, 'argv', list(map(str, command[1:])))
                hf.main()
        else:
            # Identical arrays cannot qualify a conditional derivation as agreement.
            np.savez(destination / 'tables.npz', **hf.arrays(chain, stream, bandwidths))
            (destination / 'recovery.json').write_text('{"unresolved": {}}')
        return dict(returncode=0)

    monkeypatch.setattr(t, 'run_worker', worker)
    args = ['--corpus', str(audio), '--out', str(out), '--hf-tables', 'corpus']
    for bw in bandwidths:
        args += ['--bw', str(bw)]
    if full_scan:
        args.append('--hf-full-scan')
    assert t.main(args) == (1 if assumed_bw else 0)
    result = json.loads((out / 'result.json').read_text())
    evidence = json.loads((out / 'hfmodem/recovery.json').read_text())
    manifest = json.loads((out / 'inputs.json').read_text())
    assert searches == [full_scan]
    assert manifest['hf_full_scan'] is full_scan
    assert result['hf_full_scan'] is full_scan
    assert result['hf_tables'] == manifest['hf_tables'] == evidence['hf_tables'] == 'corpus'
    expected = t.table_names(bandwidths)
    conditional = {name for name in expected if assumed_bw == 500 or
                   (assumed_bw and name.startswith(f'{assumed_bw}/'))}
    assert set(evidence['unresolved']) == conditional
    assert result['counts'] == dict(agree=len(expected - conditional), disagree=0,
                                    unresolved=len(conditional))
    assert result['conditional_agree'] == 0
    for name in expected:
        row = result['tables'][name]
        assert row['status'] == ('unresolved' if name in conditional else 'agree')
        if name in conditional:
            assert 'hfmodem:' in row['reason'] and 'randomize-class' in row['reason']
    for summary in ((out / 'summary.txt').read_text(), capsys.readouterr().out):
        assert ('full' if full_scan else 'restricted') in summary
        if assumed_bw:
            assert 'UNRESOLVED' in summary and 'randomize-class' in summary


@pytest.mark.parametrize('source', ['generator', 'corpus'])
@pytest.mark.parametrize('mode', ['match', 'mismatch', 'ambiguous'])
def test_peer_free_peer_search_assumption_survives_worker_and_comparison(
        monkeypatch, tmp_path, capsys, source, mode):
    spec = importlib.util.spec_from_file_location('table_peer_adapter', t.INTEROP / 'vara-by-ear/adapter.py')
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    audio, out = tmp_path / 'input.wav', tmp_path / 'out'
    audio.touch()
    values = dict(whitener=np.array([0, 1]), **{'500/r00/channel': np.array([0, 1])})

    def learn_seeds(samples, say):
        number = 2
        answers = [(2, 2, 123, 456)]
        if mode == 'ambiguous':
            answers.append((2, 2, 789, 456))
        return 123, 456

    def arrays(peer, table, white, bandwidths):
        data = {name: value.copy() for name, value in values.items()}
        if mode == 'mismatch' or table == 789:
            data['500/r00/channel'][0] = 1
        return data

    peer = SimpleNamespace(learn_seeds=learn_seeds, read_wav=lambda path: np.zeros(1))
    monkeypatch.setitem(sys.modules, 'vara_turbo_decode', peer)
    monkeypatch.setattr(adapter, 'arrays', arrays)
    monkeypatch.setattr(adapter.importlib.metadata, 'version', lambda name: 'test')
    fake = SimpleNamespace(prepared=lambda: dict(python=sys.executable), HERE=tmp_path,
                           SOURCE=tmp_path, REQUIREMENTS=(), worker_env=lambda: {})
    monkeypatch.setattr(t, 'load_kit', lambda name: fake)
    monkeypatch.setattr(t, 'table_names', lambda bandwidths: set(values))

    def worker(command, destination, env, timeout):
        if destination.name == 'hfmodem':
            np.savez(destination / 'tables.npz', **values)
            (destination / 'recovery.json').write_text('{"unresolved": {}}')
        else:
            with monkeypatch.context() as patch:
                patch.setattr(sys, 'argv', ['adapter.py', str(tmp_path), str(out / 'inputs.json'),
                                           str(destination)])
                adapter.main()
        return dict(returncode=0)

    monkeypatch.setattr(t, 'run_worker', worker)
    # A match under the search assumption agrees conditionally and a difference under it is
    # unresolved, whichever source supplies hfmodem's tables.
    assert t.main(['--corpus', str(audio), '--out', str(out), '--hf-tables', source]) == (
        0 if mode == 'match' else 1)
    result = json.loads((out / 'result.json').read_text())
    evidence = json.loads((out / 'vara-by-ear/recovery.json').read_text())
    assumption = 'restricted 65,536-state search'
    assert evidence['assumes'] == assumption
    assert evidence['search'] == dict(table_states=65536, table_state_class='reset-low-byte', full_scan=False)
    assert evidence['assumptions'] == dict.fromkeys(
        {'whitener'} if mode == 'ambiguous' else values, assumption)
    assert result['workers']['vara-by-ear']['assumptions'] == evidence['assumptions']
    channel = result['tables']['500/r00/channel']
    assert channel['status'] == ('agree' if mode == 'match' else 'unresolved')
    if mode == 'mismatch':
        assert '1 mismatched element(s) under vara-by-ear: assumes=' in channel['reason']
        assert result['first_differences']['500/r00/channel']['mismatches'] == 1
        assert 'DIAGNOSTIC 500/r00/channel (unresolved): 1 differing' in (out / 'summary.txt').read_text()
    row = result['tables']['whitener']
    status = 'agree'
    assert row['status'] == status and row['conditional']
    assert result['conditional_agree'] == (len(values) if mode == 'match' else 1)
    assert f"({result['conditional_agree']} agree conditionally)" in (out / 'summary.txt').read_text()
    assert row['assumptions'] == {'vara-by-ear': assumption}
    assert row['label'] == f'{status} (vara-by-ear: {assumption})'
    for summary in ((out / 'summary.txt').read_text(), capsys.readouterr().out):
        assert f'{row["label"].upper()} whitener:' in summary
        assert 'reset-low-byte' in summary


@pytest.mark.parametrize('value', ['nan', 'inf', '-1'])
def test_peer_free_parser_rejects_invalid_tolerances(tmp_path, value):
    with pytest.raises(SystemExit):
        t.main(['--corpus', str(tmp_path), '--out', str(tmp_path / 'out'), '--atol', value])


def test_peer_free_corpus_discovery_resolves_links_and_ignores_sidecars(tmp_path):
    # Empty placeholders test discovery only; no recordings are constructed.
    audio = tmp_path / 'a.WAV'
    audio.touch()
    (tmp_path / 'a.json').write_text('{}')
    (tmp_path / 'alias.wav').symlink_to(audio)
    assert t.corpus_files(tmp_path) == [audio.resolve()]
    with pytest.raises(ValueError):
        t.corpus_files(tmp_path / 'missing')


@pytest.mark.parametrize('mode', ['pass', 'mismatch', 'missing', 'failed', 'timeout', 'ambiguous',
                                 'changed', 'mixed', 'bad_archive', 'bad_recovery',
                                 'bad_hf_recovery', 'missing_recovery', 'missing_hf_recovery'])
def test_peer_free_command_evidence_and_exit_status(monkeypatch, tmp_path, capsys, mode):
    audio = tmp_path / 'input.wav'
    audio.touch()
    out = tmp_path / 'out'
    fake = SimpleNamespace(prepared=lambda: dict(python=sys.executable), HERE=tmp_path,
                           SOURCE=tmp_path, REQUIREMENTS=(), worker_env=lambda: {})
    monkeypatch.setattr(t, 'load_kit', lambda name: fake)
    monkeypatch.setattr(t, 'table_names', lambda bandwidths: {'whitener', 'psk_phasors'})
    seen = []

    def worker(command, destination, env, timeout):
        manifest = json.loads((out / 'inputs.json').read_text())
        seen.append(manifest)
        (destination / 'recovery.json').write_text('{"unresolved": {}}')
        data = dict(whitener=np.array([0, 1], np.uint8), psk_phasors=np.array([[1, 1j]]))
        if destination.name == 'vara-by-ear':
            if mode in ('mismatch', 'mixed'):
                data['whitener'][0] = 1
            if mode in ('missing', 'mixed'):
                data.pop('psk_phasors')
            if mode == 'changed':
                audio.write_bytes(b'changed')
            if mode == 'ambiguous':
                (destination / 'recovery.json').write_text(json.dumps(
                    dict(unresolved={'whitener': 'ambiguous: 2 candidates'})))
        np.savez(destination / 'tables.npz', **data)
        (destination / 'worker.log').write_text('worker ran\nRuntimeError: synthetic failure\n')
        if destination.name == 'hfmodem':
            if mode == 'bad_hf_recovery':
                (destination / 'recovery.json').write_text('{"unresolved": []}')
            if mode == 'missing_hf_recovery':
                (destination / 'recovery.json').unlink()
        if destination.name == 'vara-by-ear':
            if mode == 'bad_archive':
                (destination / 'tables.npz').write_bytes(b'PK\x03\x04truncated')
            if mode == 'bad_recovery':
                (destination / 'recovery.json').write_text('{"unresolved": []}')
            if mode == 'missing_recovery':
                (destination / 'recovery.json').unlink()
            if mode == 'failed':
                return dict(returncode=7)
            if mode == 'timeout':
                return dict(returncode=None, error='worker exceeded 1 seconds')
        return dict(returncode=0)

    monkeypatch.setattr(t, 'run_worker', worker)
    assert t.main(['--corpus', str(audio), '--out', str(out)]) == (0 if mode == 'pass' else 1)
    result = json.loads((out / 'result.json').read_text())
    assert result['agree'] == (mode == 'pass')
    expected = {'pass': (2, 0, 0), 'mismatch': (1, 1, 0), 'missing': (1, 0, 1),
                'failed': (0, 0, 2), 'timeout': (0, 0, 2), 'ambiguous': (1, 0, 1),
                'changed': (0, 0, 2), 'mixed': (0, 1, 1),
                'bad_archive': (0, 0, 2), 'bad_recovery': (0, 0, 2),
                'bad_hf_recovery': (0, 0, 2), 'missing_recovery': (0, 0, 2),
                'missing_hf_recovery': (0, 0, 2)}[mode]
    assert result['counts'] == dict(zip(('agree', 'disagree', 'unresolved'), expected))
    summary = (out / 'summary.txt').read_text()
    terminal = capsys.readouterr().out
    for text in (summary, terminal):
        assert f'{expected[0]} agree / {expected[1]} disagree / {expected[2]} unresolved' in text
        if mode in ('failed', 'timeout'):
            assert 'vara-by-ear worker' in text
            assert ('returncode=7' if mode == 'failed' else 'worker exceeded 1 seconds') in text
            assert 'RuntimeError: synthetic failure' in text
        if mode in ('missing', 'mixed'):
            assert 'UNRESOLVED psk_phasors: missing table: vara-by-ear' in text
        if mode in ('mismatch', 'mixed'):
            assert 'DISAGREE whitener: 1 mismatched element' in text
        if mode == 'ambiguous':
            assert 'UNRESOLVED whitener: vara-by-ear: ambiguous: 2 candidates' in text
        if mode in ('bad_archive', 'bad_recovery', 'missing_recovery'):
            assert 'vara-by-ear worker failure' in text and 'cannot read worker evidence' in text
        if mode in ('bad_hf_recovery', 'missing_hf_recovery'):
            assert 'hfmodem worker failure' in text and 'cannot read worker evidence' in text
    assert seen[0] == seen[1]
    assert seen[0]['hf_tables'] == result['hf_tables'] == 'generator'
    details = json.loads((out / 'first-differences.json').read_text())
    assert details == result['first_differences']
    if mode in ('mismatch', 'mixed'):
        assert details['whitener']['first_entries'] == [
            dict(index=[0], hfmodem='0', vara_by_ear='1')]
        assert details['whitener']['status'] == 'disagree'
    assert seen[0]['recordings'][0]['path'] == str(audio)
    assert (out / 'summary.txt').is_file()
    assert not list(out.rglob('*.wav'))
    assert 'hfmodem/worker.log' in result['artifacts']
    assert t.main(['--corpus', str(audio), '--out', str(out)]) == 2


def test_peer_free_worker_failure_and_timeout_are_evidence(tmp_path):
    failed = t.run_worker([sys.executable, '-c', 'raise SystemExit(3)'], tmp_path, None, 5)
    assert failed['returncode'] == 3
    timed = t.run_worker([sys.executable, '-c', 'import time; time.sleep(10)'], tmp_path, None, .05)
    assert timed['returncode'] != 0 and 'exceeded' in timed['error']


def test_peer_free_hfmodem_does_not_fill_unresolved_bandwidths():
    from tables_hf import arrays
    chain = dict(bandwidths={str(bw): dict(status='assumed', head=1) for bw in (500, 2300, 2750)})
    assert arrays(chain, dict(status='unresolved', seed=None), [500, 2300, 2750]) == {}


@pytest.mark.parametrize('bandwidths', [[500], [2300, 2750], [500, 2300, 2750]])
def test_peer_free_generator_matches_runtime_and_preserves_phase_coverage(bandwidths):
    from hfmodem.kestrel import banks
    from hfmodem.kestrel.rx import tablegen as tg
    from tables_hf import generator_arrays

    values, evidence = generator_arrays(bandwidths)
    assert set(values) == t.table_names(bandwidths)
    with banks.using(banks.BUILTIN):
        for bw in bandwidths:
            for slot in range(t.LADDER[bw]):
                for stage, field in ((1, 'channel'), (2, 'turbo')):
                    np.testing.assert_array_equal(values[f'{bw}/r{slot:02d}/{field}'],
                                                  tg.interleaver(f'bw{bw}', stage, slot))
        np.testing.assert_array_equal(values['whitener'], tg.whitener(31376))
        np.testing.assert_allclose(values['ofdm_phasors'][:62, :409],
                                   np.exp(2j * np.pi * tg.scramble() / 128))
        # Runtime PSK rows include constants absent from a bare stream draw.
        for row in range(2, 13):
            phases = tg.grid_row(row)
            np.testing.assert_allclose(values['psk_phasors'][row, :len(phases)],
                                       np.exp(2j * np.pi * phases / 128))
    for kind in ('psk', 'ofdm'):
        known = getattr(banks.BUILTIN, kind + '_known')
        assert np.array_equal(np.isfinite(values[kind + '_phasors']), known)
        assert evidence['phase_coverage'][kind] == dict(known=int(known.sum()), total=known.size)
        assert kind + '_phasors' not in evidence['unresolved']


@pytest.mark.parametrize('key', ['hf_tables', 'hf_reference'])
def test_peer_free_generator_worker_never_observes_corpus(monkeypatch, tmp_path, key):
    import tables_hf as hf
    from hfmodem.kestrel.banks import observe, recover

    def forbidden(*args, **kwargs):
        pytest.fail('generator tables must not derive from corpus')

    monkeypatch.setattr(observe, 'observe', forbidden)
    monkeypatch.setattr(recover, 'fast_chain', forbidden)
    monkeypatch.setattr(hf, 'validate_kestrel_imports', lambda: None)
    monkeypatch.setattr(hf, 'kestrel_provenance', lambda: dict(test='generator'))
    manifest = tmp_path / 'inputs.json'
    # No recordings or peer arrays/states are available to this worker.
    # hf_reference is the schema-5 manifest key; replays must keep its source.
    manifest.write_text(json.dumps({key: 'generator', 'bandwidths': [500]}))
    monkeypatch.setattr(sys, 'argv', ['tables_hf.py', str(manifest), str(tmp_path)])
    hf.main()
    evidence = json.loads((tmp_path / 'recovery.json').read_text())
    assert evidence['hf_tables'] == 'generator'
    with np.load(tmp_path / 'tables.npz', allow_pickle=False) as archive:
        assert set(archive.files) == t.table_names([500])
    assert json.loads((tmp_path / 'provenance.json').read_text()) == dict(test='generator')


def test_peer_free_summary_reports_shared_partial_grid_coverage(monkeypatch, tmp_path, capsys):
    import tables_hf as hf

    generator_arrays = hf.generator_arrays

    def fixture_arrays(bandwidths):
        values, evidence = generator_arrays(bandwidths)
        values['psk_phasors'] = np.array([[1, 1j, np.nan], [1j, -1, 1]], complex)
        evidence['phase_coverage']['psk'] = dict(known=5, total=6)
        return values, evidence

    monkeypatch.setattr(hf, 'generator_arrays', fixture_arrays)
    audio, out = tmp_path / 'input.wav', tmp_path / 'out'
    audio.touch()
    fake = SimpleNamespace(prepared=lambda: dict(python=sys.executable), HERE=tmp_path,
                           SOURCE=tmp_path, REQUIREMENTS=(), worker_env=lambda: {})
    monkeypatch.setattr(t, 'load_kit', lambda name: fake)
    monkeypatch.setattr(hf, 'validate_kestrel_imports', lambda: None)
    monkeypatch.setattr(hf, 'kestrel_provenance', lambda: {})

    def worker(command, destination, env, timeout):
        if destination.name == 'hfmodem':
            with monkeypatch.context() as patch:
                patch.setattr(sys, 'argv', list(map(str, command[1:])))
                hf.main()
        else:
            # Unknown cells remain outside the comparison; coverage is explicit.
            values, _ = hf.generator_arrays([500])
            values['psk_phasors'] = np.nan_to_num(values['psk_phasors'], nan=1)
            np.savez(destination / 'tables.npz', **values)
            (destination / 'recovery.json').write_text('{"unresolved": {}}')
        return dict(returncode=0)

    monkeypatch.setattr(t, 'run_worker', worker)
    assert t.main(['--corpus', str(audio), '--out', str(out), '--bw', '500']) == 0
    result = json.loads((out / 'result.json').read_text())
    assert result['hf_tables'] == 'generator'
    assert result['counts'] == dict(agree=48, disagree=0, unresolved=0)
    row = result['tables']['psk_phasors']
    assert row['coverage']['cells'] == dict(known=5, total=6)
    assert row['coverage']['pairs'] == dict(known=3, total=4)
    for summary in ((out / 'summary.txt').read_text(), capsys.readouterr().out):
        assert 'built-in on-air generator' in summary
        assert '5/6 cells' in summary and '3/4 adjacent pairs' in summary


def test_peer_free_partial_phase_diagnostics_do_not_override_unresolved():
    left = dict(psk_phasors=np.array([[1j, np.nan], [1, -1]]))
    right = dict(psk_phasors=np.array([[-1j, 1], [1, 1]]))
    rows = t.compare(left, right, set(left), atol=1e-7, rtol=1e-6,
                     unresolved={'hfmodem': {'psk_phasors': 'partial coverage'}})
    assert rows['psk_phasors']['status'] == 'unresolved'
    detail = t.first_differences(left, right, rows, atol=1e-7, rtol=1e-6)['psk_phasors']
    assert detail['status'] == 'unresolved'
    assert detail['comparable_entries'] == 1 and detail['mismatches'] == 1
    assert detail['coverage']['cells'] == dict(known=3, total=4)
    assert detail['coverage']['pairs'] == dict(known=1, total=2)
    assert detail['first_entries'][0] == dict(index=[1, 0], hfmodem='(-1+0j)', vara_by_ear='(1+0j)')


def test_peer_free_generator_rejects_corpus_search_flag(tmp_path):
    with pytest.raises(SystemExit) as error:
        t.main(['--corpus', str(tmp_path), '--out', str(tmp_path / 'out'), '--hf-full-scan'])
    assert error.value.code == 2


@pytest.mark.parametrize('entry', ['', 'vara-by-ear'])
def test_peer_free_tables_help_needs_no_setup(entry):
    result = subprocess.run([sys.executable, str(t.INTEROP / entry / 'cli.py'), 'tables', '--help'],
                            capture_output=True, text=True)
    assert result.returncode == 0
    assert '--corpus' in result.stdout and '--atol' in result.stdout
    assert '--hf-tables' in result.stdout and 'generator' in result.stdout
    assert '--hf-full-scan' in result.stdout and 'default restricted' in result.stdout


def comparison_v02(a, b, name='whitener', *, required=None, **kwargs):
    a, b = np.asarray(a), np.asarray(b)
    required = np.ones(a.shape, bool) if required is None else required
    return t.compare_v02({name: a}, {name: b}, {name: required},
                         relation=kwargs.pop('relation', 'key-derived'), **kwargs)


@pytest.mark.parametrize('name,a', [('whitener', np.array([], int)),
                                   ('psk_phasors', np.empty((0, 2), complex))])
def test_peer_free_v02_empty_is_unresolved_and_legacy_unchanged(name, a):
    report = comparison_v02(a, a, name)
    assert report['tables'][name]['status'] == 'unresolved'
    assert not report['complete_key_pass']
    assert verdict(a, a, name)['status'] == 'disagree'
    assert not t.compare_v02({}, {}, {}, relation='key-key')['complete_key_pass']


@pytest.mark.parametrize('relation', ['key-key', 'key-derived', 'derived-derived'])
def test_peer_free_v02_keys_compare_absolute_psk_and_derivations_compare_pairs(relation):
    report = comparison_v02([[1, 1j, -1]], [[1j, -1, -1j]], 'psk_phasors', relation=relation)
    row = report['tables']['psk_phasors']
    assert row['status'] == ('disagree' if relation == 'key-key' else 'agree')
    assert row['comparison'] == ('tolerance' if relation == 'key-key' else 'adjacent-pair products')
    assert report['complete_key_pass'] == (relation == 'key-derived')
    assert not comparison_v02([[1, 1j]], [[1j, -1]], 'ofdm_phasors')['complete_key_pass']


@pytest.mark.parametrize('unresolved', [False, True])
def test_peer_free_v02_nonunit_retains_diagnostics_and_unresolved_precedence(unresolved):
    reasons = {'right': {'psk_phasors': 'ambiguous recovery'}} if unresolved else {}
    a, b = [[1, 1j]], [[2, .5j]]
    report = comparison_v02(a, b, 'psk_phasors', unresolved=reasons)
    row = report['tables']['psk_phasors']
    assert row['status'] == ('unresolved' if unresolved else 'disagree')
    assert row['mismatches'] == 2 and row['first_mismatch'] == [0, 0]
    assert row['comparable_entries'] == 2
    assert row['comparison'] == 'unit magnitude'
    assert row['first_entries'][0] == dict(index=[0, 0], left='(1+0j)', right='(2+0j)')
    legacy = t.compare({'psk_phasors': np.array(a)}, {'psk_phasors': np.array(b)},
                       {'psk_phasors'}, atol=1e-7, rtol=1e-6,
                       unresolved={'vara-by-ear': {'psk_phasors': 'ambiguous recovery'}})
    assert legacy['psk_phasors']['status'] == 'disagree'


@pytest.mark.parametrize('name,a,b', [('whitener', [0, 1, 0], [0, 1, 1]),
                                    ('psk_phasors', [[1, 1j, -1]], [[1, 1j, 1]])])
def test_peer_free_v02_partial_masks_do_not_claim_complete_recovery(name, a, b):
    mask = np.ones(np.shape(a), bool)
    mask.flat[-1] = False
    report = comparison_v02(a, b, name, known={'right': {name: mask}},
                            observed={'right': {name: mask}})
    row = report['tables'][name]
    assert row['agree'] and not row['complete'] and not row['observed_complete']
    assert row['coverage']['cells'] == dict(known=2, total=3, required=3, covered=2)
    assert not report['complete_key_pass'] and not report['observed_recovery_pass']
    if name == 'psk_phasors':
        assert row['coverage']['pairs'] == dict(known=1, total=2, required=2, covered=1)
    # Geometry excludes padding explicitly; worker masks cannot redefine requirements.
    report = comparison_v02(a, b, name, required=mask, known={'right': {name: mask}},
                            observed={'right': {name: mask}})
    assert report['complete_key_pass'] and report['observed_recovery_pass']


def test_peer_free_v02_model_expansion_is_not_observation():
    report = comparison_v02([0, 1], [0, 1])
    assert report['complete_key_pass'] and not report['observed_recovery_pass']
    report = comparison_v02([0, 1], [0, 1], observed={'right': {'whitener': [True, True]}})
    assert report['observed_recovery_pass']


@pytest.mark.parametrize('relation,side,status', [('key-derived', 'right', 'agree'),
                                                ('key-derived', 'left', 'unresolved'),
                                                ('derived-derived', 'right', 'unresolved'),
                                                ('key-key', 'right', 'unresolved')])
def test_peer_free_v02_search_assumptions_depend_on_reference_role(relation, side, status):
    report = comparison_v02([0, 1], [0, 1], relation=relation,
                            assumptions={side: {'whitener': 'restricted search'}})
    row = report['tables']['whitener']
    assert row['status'] == status and row['assumptions'] == {side: 'restricted search'}
    assert not report['observed_recovery_pass']


@pytest.mark.parametrize('case', ['missing', 'nan', 'no_pairs', 'mask_shape', 'mask_type',
                                 'observed_unknown', 'shape', 'dtype', 'mismatch', 'unexpected'])
def test_peer_free_v02_invalid_and_unresolved_inputs(case):
    name = 'psk_phasors' if case == 'no_pairs' else 'whitener'
    left = {name: np.array([[1.]], float) if case == 'no_pairs' else np.array([0, 1])}
    right = {name: left[name].copy()}
    required = {name: np.ones(left[name].shape, bool)}
    kwargs = {}
    if case == 'missing':
        right.clear()
    elif case == 'nan':
        name = 'ofdm_phasors'
        left = right = {name: np.array([np.nan], complex)}
        required = {name: np.ones(1, bool)}
    elif case in ('mask_shape', 'mask_type'):
        kwargs['known'] = {'right': {name: [True] if case == 'mask_shape' else [1, 1]}}
    elif case == 'observed_unknown':
        kwargs.update(known={'right': {name: [True, False]}},
                      observed={'right': {name: [True, True]}})
    elif case == 'shape':
        right[name] = np.array([0])
    elif case == 'dtype':
        right[name] = np.array([0., 1.])
    elif case == 'mismatch':
        right[name][0] = 1
    elif case == 'unexpected':
        required.clear()
    report = t.compare_v02(left, right, required, relation='key-derived', **kwargs)
    row = report['tables'][name]
    assert row['status'] == ('disagree' if case in ('shape', 'dtype', 'mismatch', 'unexpected')
                             else 'unresolved')
    assert not report['complete_key_pass'] and not report['observed_recovery_pass']


def test_peer_free_v02_unresolved_exact_difference_keeps_location():
    report = comparison_v02([0, 1], [1, 1], unresolved={'right': {'whitener': 'worker failure'}})
    row = report['tables']['whitener']
    assert row['status'] == 'unresolved' and row['mismatches'] == 1
    assert row['first_entries'] == [dict(index=[0], left='0', right='1')]


@pytest.mark.parametrize('side', ['left', 'right'])
def test_peer_free_v02_one_empty_side_is_unresolved(side):
    values = {'left': {'whitener': np.array([0, 1])},
              'right': {'whitener': np.array([0, 1])}}
    values[side]['whitener'] = np.array([], int)
    report = t.compare_v02(**values, required={'whitener': np.ones(2, bool)}, relation='key-derived')
    assert report['tables']['whitener']['status'] == 'unresolved'


def test_peer_free_v02_no_required_entries_and_psk_gaps_cannot_pass():
    report = comparison_v02([0, 1], [0, 1], required=np.zeros(2, bool))
    assert report['tables']['whitener']['status'] == 'unresolved'
    report = comparison_v02([[1., 1, 1]], [[1., 1, 1]], 'psk_phasors',
                            known={'right': {'psk_phasors': [[True, False, True]]}})
    assert report['tables']['psk_phasors']['status'] == 'unresolved'
    assert report['tables']['psk_phasors']['coverage']['pairs']['known'] == 0


def test_peer_free_v02_declaring_nonfinite_cells_known_is_unresolved():
    report = comparison_v02([1., np.nan], [1., np.nan], 'ofdm_phasors',
                            known={'right': {'ofdm_phasors': [True, True]}})
    assert report['tables']['ofdm_phasors']['status'] == 'unresolved'
    assert 'nonfinite' in report['tables']['ofdm_phasors']['reason']


def test_peer_free_v02_discrete_comparison_never_rounds_mixed_integer_dtypes():
    report = comparison_v02(np.array([2**63 - 1], np.int64), np.array([2**63], np.uint64))
    assert report['tables']['whitener']['status'] == 'disagree'
def test_peer_free_tables_worker_retires_descendants(tmp_path):
    import os
    import sys
    from interop_tables import run_worker
    from interop_ipc import live_group_members
    row = run_worker([sys.executable, '-I', '-c',
        'import subprocess,sys; subprocess.Popen([sys.executable,"-I","-c","import time; time.sleep(60)"])'],
        tmp_path, dict(os.environ), 5)
    assert row['returncode'] == 0
    assert not live_group_members(row['pid'])
