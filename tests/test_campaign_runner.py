# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fixture-only orchestration: no modem builds or native measurements."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

import interop_sweep as sweep
import throughput
import throughput_campaign as runner
import throughput_plan as planning


@pytest.fixture
def plan():
    return runner.definition(json.loads(Path(__file__).with_name('campaign-runner-plan.json').read_text()))


@pytest.fixture
def synthetic(monkeypatch):
    import sweep_backends
    import throughput_report
    monkeypatch.setattr(sweep, 'harness_identity', lambda: {'fixture': 'fixed provenance'})
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, station, surface, receipt=None:
        dict(status='ready', reason=None, surface='native-host-parser', bandwidths_hz=[500, 2400],
             source_receipt={'fixture': station}, calibration=None,
             worker={'clock_contract': 'staged-sample/1', 'kind': 'synthetic'}))
    build = planning.build_plans
    def build_fixture(*args, **kwargs):
        bundle = build(*args, **kwargs)
        bundle['blocked_reasons'] = []
        return bundle
    monkeypatch.setattr(runner, 'build_plans', build_fixture)
    monkeypatch.setattr(throughput, 'timing_receipt', lambda rows: {'fixture': True})
    monkeypatch.setattr(throughput_report, 'plots', lambda *a, **k: None)


@pytest.mark.parametrize('cpus,expected', [(1, (1, 1)), (2, (1, 2)), (7, (3, 2)), (96, (48, 2))])
def test_cpu_defaults(cpus, expected):
    assert runner.sizing(cpus=cpus) == expected


def test_sizing_overrides_and_affinity(monkeypatch):
    assert runner.sizing(cells=12, cpus=96) == (12, 8)
    assert runner.sizing(workers=3, cpus=96) == (32, 3)
    assert runner.sizing(cells=4, workers=1, cpus=96) == (4, 1)
    monkeypatch.setattr(runner.os, 'sched_getaffinity', lambda pid: {0, 2, 4}, raising=False)
    assert runner.sizing() == (1, 2)
    for cells, workers in ((49, 2), (0, 2), (2, -1), (True, 1)):
        with pytest.raises(ValueError):
            runner.sizing(cells, workers, cpus=96)


def test_matrix_comes_from_plan_and_controls_are_per_invocation(plan, synthetic, tmp_path):
    jobs = runner.matrix(plan)
    assert len(jobs) == 4
    assert [j['setting'] for j in jobs] == plan['settings'] * 2
    for job in jobs:
        runner.prepare_cell(tmp_path, job, plan, 20_000_000_000, 'validation', {})
        state = runner.inspect_cell(tmp_path / job['path'])
        cells = state['stores'][0].plan['cells']
        assert len(cells) == 4
        assert len([c for c in cells if not c['channel']['noise_enabled']]) == 2
        assert [c['replicate'] for c in cells if c['channel']['noise_enabled']] == [0, 1]
        assert {c['channel']['headroom_profile'] for c in cells} == {'fixed-rx-quarter/1'}
        assert not state['finished'] and not state['recover']
    changed = copy.deepcopy(plan)
    changed['settings'].append('pactor4:shrike:2400')
    assert len(runner.matrix(changed)) == 6


@pytest.mark.parametrize('mutate', [
    lambda p: p['settings'].append(p['settings'][0]),
    lambda p: p['settings'].append('pactor1:shrike:0500'),
    lambda p: p['settings'].append('pactor1:unknown:500'),
    lambda p: p['campaign'].update(seeds=0),
    lambda p: p.update(root_seed='../escape'),
    lambda p: p['campaign']['conditions'].append(p['campaign']['conditions'][0]),
])
def test_invalid_plan_fails_before_launch(plan, mutate):
    mutate(plan)
    with pytest.raises(ValueError):
        runner.definition(plan)


def finish(store, cell, valid=True):
    from sweep_runner import base_row
    attempt = store.begin(cell)
    for name in sweep.ATTEMPT_PCM:
        (attempt / name).write_bytes(b'fixture audio')
    (attempt / 'events.jsonl').write_text('fixture event\n')
    store.finish(cell, attempt, base_row(cell, 'fixture') | dict(
        valid_protocol_observation=valid, infrastructure_status='ok' if valid else 'adapter-error',
        cleanup_status='ok', useful_bits=80, connected=True,
        protocol_outcome='delivery', termination='delivery'))
    return attempt


@pytest.fixture
def cell(plan, synthetic, tmp_path):
    job = runner.matrix(plan)[0]
    runner.prepare_cell(tmp_path, job, plan, 20_000_000_000, 'validation', {})
    out = tmp_path / job['path']
    return out, runner.inspect_cell(out)['stores'][0]


