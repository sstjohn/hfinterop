# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Sweep retention deletes attempt PCM only after the result is durable."""
import json

import pytest

import interop_sweep as sweep
from interop_sweep import ATTEMPT_PCM, RunStore, expand, reservation, audio_bytes
from throughput_plan import freeze


def spec(**changes):
    return dict(schema='hfinterop.sweep/1', protocol='bench-fixture', stations=['tone'],
                pairs='all-unordered-plus-self', callers=['A'], bandwidths_hz=[500],
                bandwidth_policy='forced-both', scenarios=['smoke-bidi'],
                root_seed_hex='00000000000000000000000020261225', replicates=3,
                realization_group='fixture/1', disk_budget_bytes=10**10,
                channel=dict(models=['identity/1'], noise_enabled=False)) | changes


def planned(retention):
    plan = expand(spec(retention=retention), full=True)
    # The fixture has one station; the later cells stand in for mixed pairs.
    for cell in plan['cells'][1:]:
        cell['self_control'] = False
    return freeze(plan)


def observation(outcome='delivery', valid=True, **kw):
    return dict(schema='hfinterop.observation/1', valid_protocol_observation=valid,
                protocol_outcome=outcome, infrastructure_status='ok' if valid else 'adapter-crash',
                cleanup_status='ok', useful_bits=800, observation_samples=48000, termination=outcome, **kw)


def run_cell(store, index, result=None):
    cell = store.plan['cells'][index]
    attempt = store.begin(cell)
    for name in ATTEMPT_PCM:
        (attempt/name).write_bytes(b'\0'*64)
    (attempt/'events.jsonl').write_text('{}\n')
    store.finish(cell, attempt, (result or observation())|dict(condition=cell))
    return cell, attempt


def pcm(attempt):
    return {name for name in ATTEMPT_PCM if (attempt/name).exists()}


def manifest(store, attempt):
    return json.loads((store.root/'retention'/f'attempt-{attempt.name}.json').read_text())['attempts'][0]


def test_summaries_deletes_every_attempt_pcm_and_keeps_the_record(tmp_path):
    store = RunStore(tmp_path/'run', planned('summaries'))
    control, kept = run_cell(store, 0)
    cell, failed = run_cell(store, 1, observation('arq-timeout', valid=False))
    assert not pcm(kept) and not pcm(failed)
    assert (failed/'events.jsonl').exists() and (failed/'result.json').exists()
    entry = manifest(store, failed)
    assert set(entry['files']) == ATTEMPT_PCM and entry['kept'] == {} and entry['reason'] is None
    resumed = RunStore(store.root, store.plan, resume=True)
    assert resumed.row(cell)['attempt_id'] == failed.name
    assert resumed.row(control)['protocol_outcome'] == 'delivery'
    report = resumed.export()
    assert report['retention'] == dict(policy='summaries', deleted_files=8, deleted_bytes=8*64, kept_files=0, kept_bytes=0)


def test_failures_and_controls_keeps_failures_and_controls(tmp_path):
    store = RunStore(tmp_path/'run', planned('failures-and-controls'))
    _, control = run_cell(store, 0)
    _, failed = run_cell(store, 1, observation('arq-timeout'))
    _, passed = run_cell(store, 2)
    assert pcm(control) == pcm(failed) == ATTEMPT_PCM and not pcm(passed)
    assert manifest(store, control)['reason'] == 'control'
    assert manifest(store, failed)['reason'] == 'failure'
    assert set(manifest(store, failed)['kept']) == ATTEMPT_PCM and manifest(store, failed)['files'] == {}
    assert set(manifest(store, passed)['files']) == ATTEMPT_PCM
    retention = store.export()['retention']
    assert (retention['deleted_files'], retention['kept_files']) == (4, 8)


@pytest.mark.parametrize('result', [observation(valid=False), observation() | dict(cleanup_status='failed'),
                                    observation('administrative-deadline')])
def test_any_failed_attempt_keeps_its_audio(tmp_path, result):
    store = RunStore(tmp_path/'run', planned('failures-and-controls'))
    _, attempt = run_cell(store, 1, result)
    assert pcm(attempt) == ATTEMPT_PCM


def test_all_audio_deletes_nothing(tmp_path):
    store = RunStore(tmp_path/'run', planned('all-audio'))
    _, attempt = run_cell(store, 1)
    assert pcm(attempt) == ATTEMPT_PCM and not (store.root/'retention').exists()
    assert store.export()['retention']['deleted_files'] == 0


def test_reservation_follows_policy_and_keeps_a_running_cell():
    plans = {r: expand(spec(retention=r), full=True) for r in ('all-audio', 'failures-and-controls', 'summaries')}
    # Plans are priced before cells take their identities.
    cells = [{k: v for k, v in c.items() if k != 'cell_id'} for c in plans['summaries']['cells']]
    peak = max(map(audio_bytes, cells))
    metadata = sum(reservation(c)-audio_bytes(c) for c in cells)
    assert peak > 0
    assert plans['all-audio']['estimated_audio_bytes'] == sum(map(reservation, cells))
    assert plans['summaries']['estimated_audio_bytes'] == metadata+peak
    assert plans['failures-and-controls']['estimated_audio_bytes'] == metadata+sum(map(audio_bytes, cells))+peak
    mixed = planned('failures-and-controls')
    cells = [{k: v for k, v in c.items() if k != 'cell_id'} for c in mixed['cells']]
    metadata = sum(reservation(c)-audio_bytes(c) for c in cells)
    assert mixed['estimated_audio_bytes'] == metadata+audio_bytes(cells[0])+peak
    with pytest.raises(ValueError, match='retention'):
        expand(spec(retention='batch-pcm-after-report/1'), full=True)


