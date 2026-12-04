# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free tests: no source fetch, recording or prepared peer is needed."""
from types import SimpleNamespace
import ast
import sys

import numpy as np
import pytest

import adapter
import paths


def test_peer_free_fetch_allowlist_contains_only_code_and_licence():
    assert set(paths.FILES) == {'vara_turbo_decode.py', 'make_lessons.py', 'learn_phrases.py', 'LICENSE'}
    assert all(len(digest) == 64 for digest in paths.FILES.values())
    assert paths.PIN in paths.URL


def test_peer_free_worker_environment_caps_numba_and_numerical_threads(monkeypatch):
    monkeypatch.setenv('PYTHONPATH', '/unrelated')
    env = paths.worker_env()
    assert env['NUMBA_NUM_THREADS'] == '1'
    assert all(env[key] == '1' for key in paths.CAPS)
    assert 'PYTHONPATH' not in env


def test_peer_free_missing_setup_fails_without_fetch(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'RECEIPT', tmp_path / 'missing.json')
    with pytest.raises(RuntimeError, match='not prepared'):
        paths.prepared()


def test_peer_free_adapter_preserves_index_order_and_bits():
    fsk = SimpleNamespace(channel=np.array([2, 0, 1]), turbo=np.array([1, 0]),
                          kind='fsk', hops=[20, 21], pilot_at=[1], pilot_value=[0])
    tone = SimpleNamespace(channel=np.array([1, 0]), turbo=np.array([0]), kind='psk', markers=[[7, 5]])
    peer = SimpleNamespace(LADDER={500: 2}, build_levels=lambda *a: {1: fsk, 2: tone},
                           whitening=lambda n, s: np.zeros(n, np.uint8),
                           psk_phasors=lambda s: np.array([1j]), ofdm_phasors=lambda s: np.array([1.]))
    values = adapter.arrays(peer, 123, 456, [500])
    assert values['500/r00/pilot_indices'] == [1]
    assert values['500/r01/markers'] == [[7, 5]]
    assert values['500/r00/channel'].tolist() == [2, 0, 1]
    assert values['whitener'].shape == (31376,)


@pytest.mark.parametrize('ambiguous', [False, True])
def test_peer_free_adapter_keeps_candidates_before_upstream_discards_them(ambiguous):
    def learn_seeds(x, say):
        number = 2
        answers = [(2, 2, 123, 456)]
        if ambiguous:
            answers.append((2, 2, 789, 456))
        return 123, 456

    previous = sys.gettrace()
    evidence = adapter.learn(SimpleNamespace(learn_seeds=learn_seeds), None, lambda s: None)
    assert sys.gettrace() is previous
    assert evidence['candidates'] == ([[123, 456], [789, 456]] if ambiguous else [[123, 456]])
    assert evidence['level'] == 2
    assert evidence['assumes'] == 'restricted 65,536-state search'
    assert evidence['search'] == dict(table_states=65536, table_state_class='reset-low-byte', full_scan=False)


def test_peer_free_adapter_unknown_candidate_evidence_fails_closed():
    peer = SimpleNamespace(learn_seeds=lambda x, say: (123, 456))
    with pytest.raises(RuntimeError, match='candidate evidence'):
        adapter.learn(peer, None, lambda s: None)


def test_peer_free_adapter_ambiguity_filters_only_candidate_dependent_tables(monkeypatch):
    def tables(peer, table, white, bandwidths):
        return {'500/r00/channel': np.array([table]), '500/r01/channel': np.array([7]),
                '2300/r00/turbo': np.array([table]), 'whitener': np.array([white])}

    monkeypatch.setattr(adapter, 'arrays', tables)
    evidence = dict(states=[123, 456], candidates=[[123, 456], [789, 456]], level=2)
    values, unresolved = adapter.resolved_arrays(None, evidence, [500, 2300])
    assert set(values) == {'500/r01/channel', 'whitener'}
    assert set(unresolved) == {'500/r00/channel', '2300/r00/turbo'}
    assert all('ambiguous' in reason and '2 candidates' in reason for reason in unresolved.values())


def test_peer_free_adapter_no_states_exports_no_tables():
    evidence = adapter.learn(SimpleNamespace(learn_seeds=lambda x, say: None), None, lambda s: None)
    assert evidence['candidates'] == []
    assert adapter.resolved_arrays(None, evidence, [500]) == ({}, {})


@pytest.mark.parametrize('ambiguous', [False, True])
def test_pinned_learn_seeds_with_synthetic_observations(ambiguous):
    # Exercise the actual pinned function without recordings, JIT or downloads.
    source = paths.SOURCE / 'vara_turbo_decode.py'
    if not source.is_file():
        pytest.skip('pinned source not cached; run kit setup to enable this check')
    assert paths.sha256(source) == paths.FILES[source.name]
    function = next(n for n in ast.parse(source.read_text()).body
                    if isinstance(n, ast.FunctionDef) and n.name == 'learn_seeds')
    level = SimpleNamespace(k=1, frame_bytes=5)
    bits = np.unpackbits(np.frombuffer(b'\x14\x00\x00\x00\x00', dtype=np.uint8))
    namespace = dict(np=np, _TONES={}, ROWS_500=[1, 2, 3], RESET_LOW_BYTE=1,
                     _step=lambda *a: None, strongest_tone=lambda *a: (None, None),
                     score_table_states=lambda n, *a: np.array(
                         [24, 24 if ambiguous else 0] if n == 2 else [0, 0]),
                     build_levels=lambda n, s: {n: level}, tone_power=lambda *a: (None, None),
                     tone_bins=lambda *a: None,
                     find_positions=lambda *a: [(0, 0, 24), (1, 0, 24)],
                     decode_at=lambda *a, **kw: [bits, bits],
                     crc_pass=lambda *a: (np.array([456]), np.array([2])),
                     whitening=lambda n, s: np.zeros(n, dtype=np.uint8),
                     crc16=lambda *a: 0, seeding_numbers=lambda s: [s])
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
    messages = []
    evidence = adapter.learn(SimpleNamespace(learn_seeds=namespace['learn_seeds']), None, messages.append)
    assert evidence['states'] == (1, 456)
    assert evidence['candidates'] == ([[1, 456], [257, 456]] if ambiguous else [[1, 456]])
    assert any('smallest seeding number' in line for line in messages)


def test_peer_free_adapter_restores_trace_when_learning_raises():
    def learn_seeds(x, say):
        raise RuntimeError('synthetic failure')

    previous = sys.gettrace()
    with pytest.raises(RuntimeError, match='synthetic failure'):
        adapter.learn(SimpleNamespace(learn_seeds=learn_seeds), None, lambda s: None)
    assert sys.gettrace() is previous