def test_resume_recovers_reports_without_measurement_and_then_skips(cell, monkeypatch):
    out, store = cell
    attempts = [finish(store, c) for c in store.plan['cells']]
    before = {p: (p / 'result.json').read_bytes() for p in attempts}
    state = runner.inspect_cell(out)
    assert state['finished'] and state['recover'] == [0, 1]
    monkeypatch.setattr(throughput, 'execute_plans', lambda *a, **k: pytest.fail('measurement on report recovery'))
    assert runner.run_cell(out, 2, 0, 3600) == 0
    state = runner.inspect_cell(out)
    assert state['finished'] and state['reported'] and state['recover'] == []
    assert all((p / 'result.json').read_bytes() == content for p, content in before.items())
    assert all(not (p / 'tx-a.f64le').exists() for p in attempts)
    assert runner.run_cell(out, 2, 0, 3600) == 0
    assert len(list(out.glob('report-*/complete.json'))) == 2
    assert [len(store.attempts(c)) for c in store.plan['cells']] == [1] * 4


def test_unfinished_attempt_uses_resume_and_keeps_resource_policy(cell, monkeypatch):
    out, store = cell
    finish(store, store.plan['cells'][0])
    store.begin(store.plan['cells'][1])
    called = []
    monkeypatch.setattr(throughput, 'main', lambda argv: called.append(argv) or 1)
    monkeypatch.setattr(throughput, 'report_only', lambda argv: pytest.fail('unfinished batch was reported'))
    assert runner.run_cell(out, 3, 12345, 3600) == 1
    assert called[0][0] == '--resume'
    assert called[0][called[0].index('--workers') + 1] == '3'
    assert called[0][called[0].index('--free-floor-bytes') + 1] == '12345'
    assert len(store.attempts(store.plan['cells'][0])) == 1


def test_finalized_infrastructure_failure_is_reported_without_retry(cell, monkeypatch):
    out, store = cell
    for c in store.plan['cells']:
        finish(store, c, valid=False)
    monkeypatch.setattr(throughput, 'execute_plans', lambda *a, **k: pytest.fail('retry'))
    assert runner.run_cell(out, 2, 0, 3600) == 1
    assert runner.inspect_cell(out)['reported']


def test_corrupt_attempt_cannot_be_skipped(cell):
    out, store = cell
    path = finish(store, store.plan['cells'][0]) / 'events.jsonl'
    path.chmod(0o644)
    path.write_text('corrupted')
    with pytest.raises(ValueError):
        runner.inspect_cell(out)


def test_disk_floor_accounts_for_other_cells_remaining_writes(tmp_path, monkeypatch):
    candidate, active = tmp_path / 'new', tmp_path / 'active'
    candidate.mkdir(); active.mkdir()
    (active / 'used').write_bytes(b'x' * 300)
    monkeypatch.setattr(runner.shutil, 'disk_usage', lambda _: NS(free=1799))
    assert not runner.disk_allows(tmp_path, candidate, [active], 1000, 100)
    monkeypatch.setattr(runner.shutil, 'disk_usage', lambda _: NS(free=1800))
    assert runner.disk_allows(tmp_path, candidate, [active], 1000, 100)


def test_scheduler_drains_when_no_further_cell_fits(tmp_path, monkeypatch):
    launched, reaped = [], []
    jobs = [dict(path=f'cell-{i}') for i in range(3)]
    for job in jobs:
        (tmp_path / job['path']).mkdir()
    monkeypatch.setattr(runner.shutil, 'disk_usage', lambda _: NS(free=1100 if not reaped else 100))
    class Process:
        def __init__(self, argv, **kwargs):
            self.argv = argv
            launched.append(self)
        def poll(self):
            return 0
        def wait(self):
            reaped.append(self)
            return 0
    assert runner.schedule(tmp_path, jobs, cells=3, workers=1, budget=1000,
                           floor=100, wall=3600, popen=Process) == [0]
    assert len(launched) == len(reaped) == 1
    assert len(jobs) == 2
    assert launched[0].argv[-3:] == ['1', '100', '3600']


def test_scheduler_cleanup_on_interruption(tmp_path, monkeypatch):
    (tmp_path / 'cell').mkdir()
    events = []
    monkeypatch.setattr(runner, 'disk_allows', lambda *a: True)
    def interrupt(_):
        raise KeyboardInterrupt
    monkeypatch.setattr(runner.time, 'sleep', interrupt)
    class Process:
        def __init__(self, *a, **k): pass
        def poll(self): return None
        def wait(self): events.append('reap')
    monkeypatch.setattr(runner.portable, 'terminate', lambda process: events.append('terminate'))
    with pytest.raises(KeyboardInterrupt):
        runner.schedule(tmp_path, [dict(path='cell')], cells=1, workers=1,
                        budget=1000, floor=0, wall=3600, popen=Process)
    assert events == ['terminate', 'reap']


def test_final_renderer_deduplicates_controls(plan, synthetic, tmp_path, monkeypatch):
    import throughput_report
    jobs = runner.matrix(plan)
    for job in jobs:
        runner.prepare_cell(tmp_path, job, plan, 20_000_000_000, 'validation', {})
        state = runner.inspect_cell(tmp_path / job['path'])
        for c in state['stores'][0].plan['cells']:
            finish(state['stores'][0], c)
        assert runner.run_cell(tmp_path / job['path'], 2, 0, 3600) == 0
    runner.seal(tmp_path / 'campaign.json', dict(definition=plan))
    export = throughput_report.export
    seen = []
    def capture(directory, rows, **kwargs):
        seen.extend(rows)
        return export(directory, rows, **kwargs)
    monkeypatch.setattr(throughput_report, 'export', capture)
    assert runner.final_report(tmp_path, jobs, runner.time.monotonic() + 60) == 0
    assert len(seen) == 12  # Two settings * (two controls + two conditions * two seeds).
    assert len({r['cell_id'] for r in seen}) == 12
    assert (tmp_path / 'summary-000000' / 'summary.txt').exists()