def test_no_deletion_before_the_result_is_durable(tmp_path, monkeypatch):
    store = RunStore(tmp_path/'run', planned('summaries'))
    log = store.log
    def crash(event):
        if event['event'] == 'finished':
            raise KeyboardInterrupt
        log(event)
    monkeypatch.setattr(store, 'log', crash)
    cell = store.plan['cells'][1]
    attempt = store.begin(cell)
    for name in ATTEMPT_PCM:
        (attempt/name).write_bytes(b'\0'*64)
    with pytest.raises(KeyboardInterrupt):
        store.finish(cell, attempt, observation(condition=cell))
    assert pcm(attempt) == ATTEMPT_PCM
    resumed = RunStore(store.root, store.plan, resume=True)
    resumed.settle_retention()
    assert pcm(attempt) == ATTEMPT_PCM
    assert resumed.row(cell)['protocol_outcome'] == 'delivery'
    resumed.settle_retention()
    assert not pcm(attempt)


@pytest.mark.parametrize('stage', ['retain', 'authorize', 'unlink'])
def test_interrupted_retention_completes_on_resume(tmp_path, monkeypatch, stage):
    store = RunStore(tmp_path/'run', planned('summaries'))
    if stage == 'retain':
        monkeypatch.setattr(store, 'retain', lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    elif stage == 'authorize':
        log = store.log
        def crash(event):
            if event['event'] == 'pcm-prune-authorized':
                raise KeyboardInterrupt
            log(event)
        monkeypatch.setattr(store, 'log', crash)
    else:
        unlink = store._unlink
        def partial(name, manifest):
            entry = manifest['attempts'][0]
            (store.root/'attempts'/entry['cell_id']/entry['attempt_id']/'tx-a.f64le').unlink()
            raise KeyboardInterrupt
        monkeypatch.setattr(store, '_unlink', partial)
    with pytest.raises(KeyboardInterrupt):
        run_cell(store, 1)
    cell = store.plan['cells'][1]
    attempt = store.attempts(cell)[0]
    assert (attempt/'result.json').exists() and pcm(attempt) >= ATTEMPT_PCM-{'tx-a.f64le'}
    resumed = RunStore(store.root, store.plan, resume=True)
    assert resumed.row(cell)['attempt_id'] == attempt.name
    resumed.settle_retention()
    assert not pcm(attempt)
    assert resumed.row(cell)['attempt_id'] == attempt.name
    assert resumed.export()['retention']['deleted_files'] == 4


def test_emissions_refuses_a_run_that_deleted_transmit_audio(tmp_path):
    from emissions import sweep_sources
    store = RunStore(tmp_path/'run', planned('failures-and-controls'))
    run_cell(store, 0)
    with pytest.raises(ValueError, match='deletes transmit audio'):
        sweep_sources(store.root)


def interrupt(store, index):
    cell = store.plan['cells'][index]
    attempt = store.begin(cell)
    for name in ATTEMPT_PCM:
        (attempt/name).write_bytes(b'\0'*64)
    return cell, attempt


@pytest.mark.parametrize('retention,kept', [('summaries', set()), ('failures-and-controls', ATTEMPT_PCM)])
def test_interrupted_attempts_follow_the_policy(tmp_path, retention, kept):
    store = RunStore(tmp_path/'run', planned(retention))
    cell, attempt = interrupt(store, 1)
    resumed = RunStore(store.root, store.plan, resume=True)
    resumed.begin(cell)
    assert (attempt/'interrupted.json').exists() and pcm(attempt) == kept
    assert manifest(resumed, attempt)['reason'] == (None if retention == 'summaries' else 'failure')
    assert resumed.export()['retention']['kept_files'] == len(kept)


def test_interrupted_attempt_retention_completes_on_resume(tmp_path, monkeypatch):
    store = RunStore(tmp_path/'run', planned('summaries'))
    cell, attempt = interrupt(store, 1)
    resumed = RunStore(store.root, store.plan, resume=True)
    monkeypatch.setattr(resumed, 'retain', lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        resumed.begin(cell)
    assert (attempt/'interrupted.json').exists() and pcm(attempt) == ATTEMPT_PCM
    RunStore(store.root, store.plan, resume=True).settle_retention()
    assert not pcm(attempt)


def test_a_reader_tolerates_deletion_authorized_after_its_snapshot(tmp_path, monkeypatch):
    store = RunStore(tmp_path/'run', planned('summaries'))
    monkeypatch.setattr(store, 'retain', lambda *a: None)
    cell, attempt = run_cell(store, 1)
    reader = RunStore(store.root, store.plan, resume=True)
    stale = reader.pruned_artifacts(cell)
    current = reader.pruned_artifacts
    snapshots = [stale]
    monkeypatch.setattr(reader, 'pruned_artifacts', lambda c: snapshots.pop() if snapshots else current(c))
    RunStore(store.root, store.plan, resume=True).settle_retention()
    assert not pcm(attempt)
    assert reader.row(cell)['attempt_id'] == attempt.name
    assert 'artifact-integrity-failure' not in (store.root/'index.jsonl').read_text()


def test_a_different_manifest_under_the_same_name_is_refused(tmp_path):
    store = RunStore(tmp_path/'run', planned('summaries'))
    cell = store.plan['cells'][1]
    attempt = store.begin(cell)
    for name in ATTEMPT_PCM:
        (attempt/name).write_bytes(b'\0'*64)
    sweep.exclusive_json(store.root/'retention'/f'attempt-{attempt.name}.json', dict(schema='other'))
    with pytest.raises(ValueError, match='manifest differs'):
        store.finish(cell, attempt, observation(condition=cell))
    assert pcm(attempt) == ATTEMPT_PCM
