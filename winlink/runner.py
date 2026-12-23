# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Clean transfers, routing, calibration, then trials."""
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import numpy as np

from interop_ipc import cancellation, defer_termination, retire_process, wait_unreaped
from interop_kit import CAPS, sha256
from interop_sweep import append_journal, exclusive_json, read_journal
from winlink.plan import verify

HERE = Path(__file__).resolve().parent
ROUTING_TOLERANCE = 1e-6


def following(names):
    return max((int(n) for n in names), default=-1)+1


class Store:
    def __init__(self, root):
        self.root = Path(root)

    @classmethod
    def create(cls, root, plan):
        store = cls(root)
        store.root.mkdir(parents=True, exist_ok=False)
        exclusive_json(store.root/'plan.json', plan)
        return store

    def plan(self, *, check=True):
        plan = json.loads((self.root/'plan.json').read_text())
        return verify(plan) if check else plan

    def log(self, **row):
        append_journal(self.root/'ledger.jsonl', row)

    def ledger(self):
        return read_journal(self.root/'ledger.jsonl')

    def finished(self, control):
        control = Path(control)
        self.log(event='finished', kind=control.parents[1].name, trial=control.parent.name, attempt=control.name,
                 result_sha256=sha256(control/'result.json'))

    def adopt(self):
        known = {(r['kind'], r['trial'], r['attempt']) for r in self.ledger() if r['event'] == 'finished'}
        for path in sorted(self.root.glob('*/*/[0-9]*/result.json')):
            control = path.parent
            if (control.parents[1].name, control.parent.name, control.name) not in known:
                self.finished(control)

    def audit(self, name, kind='trials'):
        rows = [r for r in self.ledger() if r.get('kind') == kind and r.get('trial') == name]
        started = {r['attempt'] for r in rows if r['event'] == 'started'}
        ended = {}
        for r in rows:
            if r['event'] == 'finished':
                ended.setdefault(r['attempt'], r['result_sha256'])
        here = {p.name: p/'result.json' for p in (self.root/kind/name).glob('[0-9]*')}
        if set(here) != started:
            return 'attempts were added or removed outside hfinterop'
        for attempt, result in here.items():
            if not result.exists() and attempt in ended:
                return 'a result was removed'
            if result.exists() and attempt not in ended:
                return 'a result is missing from the ledger'
            if result.exists() and sha256(result) != ended[attempt]:
                return 'a result was changed'
        return None

    def attempts(self, name, kind='trials'):
        rows = []
        for path in sorted((self.root/kind/name).glob('[0-9]*')):
            result = path/'result.json'
            rows.append((path, json.loads(result.read_text()) if result.exists() else None))
        return rows

    def selected(self, name, kind='trials'):
        return next(((p, r) for p, r in self.attempts(name, kind) if r and r['valid']), (None, None))

    def begin(self, plan, trial, kind='trials'):
        base = self.root/kind/trial['trial']
        control = base/f'{following(p.name for p in base.glob("[0-9]*")):03d}'
        control.mkdir(parents=True)
        self.log(event='started', kind=kind, trial=trial['trial'], attempt=control.name)
        exclusive_json(control/'input.json', dict(plan=plan, trial=trial))
        return control


def execute(store, plan, trials, *, workers, deadline=None, report=print, kind='trials'):
    store.adopt()
    script = HERE/dict(trials='trial.py', pilots='trial.py', integration='integration.py')[kind]
    todo, active, done = list(trials), [], []
    env = os.environ | {k: '1' for k in CAPS} | dict(
        HFINTEROP_GROUP_WORKER='1', NUMBA_NUM_THREADS='1', RAYON_NUM_THREADS='1')
    try:
        while todo or active:
            late = deadline is not None and time.monotonic() >= deadline
            if late:
                todo = []
            while todo and len(active) < workers:
                trial = todo.pop(0)
                control = store.begin(plan, trial, kind)
                with defer_termination():
                    log = (control/'worker.log').open('xb')
                    process = subprocess.Popen([sys.executable, str(script), str(control)], stdout=log,
                                               stderr=log, env=env, start_new_session=True)
                    active.append(dict(trial=trial, control=control, process=process, log=log, began=time.monotonic()))
            for item in active[:]:
                process = item['process']
                ended = wait_unreaped(process.pid, 0)
                over = time.monotonic()-item['began'] > plan['wall_seconds']+300 or late
                if not ended and not over:
                    continue
                if not ended:
                    process.send_signal(signal.SIGTERM)
                with defer_termination():
                    retire_process(process, grace=0 if ended else 10)
                    item['log'].close()
                active.remove(item)
                path = item['control']/'result.json'
                name = item['trial']['trial']
                if path.exists():
                    store.adopt()
                    row = json.loads(path.read_text())
                    done.append(name)
                    seconds = row.get('completion_seconds')
                    report(f'{name}: {row.get("outcome") or (row["infrastructure"] if not row["valid"] else "finished")}'
                           + (f' in {seconds:.1f} s' if seconds else '')
                           + ('' if row['valid'] else f' (not counted: {row.get("detail")})'))
                else:
                    report(f'{name}: interrupted')
            time.sleep(.05)
    finally:
        for item in active:
            with defer_termination():
                retire_process(item['process'], grace=5)
                item['log'].close()
    return done


