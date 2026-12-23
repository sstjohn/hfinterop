# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Journal indexing, unchanged evidence and bounded report work."""
import hashlib
import json
import os
import time

import pytest

import interop_sweep as sweep
from sweep_checks import observation, plan


def test_journal_append_reads_only_new_records(tmp_path, monkeypatch):
    store = sweep.RunStore(tmp_path/'run', sweep.expand(plan()))
    loads = sweep.json.loads
    parsed = []
    def counted(raw, *args, **kwargs):
        parsed.append(len(raw))
        return loads(raw, *args, **kwargs)
    monkeypatch.setattr(sweep.json, 'loads', counted)
    for i in range(800):
        store.log(dict(event='started', cell_id=str(i), attempt_id='attempt'))
        assert store.attempts({'cell_id': 'unstarted'}) == []
    assert len(parsed) == 800
    assert len(store.history_events()) == 800
    assert len(parsed) == 800


@pytest.mark.parametrize('change', ['append', 'rewrite', 'grow-rewrite', 'truncate', 'replace', 'remove'])
def test_journal_external_changes_invalidate_index(tmp_path, change):
    store = sweep.RunStore(tmp_path/'run', sweep.expand(plan()))
    old = dict(event='old', cell_id='old', nested={'value': 1})
    new = dict(event='new', cell_id='new', nested={'value': 2})
    store.history.write_bytes(sweep.canonical(old)+b'\n')
    assert store.history_events() == [old]
    if change == 'append':
        with store.history.open('ab') as stream:
            stream.write(sweep.canonical(new)+b'\n')
        expected = [old, new]
    elif change == 'remove':
        store.history.unlink()
        expected = []
    else:
        expected = [] if change == 'truncate' else [new]
        if change == 'grow-rewrite':
            expected.append(new)
        raw = b''.join(sweep.canonical(e)+b'\n' for e in expected)
        if change == 'replace':
            replacement = tmp_path/'replacement'
            replacement.write_bytes(raw)
            replacement.replace(store.history)
        else:
            store.history.write_bytes(raw)
    assert store.history_events() == expected
    assert store._cell_events({'cell_id': 'old'}) == ([old] if change == 'append' else [])
    store.log(dict(event='after'))
    assert store.history_events()[:-1] == expected


def test_journal_torn_tail_and_corrupt_committed_record(tmp_path):
    store = sweep.RunStore(tmp_path/'run', sweep.expand(plan()))
    store.log(dict(event='first'))
    committed = store.history.read_bytes()
    with store.history.open('ab') as stream:
        stream.write(b'{"event":"torn')
    assert len(store.history_events()) == 1
    assert store.history.read_bytes() == committed
    store.log(dict(event='second'))
    with store.history.open('ab') as stream:
        stream.write(b'invalid\n')
    for _ in range(2):
        with pytest.raises(json.JSONDecodeError):
            store.history_events()
    store.history.unlink()
    assert store.history_events() == []


def test_history_returns_independent_values(tmp_path):
    store = sweep.RunStore(tmp_path/'run', sweep.expand(plan()))
    store.log(dict(event='fixture', nested={'value': 1}))
    first = store.history_events()
    first[0]['nested']['value'] = 2
    first.clear()
    assert store.history_events()[0]['nested']['value'] == 1


def synthetic_run(root, count, payload_bytes):
    expanded = sweep.expand(plan(replicates=count), full=True)
    store = sweep.RunStore(root, expanded)
    (root/'cells').mkdir()
    start = b'{}\n'
    inventory = {'start.json': dict(bytes=len(start), sha256=hashlib.sha256(start).hexdigest())}
    with store.history.open('wb') as journal:
        for cell in expanded['cells']:
            attempt_id = '000000-synthetic'
            attempt = root/'attempts'/cell['cell_id']/attempt_id
            attempt.mkdir(parents=True)
            (attempt/'start.json').write_bytes(start)
            result = observation(condition=cell, cell_id=cell['cell_id'], attempt_id=attempt_id,
                                 plan_sha256=expanded['plan_sha256'], artifacts=inventory,
                                 synthetic_payload='x'*payload_bytes)
            result_hash = sweep.digest(result)
            (attempt/'result.json').write_bytes(sweep.canonical(result)+b'\n')
            binding = dict(cell_id=cell['cell_id'], attempt_id=attempt_id)
            prepare = dict(event='prepare-finalization', **binding, plan_sha256=expanded['plan_sha256'],
                           commit_event='finished', files={'result.json': result},
                           digests={'result.json': result_hash})
            for event in (dict(event='started', **binding), prepare,
                          dict(event='finished', **binding, prepare_sha256=sweep.digest(prepare),
                               result_sha256=result_hash)):
                journal.write(sweep.canonical(event)+b'\n')
            (root/'cells'/f"{cell['cell_id']}.json").write_bytes(
                sweep.canonical(dict(**binding, result_sha256=result_hash))+b'\n')
    return store


@pytest.mark.parametrize('damage', ['result', 'prepare', 'commit', 'start'])
def test_warm_index_revalidates_evidence(tmp_path, damage):
    store = synthetic_run(tmp_path/'run', 1, 64)
    cell = store.plan['cells'][0]
    result = store.selected(cell)
    attempt = store.root/'attempts'/cell['cell_id']/result['attempt_id']
    if damage == 'result':
        (attempt/'result.json').write_bytes(sweep.canonical(dict(result, useful_bits=1)))
    elif damage == 'start':
        (attempt/'start.json').unlink()
    else:
        events = store.history_events()
        if damage == 'prepare':
            events[1]['files']['result.json']['synthetic_payload'] = 'y'*64
        else:
            events[2]['result_sha256'] = '0'*64
        store.history.write_bytes(b''.join(sweep.canonical(event)+b'\n' for event in events))
    with pytest.raises(ValueError, match='integrity'):
        store.selected(cell)


def test_report_journal_scales_linearly_to_800_cells(tmp_path, monkeypatch):
    payload_bytes = int(os.environ.get('HFINTEROP_JOURNAL_BENCH_BYTES', 64*1024))
    measurements = []
    loads = sweep.json.loads
    for count in (200, 800):
        store = synthetic_run(tmp_path/str(count), count, payload_bytes)
        with store.history.open('rb') as stream:
            original = hashlib.file_digest(stream, 'sha256').hexdigest()
        parsed = 0
        def counted(raw, *args, **kwargs):
            nonlocal parsed
            parsed += len(raw)
            return loads(raw, *args, **kwargs)
        with monkeypatch.context() as patch:
            patch.setattr(sweep.json, 'loads', counted)
            started = time.perf_counter()
            report = store.export()
            elapsed = time.perf_counter()-started
        assert report['valid'] == count
        with store.history.open('rb') as stream:
            assert hashlib.file_digest(stream, 'sha256').hexdigest() == original
        assert all('files' not in entry[2] for entry in store._history_entries)
        assert parsed < 10*store.history.stat().st_size
        measurements.append((elapsed, parsed))
        print(f'journal benchmark: cells={count} payload={payload_bytes} seconds={elapsed:.3f} parsed_bytes={parsed}')
    small, large = measurements
    assert large[1]/small[1] == pytest.approx(4, rel=.02)
    # Byte accounting catches quadratic work without relying on scheduler timing.
    assert large[0] < 7*small[0]
