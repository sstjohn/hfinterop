# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded independent cell processes; one parent owns all durable run writes."""
from contextlib import ExitStack
import fcntl
import heapq
from functools import lru_cache
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import sys
import time
from interop_ipc import cancellation, defer_termination, wait_unreaped, retire_process
from interop_kit import CAPS
from interop_sweep import digest, exclusive_json, reservation


def default_workers():return max(1,(os.cpu_count() or 1)//2)


@lru_cache(maxsize=1)
def machine():
    model=platform.machine()
    if sys.platform=='darwin':model=subprocess.check_output(['sysctl','-n','hw.model'],text=True).strip()
    import numpy,scipy
    return dict(model=model,os=platform.platform(),cores=os.cpu_count(),python=platform.python_version(),
                numpy=numpy.__version__,scipy=scipy.__version__)


def timing_key(descriptor):return digest(dict(endpoint=descriptor,platform=machine()))


def timing_receipt(rows):
    kits={}
    for r in rows:
        if r.get('infrastructure_status')!='ok' or r.get('simulated_samples',0)<=0:continue
        c=r['condition'];factor=r['elapsed_wall_seconds']/(r['simulated_samples']/48000)
        for name,d in zip((c['a'],c['b']),c['resolved']['endpoints']):
            key=timing_key(d)
            kit=kits.setdefault(key,dict(kit=name,endpoint_sha256=digest(d),factors=[],measurements=[]))
            measurement=dict(cell_id=c.get('cell_id'),wall_seconds=r['elapsed_wall_seconds'],simulated_samples=r['simulated_samples'])
            if measurement not in kit['measurements']:kit['factors'].append(factor);kit['measurements'].append(measurement)
    body=dict(schema='hfinterop.throughput-timing/1',machine=machine(),kits=kits)
    return body|dict(sha256=digest(body))


def estimate(cells,receipt,*,workers,overhead=1800):
    if workers<1:raise ValueError('positive worker count required')
    reasons=[];costs=[]
    if receipt and (receipt.get('sha256')!=digest({k:v for k,v in receipt.items() if k!='sha256'}) or receipt.get('machine')!=machine()):
        reasons.append('timing receipt identity/platform differs');receipt=None
    for c in cells:
        factors=[]
        for d in c['resolved']['endpoints']:
            evidence=(receipt or {}).get('kits',{}).get(timing_key(d))
            if evidence and evidence['factors']:factors.append(max(evidence['factors']))
            else:reasons.append('no matching measured wall/simulated factor for '+digest(d))
        if len(factors)==2:costs.append(c['resolved']['capture_samples']/48000*max(factors))
    if reasons:return dict(estimated_wall_seconds=None,supported=False,blocked_reasons=sorted(set(reasons)),workers=workers)
    loads=[0.]*workers
    for cost in costs:heapq.heapreplace(loads,loads[0]+cost)
    return dict(estimated_wall_seconds=max(loads)+overhead,supported=True,workers=workers,
                overhead_seconds=overhead,method='maximum measured endpoint factor; plan-order bounded workers',
                measured_factors_are_estimates=True)


def execute_plans(stores,validation,*,workers=None,wall_budget=25200,report_reserve=1800,resume=False):
    from sweep_runner import base_row,process_identity
    workers=default_workers() if workers is None else workers
    if not 1<=workers<=max(1,os.cpu_count() or 1):raise ValueError('worker count outside 1..CPU count')
    if wall_budget<=report_reserve:raise ValueError('wall budget cannot reserve reporting')
    started=time.monotonic();active=[];stop=False;rows=[]
    disk_budget=min(s.plan['disk_budget_bytes'] for s in stores)
    def bytes_used(root):return sum(p.stat().st_size for p in root.rglob('*') if p.is_file())
    with ExitStack() as stack:
        stack.enter_context(cancellation())
        for store in stores:
            lock=stack.enter_context((store.root/'.run.lock').open('a'))
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise ValueError('run directory already has an active runner')
        todo=iter((s,c) for s in stores for c in s.plan['cells'])
        pending=None;exhausted=False
        try:
            while active or not exhausted:
                while not exhausted and not stop and len(active)<workers:
                    if pending is None:
                        try:pending=next(todo)
                        except StopIteration:exhausted=True;break
                    store,cell=pending
                    if store.selected(cell) or (store.attempts(cell) and not resume):pending=None;continue
                    if any(final and row.get('infrastructure_status')=='not-applicable' for _,row,final in store.verified_attempts(cell)):
                        pending=None;continue
                    limit=cell['resolved']['deadlines']['wall_seconds']
                    if time.monotonic()-started+limit+report_reserve>wall_budget:
                        stop=True;break
                    need=reservation(cell)
                    used=sum(bytes_used(s.root) for s in stores)
                    reserved=sum(max(0,a['reservation']-bytes_used(a['attempt'])) for a in active)
                    if used+reserved+need>disk_budget or reserved+need>shutil.disk_usage(store.root).free:
                        if active:break
                        store.log(dict(event='storage-exhausted',cell_id=cell['cell_id'],needed_bytes=need));stop=True;break
                    attempt=store.begin(cell);pending=None
                    if attempt is None:continue
                    worker_root=attempt/'worker';worker_root.mkdir()
                    control=store.root/'.workers'/attempt.name;control.mkdir(parents=True)
                    exclusive_json(control/'input.json',dict(cell=cell,directory=str(attempt),validation=validation))
                    env=os.environ|{k:'1' for k in CAPS}|dict(HFINTEROP_GROUP_WORKER='1',NUMBA_NUM_THREADS='1',RAYON_NUM_THREADS='1')
                    with defer_termination():
                        log=(worker_root/'worker.log').open('xb')
                        proc=subprocess.Popen([sys.executable,str(Path(__file__).with_name('throughput_worker.py')),str(control)],
                                stdout=log,stderr=log,env=env,start_new_session=True)
                        item=dict(store=store,cell=cell,attempt=attempt,control=control,process=proc,log=log,
                                  began=time.monotonic(),reservation=need,limit=limit,terminated=None)
                        active.append(item)
                        exclusive_json(worker_root/'process.json',dict(pid=proc.pid,process_group=proc.pid,start_identity=process_identity(proc.pid)))
                for a in active[:]:
                    proc=a['process'];done=wait_unreaped(proc.pid,0);now=time.monotonic()
                    if not done and now-a['began']>=max(0,a['limit']-10) and a['terminated'] is None:
                        proc.send_signal(signal.SIGTERM);a['terminated']=now
                    if not done and (a['terminated'] is None or now-a['terminated']<10):continue
                    with defer_termination():
                        cleanup=retire_process(proc,grace=0);a['log'].close()
                        result_path=a['control']/'output.json'
                        if result_path.exists():result=json.loads(result_path.read_text())
                        else:result=base_row(a['cell'],validation)|dict(infrastructure_status='ipc-watchdog' if a['terminated'] else 'adapter-crash',reason='cell worker ended without a result')
                        if a['terminated']:result.update(valid_protocol_observation=False,infrastructure_status='ipc-watchdog')
                        if cleanup.get('error') or cleanup.get('live_processes'):result.update(cleanup_status='failed',valid_protocol_observation=False)
                        # Process receipt/log are complete now; hash them in the sole writer.
                        result.pop('artifacts',None)
                        a['store'].finish(a['cell'],a['attempt'],result);rows.append(result);active.remove(a)
                if stop:exhausted=True
                if active:time.sleep(.01)  # wait for compute; never advance or pace a sample clock
        except KeyboardInterrupt:
            stop=True
        finally:
            with defer_termination():
                for a in active:
                    cleanup=retire_process(a['process'],grace=2);a['log'].close()
                    row=base_row(a['cell'],validation)|dict(infrastructure_status='cancelled',reason='operator interrupted cell worker',cleanup_status='failed' if cleanup.get('error') else 'ok')
                    a['store'].finish(a['cell'],a['attempt'],row)
    return rows
