# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run a declared campaign in one local process tree."""
import argparse
from contextlib import ExitStack
from functools import partial
import json
import math
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time

from interop_ipc import cancellation, defer_termination
import portable
from interop_sweep import RunStore, digest, exclusive_json, verify_plan, EvidenceCache
from throughput_plan import CAMPAIGN, campaign_schedule, campaign_counts, build_plans

SCHEMA = 'hfinterop.campaign-runner/1'
GIB = 1024**3


def cpu_count():
    # Affinity respects a restricted Linux instance/cpuset.
    return max(1, len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity')
               else os.cpu_count() or 1)


def sizing(cells=None, workers=None, *, cpus=None):
    cpus = cpu_count() if cpus is None else cpus
    if any(type(v) is not int or v < 1 for v in (cpus, *[v for v in (cells, workers) if v is not None])):
        raise ValueError('positive integer concurrency required')
    if cells is None and workers is None:
        workers = min(2, cpus)
    if cells is None:
        cells = max(1, cpus // workers)
    if workers is None:
        workers = max(1, cpus // cells)
    if cells * workers > cpus:
        raise ValueError('sample-clocked sessions cannot oversubscribe available CPUs')
    return cells, workers


def definition(value, *, seeds=None, batch_cells=None, headroom_profile=None):
    required = {'schema', 'plan', 'settings', 'campaign', 'root_seed'}
    if not isinstance(value, dict) or set(value) != required or value['schema'] != SCHEMA or value['plan'] != CAMPAIGN:
        raise ValueError('campaign plan requires schema, plan, settings, campaign and root_seed')
    value = json.loads(json.dumps(value))
    for key, override in (('seeds', seeds), ('batch_cells', batch_cells), ('headroom_profile', headroom_profile)):
        if override is not None:
            value['campaign'][key] = override
    value['campaign'], _ = campaign_schedule(value['campaign'])
    root_seed = value['root_seed']
    if not isinstance(root_seed, str) or len(root_seed) != 32 or any(c not in '0123456789abcdef' for c in root_seed):
        raise ValueError('128-bit lowercase root_seed required')
    settings = value['settings']
    if not isinstance(settings, list) or not settings or any(not isinstance(s, str) for s in settings):
        raise ValueError('nonempty settings list required')
    if len(set(settings)) != len(settings):
        raise ValueError('duplicate setting')
    from ardop.contracts import KITS
    for setting in settings:
        try:
            protocol, kit, hz = setting.split(':')
            width = int(hz)
        except ValueError:
            raise ValueError('setting requires protocol:kit:Hz')
        if width < 1 or str(width) != hz or not (
            protocol == 'ardop1' and kit in KITS or
            protocol in ('pactor1', 'pactor3', 'pactor4') and kit == 'shrike' or
            protocol == 'pactor1' and kit == 'hf'
        ):
            raise ValueError('campaign runner requires an ARDOP or PACTOR setting')
    return value


def matrix(plan):
    # Condition-major order keeps protocols close together without assuming a matrix.
    return [dict(path=f'cell-{i:06d}', setting=setting, condition=condition)
            for i, (condition, setting) in enumerate(
                (c, s) for c in plan['campaign']['conditions'] for s in plan['settings'])]


def read_sealed(path, field='sha256'):
    value = json.loads(path.read_text())
    if value[field] != digest({k: v for k, v in value.items() if k != field}):
        raise ValueError(f'campaign manifest hash differs: {path.name}')
    return value


def seal(path, value):
    exclusive_json(path, value | dict(sha256=digest(value)))


def prepare_cell(root, job, plan, budget, validation, admissions):
    out = root / job['path']
    if (out / 'throughput-plan.json').exists():
        return
    protocol, kit, hz = job['setting'].split(':')
    declaration = plan['campaign'] | dict(conditions=[job['condition']])
    bundle = build_plans(CAMPAIGN,
        [dict(protocol=protocol, stations=[kit], pairs=[[kit, kit]], bandwidths_hz=[int(hz)])],
        disk_budget=budget, root_seed=plan['root_seed'], admissions=admissions, campaign=declaration)
    # Publish a complete frozen cell atomically, including after interrupted preflight.
    with tempfile.TemporaryDirectory(prefix='.prepare-', dir=root) as temporary:
        staging = Path(temporary) / 'cell'
        staging.mkdir()
        runs = []
        for i, subplan in enumerate(bundle['plans']):
            name = f'{i:04d}-{protocol}'
            RunStore(staging / name, subplan)
            runs.append(dict(path=name, plan_sha256=subplan['plan_sha256']))
        manifest = {k: v for k, v in bundle.items() if k != 'plans'}
        manifest.update(runs=runs, validation=validation,
                        timing_estimate=dict(supported=False, estimated_wall_seconds=None,
                                             blocked_reasons=['fresh platform timing not yet measured']))
        seal(staging / 'throughput-plan.json', manifest)
        staging.rename(out)


def inspect_cell(out):
    """Verify attempts, never recover/retry a measurement while inspecting it."""
    from throughput import batch_jobs
    stores = []
    with ExitStack() as stack:
        lock = stack.enter_context((out / '.throughput.lock').open('a'))
        try:
            portable.try_lock(lock)
        except BlockingIOError:
            raise ValueError('cell already has an active runner')
        manifest = read_sealed(out / 'throughput-plan.json')
        for run in manifest['runs']:
            if Path(run['path']).name != run['path']:
                raise ValueError('unsafe run path')
            lock = stack.enter_context((out / run['path'] / '.run.lock').open('a'))
            try:
                portable.try_lock(lock)
            except BlockingIOError:
                raise ValueError('cell run already has an active runner')
            plan = json.loads((out / run['path'] / 'plan.json').read_text())
            verify_plan(plan)
            if plan['plan_sha256'] != run['plan_sha256']:
                raise ValueError('manifest plan identity differs')
            store = RunStore(out / run['path'], plan, resume=True)
            stack.enter_context(store.verification())
            stores.append(store)
        jobs, batches = batch_jobs(stores, manifest)
        rows, finalized = {}, set()
        for store, cell in jobs:
            attempts = store.verified_attempts(cell, recover=False)
            key = (store, cell['cell_id'])
            rows[key] = store.row(cell, verified=attempts, publish_selection=False)
            events = store._cell_events(cell, include_files=False)
            if attempts and attempts[-1][2] and all(any(
                e['event'] in ('finished', 'interrupted') and e.get('attempt_id') == path.name
                for e in events) for path, _, _ in attempts):
                finalized.add(key)
        complete = set()
        expected = [{c['cell_id']: row_identity(rows[(s, c['cell_id'])]) for s, c in batch}
                    for batch in batches]
        for path in out.glob('report-*/complete.json'):
            receipt = json.loads(path.read_text())
            if receipt['plan_sha256'] != [s.plan['plan_sha256'] for s in stores]:
                raise ValueError('batch report plan identity differs')
            if all((path.parent / name).is_file() for name in
                   ('throughput.json', 'throughput.csv', 'observations.jsonl', 'summary.txt')):
                index = receipt['batch_index']
                if type(index) is not int or not 0 <= index < len(batches):
                    raise ValueError('batch report index outside frozen schedule')
                with (path.parent / 'observations.jsonl').open() as source:
                    observed = [json.loads(line) for line in source]
                if (len(observed) == len(expected[index]) and
                        {r['cell_id']: row_identity(r) for r in observed} == expected[index]):
                    complete.add(index)
        recover = [i for i, batch in enumerate(batches) if i not in complete and
                   all((s, c['cell_id']) in finalized for s, c in batch)]
        return dict(manifest=manifest, stores=stores, rows=rows, recover=recover,
                    finished=len(finalized) == len(jobs),
                    reported=all(i in complete for i in range(len(batches))))


def row_identity(row):
    return tuple(row.get(key) for key in ('attempt_id', 'infrastructure_status',
                                         'valid_protocol_observation', 'cleanup_status'))


def aggregate_current(out, state):
    expected = {r['cell_id']: row_identity(r) for r in state['rows'].values()}
    for marker in sorted(out.glob('aggregate-*/complete.json'), reverse=True):
        receipt = json.loads(marker.read_text())
        if receipt['plan_sha256'] != [s.plan['plan_sha256'] for s in state['stores']]:
            raise ValueError('aggregate plan identity differs')
        if not all((marker.parent / name).is_file() for name in
                   ('throughput.json', 'throughput.csv', 'observations.jsonl', 'summary.txt', 'timing.json')):
            continue
        with (marker.parent / 'observations.jsonl').open() as source:
            observed = [json.loads(line) for line in source]
        return len(observed) == len(expected) and {r['cell_id']: row_identity(r) for r in observed} == expected
    return False


def run_cell(out, workers, floor, wall):
    from throughput import main as throughput_main, report_only, publish_aggregate
    deadline = time.monotonic() + wall
    state = inspect_cell(out)
    if state['manifest']['blocked_reasons']:
        return 2
    if time.monotonic() >= deadline:
        return 1
    for index in state['recover']:
        if report_only(['--out', str(out), '--batch-index', str(index),
                        '--wall-budget-seconds', str(max(.001, min(deadline - time.monotonic(), 1800)))]):
            return 1
    if state['finished']:
        # report-only already publishes an aggregate; a crash can also leave just
        # the aggregate unfinished after every batch was sealed.
        if not aggregate_current(out, state):
            with (out / '.throughput.lock').open('a') as lock:
                portable.try_lock(lock)
                publish_aggregate(out, state['stores'], state['rows'], min(deadline, time.monotonic() + 1800))
        return 0 if all(r.get('valid_protocol_observation') and r.get('cleanup_status') == 'ok'
                        for r in state['rows'].values()) else 1
    remaining = deadline - time.monotonic()
    if remaining <= 1800:
        return 1
    return throughput_main(['--resume', '--out', str(out), '--workers', str(workers),
                            '--disk-budget-bytes', str(state['stores'][0].plan['disk_budget_bytes']),
                            '--free-floor-bytes', str(floor),
                            '--validation', str(out.parent / 'validation.json'),
                            '--wall-budget-seconds', str(remaining)])


def bytes_used(root):
    total = 0
    for path in root.rglob('*'):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue  # An independent cell may have just pruned its batch PCM.
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
    return total


def disk_allows(root, candidate, active, budget, floor):
    # Reserve whole matrix cells across independent throughput children; their
    # own admission checks enforce the finer session and batch reservations.
    remaining = sum(max(0, budget - bytes_used(path)) for path in [candidate, *active])
    return shutil.disk_usage(root).free >= floor + remaining


# A cell's cleanup must survive a console Ctrl-C: on Windows only its own group keeps the
# console's events away and lets terminate() ask instead of kill. POSIX cells stay in this group.
CELL = partial(portable.spawn, own_group=portable.WINDOWS)


def schedule(root, pending, *, cells, workers, budget, floor, wall, deadline=None, popen=CELL):
    active = {}
    stopped = False
    codes = []
    with cancellation():
        try:
            while pending or active:
                while pending and len(active) < cells and not stopped:
                    out = root / pending[0]['path']
                    if deadline is not None and time.monotonic() + wall > deadline:
                        stopped = True
                        print('Campaign wall budget: draining active cells.', flush=True)
                        break
                    if not disk_allows(root, out, [a[0] for a in active.values()], budget, floor):
                        if active:
                            break  # Pruning may release this reservation after a cell finishes.
                        stopped = True
                        print('Campaign disk floor: no new cell fits.', flush=True)
                        break
                    with defer_termination():
                        log = (root / (out.name + '.log')).open('ab')
                        try:
                            proc = popen([sys.executable, str(Path(__file__).resolve()), '_cell',
                                          str(out), str(workers), str(floor), str(wall)],
                                         stdout=log, stderr=log)
                        except BaseException:
                            log.close()
                            raise
                        active[proc] = (out, log)
                        pending.pop(0)
                    print(f'Launched {out.name}', flush=True)
                for proc, (out, log) in list(active.items()):
                    code = proc.poll()
                    if code is not None:
                        proc.wait()
                        log.close()
                        del active[proc]
                        codes.append(code)
                        print(f'Finished {out.name}: exit {code}', flush=True)
                if stopped and not active:
                    break
                if active:
                    time.sleep(.1)
        finally:
            # Throughput's SIGTERM handler drains/reaps its own process groups.
            # Keep ownership until every child has finished that cleanup.
            with defer_termination():
                for proc in active:
                    if proc.poll() is None:
                        portable.terminate(proc)
                for proc, (_, log) in active.items():
                    proc.wait()
                    log.close()
    return codes


def final_report(root, jobs, deadline):
    from throughput_report import export
    from throughput import next_generation
    rows = {}
    finished = True
    all_valid = True
    outcomes = []
    for job in jobs:
        if time.monotonic() >= deadline:
            raise TimeoutError('campaign reporting allowance exhausted')
        state = inspect_cell(root / job['path'])
        finished &= state['finished'] and state['reported']
        valid = all(r.get('valid_protocol_observation') and r.get('cleanup_status') == 'ok'
                    for r in state['rows'].values())
        all_valid &= valid
        outcomes.append(dict(path=job['path'], finished=state['finished'], reported=state['reported'], valid=valid))
        for row in state['rows'].values():
            # Clean controls are repeated by each invocation but are not new
            # independent seeds. Plan-derived IDs differ; compare conditions and
            # keep the first declared observation once.
            identity = digest({k: v for k, v in row['condition'].items() if k != 'cell_id'})
            rows.setdefault(identity, row)
    directory = root / f'summary-{next_generation(root, "summary-"):06d}'
    export(directory, list(rows.values()), deadline=deadline, evidence_cache=EvidenceCache())
    ok = finished and all_valid
    exclusive_json(directory / 'complete.json', dict(campaign_sha256=read_sealed(root / 'campaign.json')['sha256'],
                                                    all_cells_finished=finished, successful=ok, cells=outcomes))
    print(f'Summary: {directory / "summary.txt"}', flush=True)
    return 0 if ok else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, help='JSON matrix declaration; frozen on first invocation.')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--validation', type=Path)
    parser.add_argument('--admissions', type=Path)
    parser.add_argument('--seeds', type=int)
    parser.add_argument('--batch-cells', type=int)
    parser.add_argument('--headroom-profile')
    parser.add_argument('--concurrent-cells', type=int)
    parser.add_argument('--workers-per-cell', type=int)
    parser.add_argument('--disk-budget-bytes', type=int, help='Per matrix cell; default 20,000,000,000.')
    parser.add_argument('--free-floor-bytes', type=int, default=10 * GIB)
    parser.add_argument('--cell-wall-budget-seconds', type=float, default=3600)
    parser.add_argument('--wall-budget-seconds', type=float, help='Whole invocation, including final report reserve.')
    parser.add_argument('--report-budget-seconds', type=float, default=1800)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--plan-only', action='store_true')
    args = parser.parse_args(argv)
    cells, workers = sizing(args.concurrent_cells, args.workers_per_cell)
    if args.free_floor_bytes < 0 or (args.disk_budget_bytes is not None and args.disk_budget_bytes < 1):
        parser.error('nonnegative disk floor and positive disk budget required')
    for value in (args.cell_wall_budget_seconds, args.report_budget_seconds, args.wall_budget_seconds):
        if value is not None and (not math.isfinite(value) or value <= 0):
            parser.error('positive finite wall budgets required')
    if args.cell_wall_budget_seconds <= 1800:
        parser.error('cell wall budget must exceed the existing 1800 second report allowance')
    if args.wall_budget_seconds is not None and args.wall_budget_seconds <= args.report_budget_seconds:
        parser.error('campaign wall budget must exceed report reserve')
    began = time.monotonic()
    root = args.out.resolve()
    if args.resume:
        if args.admissions or args.validation or any(v is not None for v in (args.seeds, args.batch_cells, args.headroom_profile)):
            parser.error('resume uses frozen receipts, seeds, batches and headroom')
        saved = read_sealed(root / 'campaign.json')
        plan = definition(saved['definition'])
        if args.plan and definition(json.loads(args.plan.read_text())) != plan:
            parser.error('resume plan differs from frozen campaign')
        budget = saved['disk_budget_bytes']
        if args.disk_budget_bytes is not None and args.disk_budget_bytes != budget:
            parser.error('resume disk budget differs from frozen campaign')
    else:
        if not args.plan or not args.validation or not args.admissions:
            parser.error('new campaign requires --plan, --validation and --admissions')
        plan = definition(json.loads(args.plan.read_text()), seeds=args.seeds,
                          batch_cells=args.batch_cells, headroom_profile=args.headroom_profile)
        budget = args.disk_budget_bytes if args.disk_budget_bytes is not None else 20_000_000_000
    jobs = matrix(plan)
    declaration, expanded = campaign_schedule(plan['campaign'] | dict(conditions=[plan['campaign']['conditions'][0]]))
    minimum = campaign_counts(declaration, expanded, 1)['minimum_disk_bytes']
    if budget < minimum:
        parser.error(f'per-cell disk budget below plan reservation: {minimum}')
    if not args.resume:
        from channel_validation import require_validation
        validation = require_validation(args.validation, True)
        admissions = json.loads(args.admissions.read_text())
        root.mkdir(parents=True, exist_ok=False)
        exclusive_json(root / 'validation.json', json.loads(args.validation.read_text()))
        exclusive_json(root / 'admissions.json', admissions)
        seal(root / 'campaign.json', dict(schema=SCHEMA, definition=plan, disk_budget_bytes=budget, jobs=jobs,
                                       admissions_sha256=digest(admissions),
                                       validation_sha256=digest(json.loads(args.validation.read_text()))))
    with (root / '.campaign.lock').open('a') as lock:
        try:
            portable.try_lock(lock)
        except BlockingIOError:
            raise ValueError('campaign already has an active runner')
        saved = read_sealed(root / 'campaign.json')
        if saved['jobs'] != jobs:
            raise ValueError('frozen matrix differs from plan')
        from channel_validation import require_validation
        validation = require_validation(root / 'validation.json', True)
        admissions = json.loads((root / 'admissions.json').read_text())
        if (digest(admissions) != saved['admissions_sha256'] or
                digest(json.loads((root / 'validation.json').read_text())) != saved['validation_sha256']):
            raise ValueError('frozen campaign evidence differs')
        pending, blocked = [], []
        for job in jobs:
            prepare_cell(root, job, plan, budget, validation, admissions)
            state = inspect_cell(root / job['path'])
            blocked.extend(state['manifest']['blocked_reasons'])
            if not state['finished'] or not state['reported'] or not aggregate_current(root / job['path'], state):
                pending.append(job)
        print(json.dumps(dict(matrix_cells=len(jobs), pending=len(pending), concurrent_cells=cells,
                              workers_per_cell=workers, minimum_cell_bytes=minimum,
                              disk_budget_bytes=budget, free_floor_bytes=args.free_floor_bytes,
                              blocked_reasons=sorted(set(blocked)))), flush=True)
        if blocked:
            return 2
        if args.plan_only:
            return 0
        deadline = began + args.wall_budget_seconds if args.wall_budget_seconds else None
        schedule(root, pending, cells=cells, workers=workers, budget=budget,
                 floor=args.free_floor_bytes, wall=args.cell_wall_budget_seconds,
                 deadline=deadline - args.report_budget_seconds if deadline else None)
        try:
            return final_report(root, jobs, min(deadline or float('inf'), time.monotonic() + args.report_budget_seconds))
        except TimeoutError:
            print('Campaign reporting allowance exhausted; resume to publish the summary.', flush=True)
            return 1


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '_cell':
        raise SystemExit(run_cell(Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), float(sys.argv[5])))
    raise SystemExit(main())