def test_cli_routes_campaign(monkeypatch):
    calls = []
    monkeypatch.setattr(runner, 'main', lambda argv: calls.append(argv) or 0)
    assert throughput.main(['campaign', '--plan-only']) == 0
    assert calls == [['--plan-only']]


def test_main_freezes_plan_and_resumes_without_launching(plan, synthetic, tmp_path, monkeypatch):
    import channel_validation
    monkeypatch.setattr(channel_validation, 'require_validation', lambda *a: 'fixture')
    monkeypatch.setattr(runner, 'cpu_count', lambda: 4)
    source = tmp_path / 'input.json'; source.write_text(json.dumps(plan))
    validation = tmp_path / 'validation.json'; validation.write_text('{}')
    admissions = tmp_path / 'admissions.json'; admissions.write_text('{}')
    out = tmp_path / 'campaign'
    args = ['--plan', str(source), '--validation', str(validation), '--admissions', str(admissions),
            '--out', str(out), '--plan-only']
    assert runner.main(args) == 0
    frozen = (out / 'campaign.json').read_bytes()
    assert runner.main(['--out', str(out), '--resume', '--plan-only']) == 0
    assert (out / 'campaign.json').read_bytes() == frozen
    with pytest.raises(SystemExit):
        runner.main(['--out', str(out), '--resume', '--seeds', '4'])
    with pytest.raises(SystemExit):
        runner.main(['--out', str(out), '--resume', '--disk-budget-bytes', '99999999999'])
    (out / 'admissions.json').write_text('{"changed":true}')
    with pytest.raises(ValueError, match='evidence differs'):
        runner.main(['--out', str(out), '--resume', '--plan-only'])


def test_stale_aggregate_is_rebuilt_without_measurements(cell, monkeypatch):
    out, store = cell
    # An earlier budget stop published only missing rows.
    state = runner.inspect_cell(out)
    throughput.publish_aggregate(out, state['stores'], state['rows'], runner.time.monotonic() + 60)
    assert runner.aggregate_current(out, state)
    for c in store.plan['cells']:
        finish(store, c)
    state = runner.inspect_cell(out)
    assert not runner.aggregate_current(out, state)
    monkeypatch.setattr(throughput, 'execute_plans', lambda *a, **k: pytest.fail('measurement'))
    assert runner.run_cell(out, 2, 0, 3600) == 0
    assert runner.aggregate_current(out, runner.inspect_cell(out))


@pytest.mark.parametrize('lock_name', ['.throughput.lock', '0000-pactor1/.run.lock'])
def test_active_cell_cannot_be_inspected_as_finished(cell, lock_name):
    import portable
    out, _ = cell
    with (out / lock_name).open('a') as lock:
        portable.try_lock(lock)
        with pytest.raises(ValueError, match='active runner'):
            runner.inspect_cell(out)


def test_wall_budget_stops_admission_without_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, 'disk_allows', lambda *a: True)
    jobs = [dict(path='cell')]
    assert runner.schedule(tmp_path, jobs, cells=1, workers=1, budget=1000, floor=0,
                           wall=3600, deadline=runner.time.monotonic() + 3599,
                           popen=lambda *a, **k: pytest.fail('launch after budget')) == []
    assert jobs == [dict(path='cell')]


def test_old_partial_batch_report_does_not_hide_interrupted_new_report(cell, monkeypatch):
    out, store = cell
    state = runner.inspect_cell(out)
    _, batches = throughput.batch_jobs(state['stores'], state['manifest'])
    for index, batch in enumerate(batches):
        throughput.publish_batch(out, state['stores'], state['manifest'], index, batch, [],
                                 state['rows'], runner.time.monotonic() + 60)
    for c in store.plan['cells']:
        finish(store, c)
    state = runner.inspect_cell(out)
    assert state['recover'] == [0, 1]
    monkeypatch.setattr(throughput, 'execute_plans', lambda *a, **k: pytest.fail('measurement'))
    assert runner.run_cell(out, 2, 0, 3600) == 0
    assert runner.inspect_cell(out)['reported']
    assert len(list(out.glob('report-*/complete.json'))) == 4
    assert all(not (p / 'tx-a.f64le').exists() for c in store.plan['cells'] for p in store.attempts(c))


def test_disk_scan_tolerates_concurrent_pcm_pruning(tmp_path, monkeypatch):
    pcm = tmp_path / 'tx-a.f64le'; pcm.write_bytes(b'pruned')
    (tmp_path / 'retained.log').write_bytes(b'kept')
    original = Path.stat
    def during_prune(path, *args, **kwargs):
        if path == pcm:
            raise FileNotFoundError('removed by report publication')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'stat', during_prune)
    assert runner.bytes_used(tmp_path) == 4