def transmit_audio(store, plan):
    from winlink.calibrate import keyed_audio
    audio = {}
    for trial in plan['clean']:
        path, _ = store.selected(trial['trial'])
        audio[trial['sender']] = {s: keyed_audio([np.fromfile(path/'evidence'/f'tx-{s.lower()}.f64le', '<f8')]) for s in 'AB'}
    return audio


def routing(store, plan):
    from winlink.channel import bench
    from winlink.trial import horizon
    rows = []
    for trial in plan['clean']:
        path, _ = store.selected(trial['trial'])
        audio = {k: np.fromfile(path/'evidence'/(k+'.f64le'), '<f8') for k in ('tx-a', 'tx-b', 'rx-a', 'rx-b')}
        pair = bench('WGN', 0, seed=plan['root_seed'], replicate=trial['replicate'],
                     horizon=horizon(trial['deadline_seconds']), noise=False, backend=plan['backend'])
        worst = dict(a=0., b=0.)
        for i in range(0, len(audio['tx-a']), 480):
            heard = pair.advance(audio['tx-a'][i:i+480], audio['tx-b'][i:i+480])
            for side, x in zip('ab', heard):
                worst[side] = max(worst[side], float(np.max(np.abs(x-audio['rx-'+side][i:i+480]))))
        pair.close()
        keyed = {s: int(np.count_nonzero(audio['tx-'+s])) for s in 'ab'}
        rows.append(dict(trial=trial['trial'], sender=trial['sender'], largest_difference=worst, keyed_samples=keyed,
                         passed=max(worst.values()) < ROUTING_TOLERANCE and min(keyed.values()) > 0))
    return dict(rows=rows, passed=all(r['passed'] for r in rows))


def pilots(store, plan, bench, *, workers, report):
    from winlink.calibrate import cell_name
    todo = []
    for t in plan['pilots']:
        if store.selected(t['trial'], 'pilots')[1] is None:
            todo.append(dict(t, trim_db=bench.trims('A', t['profile'])))
    if todo:
        report(f'{len(todo)} pilot transfers for the level in each cell, not scored')
        execute(store, plan, todo, workers=workers, report=report, kind='pilots')
    levels = {}
    for t in plan['pilots']:
        _, row = store.selected(t['trial'], 'pilots')
        if row is None:
            raise ValueError(f'{t["trial"]} has no result; run again')
        sends, answers = (row['transmit'][s]['level_db'] for s in 'AB')
        if sends is None or answers is None:
            report(f'{t["trial"]}: one station never keyed; the clean transfer\'s level stands')
            continue
        levels[cell_name(t['profile'], t['snr_db'])] = dict(sends=sends, answers=answers)
    return levels


def prepare(store, plan, *, workers, report=print, calibrate=True):
    clean = dict(plan, keep_audio=True)
    missing = [t for t in plan['clean'] if store.selected(t['trial'])[1] is None]
    if missing:
        report('Clean transfer in each direction')
        execute(store, clean, missing, workers=min(workers, 2), report=report)
    for trial in plan['clean']:
        _, row = store.selected(trial['trial'])
        if row is None or row['verified_bytes'] != trial['payload_bytes']:
            raise ValueError(f'{trial["trial"]}: the clean transfer did not verify; fix that before scoring')
    if not calibrate:
        return None
    path = store.root/'calibration.json'
    if not path.exists():
        report('Channel routing and calibration')
        from winlink import calibrate as measure
        points = list(dict.fromkeys((t['profile'], t['snr_db']) for t in plan['trials']))
        checked = routing(store, plan)
        bench = measure.Calibration(transmit_audio(store, plan), seed=plan['root_seed'], backend=plan['backend'])
        bench.measure(list(dict.fromkeys(p for p, _ in points)), workers)
        value = bench.finish(points, pilots(store, plan, bench, workers=workers, report=report))
        value.update(plan_sha256=plan['plan_sha256'], routing=checked, passed=value['passed'] and checked['passed'])
        exclusive_json(path, value)
        store.log(event='calibrated', sha256=sha256(path))
    value = json.loads(path.read_text())
    if value['plan_sha256'] != plan['plan_sha256']:
        raise ValueError('calibration belongs to another plan')
    if not value['routing']['passed']:
        raise ValueError('audio reached a receiver without passing through the channel')
    return value


@contextmanager
def alone(store):
    with ExitStack() as stack:
        stack.enter_context(cancellation())
        lock = stack.enter_context((store.root/'.run.lock').open('a'))
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('this run already has an active runner')
        yield


def run(store, plan, *, workers=1, limit=None, budget=None, report=print):
    from winlink.calibrate import cell_name
    began = time.monotonic()
    with alone(store):
        calibration = prepare(store, plan, workers=workers, report=report)
        good = {(p['profile'], p['snr_db']) for p in calibration['points'] if p['passed']}
        todo = []
        for trial in plan['trials']:
            if store.selected(trial['trial'])[1] is not None:
                continue
            if problem := store.audit(trial['trial']):
                report(f'{trial["trial"]}: not run again, {problem}')
                continue
            if (trial['profile'], trial['snr_db']) not in good:
                report(f'{trial["trial"]}: skipped, its point is not calibrated')
                continue
            trims = calibration['trims'][trial['sender']][cell_name(trial['profile'], trial['snr_db'])]
            todo.append(dict(trial, trim_db=[trims['A->B'], trims['B->A']]))
        if limit is not None:
            todo = todo[:limit]
        report(f'{len(todo)} trials to run, {workers} at a time')
        execute(store, plan, todo, workers=workers, report=report,
                deadline=began+budget if budget else None)
