# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Whole-worker CPU receipts and matched report denominators."""
import csv
import json
import os
import signal
import subprocess
import sys
from types import SimpleNamespace as NS

import pytest

import interop_ipc as ipc
import throughput_execution as execution
from throughput_checks import admissible_comparison_rows


@pytest.mark.skipif(not hasattr(os,'wait4'),reason='wait4 unavailable')
@pytest.mark.parametrize('own_group',[False,True],ids=['direct','needs_ps'])
def test_wait4_includes_short_lived_child(monkeypatch,own_group):
    child='import time; start=time.process_time()\nwhile time.process_time()-start<.15: pass\nprint(time.process_time()-start)'
    worker=f'import subprocess,sys; subprocess.run([sys.executable,"-c",{child!r}],check=True)'
    process=subprocess.Popen([sys.executable,'-c',worker],stdout=subprocess.PIPE,text=True,start_new_session=True)
    wait4=os.wait4;reaps=[]
    def counted(pid,options):
        reaps.append(pid)
        return wait4(pid,options)
    monkeypatch.setattr(os,'wait4',counted)
    try:
        assert ipc.wait_unreaped(process.pid,10)
        cleanup=ipc.retire_process(process,own_group=own_group,grace=0,reap=execution.reap_worker)
        receipt=execution.cpu_receipt(process,cleanup,dict(cleanup_status='ok',workers={}))
        burn=float(process.stdout.read())
        assert receipt['cpu_complete'] and receipt['cpu_reason'] is None
        assert receipt['cpu_user_seconds']+receipt['cpu_system_seconds']>burn>=.15
        assert process.returncode==0
        assert ipc.retire_process(process,own_group=own_group,reap=execution.reap_worker)==cleanup
        assert reaps==[process.pid]
    finally:
        if process.returncode is None:
            os.kill(process.pid,signal.SIGKILL)
            process.wait()
        process.stdout.close()


@pytest.mark.parametrize('cleanup,row,returncode,reason',[
    ({'error':'worker left a live process group'}, {'cleanup_status':'ok'},0,'parent cleanup'),
    ({'live_processes':1}, {'cleanup_status':'ok'},0,'parent cleanup'),
    ({},None,0,'evidence missing'),
    ({},{'cleanup_status':'failed'},0,'worker cleanup incomplete'),
    ({},{'cleanup_status':'ok'},-9,'descendant reaping'),
    ({},{'cleanup_status':'ok','workers':{'A':{'error':'already reaped'}}},0,'A cleanup'),
    ({},{'cleanup_status':'ok','workers':{'B':{'returncode':-15,'cleanup_status':'ok'}}},0,'B cleanup'),
])
def test_incomplete_receipt_is_null(cleanup,row,returncode,reason):
    process=NS(returncode=returncode,_cpu_usage=NS(ru_utime=1.,ru_stime=.5))
    receipt=execution.cpu_receipt(process,cleanup,row)
    assert not receipt['cpu_complete'] and reason in receipt['cpu_reason']
    assert receipt['cpu_user_seconds'] is receipt['cpu_system_seconds'] is None


def test_unsupported_platform_reaps_without_a_measurement(monkeypatch):
    monkeypatch.delattr(os,'wait4',raising=False)
    waits=[]
    process=NS(wait=lambda **kw:waits.append(kw))
    execution.reap_worker(process,timeout=5)
    assert waits==[{'timeout':5}]
    assert execution.cpu_receipt(process,{},None)==dict(cpu_user_seconds=None,cpu_system_seconds=None,
        cpu_complete=False,cpu_reason='unsupported-platform')


def test_bounded_reap_keeps_running_child_owned(monkeypatch):
    monkeypatch.setattr(ipc,'wait_unreaped',lambda *a:False)
    process=NS(pid=123,args=['worker'],returncode=None)
    with pytest.raises(subprocess.TimeoutExpired):execution.reap_worker(process,timeout=0)
    assert process.returncode is None and not hasattr(process,'_cpu_usage')
    assert not execution.cpu_receipt(process,{},None)['cpu_complete']


@pytest.mark.parametrize('exception',[RuntimeError,KeyboardInterrupt])
def test_constructor_cleanup_failure_reaches_receipt(admissible_comparison_rows,monkeypatch,tmp_path,exception):
    import throughput_runner as runner
    cell=admissible_comparison_rows[0]['condition']
    cell['capability']['status']='ready'
    def failed(*a):
        error=exception('failed constructor')
        error.cleanup_status='failed'
        raise error
    monkeypatch.setattr(runner,'endpoint_class',lambda d:failed)
    monkeypatch.setattr(runner,'revalidate',lambda c:None)
    monkeypatch.setattr(runner,'demand_defect',lambda *a:None)
    row=runner.observe(cell,tmp_path,'fixture')
    assert row['cleanup_status']=='failed'
    process=NS(returncode=0,_cpu_usage=NS(ru_utime=1.,ru_stime=.5))
    assert execution.cpu_receipt(process,{},row)['cpu_reason']=='worker cleanup incomplete'


@pytest.mark.parametrize('suspended',[False,True])
def test_observation_names_host_suspension(admissible_comparison_rows,monkeypatch,tmp_path,suspended):
    import throughput_runner as runner
    from interop_ipc import HostSuspended
    cell=admissible_comparison_rows[0]['condition']
    cell['capability']['status']='ready'
    def stalled(*a):raise (HostSuspended if suspended else TimeoutError)('adapter IPC watchdog')
    monkeypatch.setattr(runner,'endpoint_class',lambda d:stalled)
    monkeypatch.setattr(runner,'revalidate',lambda c:None)
    monkeypatch.setattr(runner,'demand_defect',lambda *a:None)
    row=runner.observe(cell,tmp_path,'fixture')
    assert row['infrastructure_status']==('host-suspended' if suspended else 'ipc-watchdog')
    assert not row['valid_protocol_observation']


@pytest.mark.parametrize('mode',['normal','timeout','suspended','forced','cancel','cancel-with-evidence'])
def test_execution_finalizes_one_receipt(monkeypatch,tmp_path,mode):
    import sweep_runner
    cell={'cell_id':'cell','resolved':{'deadlines':{'wall_seconds':11}}}
    saved=[]
    attempt=tmp_path/'attempt'
    def begin(cell):attempt.mkdir();return attempt
    store=NS(root=tmp_path,plan={'disk_budget_bytes':10**9,'cells':[cell]},
        selected=lambda c:False,attempts=lambda c:[],verified_attempts=lambda c:[],begin=begin,
        finish=lambda c,p,r:saved.append(r.copy()))
    process=NS(pid=123,args=['worker'],returncode=None)
    dead=mode=='normal';interrupted=False;clock=0.;reaps=[];signals=[]
    output=tmp_path/'.workers'/'attempt'/'output.json'
    def evidence():
        from throughput_cpu import endpoint_cpu_fields
        receipts={side:dict(seconds=seconds,complete=True,reason=None) for side,seconds in (('A',.1),('B',.2))}
        output.write_text(json.dumps(dict(cleanup_status='ok',workers={},infrastructure_status='ok')|endpoint_cpu_fields(receipts)))
    def spawn(*a,**kw):
        if dead or mode=='cancel-with-evidence':evidence()
        return process
    def now():
        nonlocal clock
        clock+=1
        return clock
    def ready(*a):
        nonlocal interrupted
        if mode.startswith('cancel') and not interrupted:
            interrupted=True
            raise KeyboardInterrupt
        return dead
    def kill(pid,sig):
        nonlocal dead
        signals.append(sig)
        if mode!='forced' or sig==signal.SIGKILL:dead=True
        if mode in ('timeout','suspended'):evidence()
    def reap(pid,options):
        assert dead and process.returncode is None
        reaps.append(pid)
        status=signal.SIGKILL if mode=='forced' else signal.SIGTERM if mode.startswith('cancel') else 0
        return pid,status,NS(ru_utime=.7,ru_stime=.2)
    monkeypatch.setattr(sweep_runner,'base_row',lambda *a:dict(cleanup_status='ok'))
    monkeypatch.setattr(sweep_runner,'process_identity',lambda pid:'synthetic')
    monkeypatch.setattr(execution,'reservation',lambda c:1)
    monkeypatch.setattr(subprocess,'Popen',spawn)
    monkeypatch.setattr(execution.time,'monotonic',now)
    monkeypatch.setattr(execution.time,'sleep',lambda t:None)
    monkeypatch.setattr(execution,'wait_unreaped',ready)
    monkeypatch.setattr(ipc,'wait_unreaped',lambda *a:dead)
    monkeypatch.setattr(ipc,'live_group_members',lambda pid:[] if dead else [pid])
    monkeypatch.setattr(os,'kill',kill)
    monkeypatch.setattr(os,'killpg',kill)
    monkeypatch.setattr(os,'wait4',reap,raising=False)
    if mode=='suspended':
        # The wall clock moves 270 s apart from the monotonic one while the worker runs.
        monkeypatch.setattr(execution,'clock_offset',lambda:0.)
        monkeypatch.setattr(ipc,'clock_offset',lambda:270.)
    execution.execute_plans([store],'fixture',workers=1,wall_budget=60,report_reserve=0,free_floor=0)
    row,=saved
    assert reaps==[process.pid]
    assert row['cpu_complete']==(mode in ('normal','timeout','suspended'))
    if row['cpu_complete']:
        assert row['cpu_user_seconds']+row['cpu_system_seconds']==pytest.approx(.9)
        assert row['cpu_a_seconds']==.1 and row['cpu_b_seconds']==.2
        assert row['cpu_endpoint_complete']
        assert row['bench_cpu_seconds']==pytest.approx(.6)
    else:
        assert row['cpu_user_seconds'] is row['cpu_system_seconds'] is None
        assert row['cpu_reason']
        assert row['bench_cpu_seconds'] is None
    if mode in ('timeout','suspended','forced'):
        assert signals[0]==signal.SIGTERM
        assert row['infrastructure_status']==('host-suspended' if mode=='suspended' else 'ipc-watchdog')
        assert ('host suspension' in row.get('reason','')) is (mode=='suspended')
        assert not row['valid_protocol_observation']
    if mode.startswith('cancel'):assert row['infrastructure_status']=='cancelled'
    if mode=='cancel-with-evidence':
        assert row['cpu_endpoint_complete'] and row['cpu_a_seconds']==.1 and row['cpu_b_seconds']==.2


def test_report_cpu_columns_and_matched_observations(admissible_comparison_rows,monkeypatch,tmp_path):
    import throughput_report as report
    rows=admissible_comparison_rows[:8]
    for row in rows:
        row.update(cpu_user_seconds=1.,cpu_system_seconds=1.,cpu_complete=True,cpu_reason=None)
    rows[0].update(useful_bits=100,cpu_user_seconds=1.,cpu_system_seconds=0.)
    rows[1].update(useful_bits=0,cpu_user_seconds=2.,cpu_system_seconds=1.)
    rows[2].update(cpu_complete=False,cpu_user_seconds=None,cpu_system_seconds=None,cpu_reason='cleanup failed')
    for key in ('cpu_complete','cpu_user_seconds','cpu_system_seconds','cpu_reason'):rows[3].pop(key)
    rows[4]['infrastructure_status']='adapter-crash'
    rows[5]['valid_protocol_observation']=False
    rows[6]['cleanup_status']='failed'
    rows[7]['requested_level_eligible']=False
    monkeypatch.setattr(report,'plots',lambda *a,**kw:None)
    table,=report.export(tmp_path,rows)['table']
    assert table['cpu_measured_count']==2
    assert table['cpu_seconds']==4
    assert table['useful_bits_per_cpu_second']==25
    saved=json.loads((tmp_path/'throughput.json').read_text())['table'][0]
    assert saved['cpu_seconds']==4 and saved['cpu_measured_count']==2
    with (tmp_path/'throughput.csv').open() as stream:csv_row,=csv.DictReader(stream)
    assert csv_row['cpu_seconds']=='4.0' and csv_row['cpu_measured_count']=='2'
    assert csv_row['useful_bits_per_cpu_second']=='25.0'
    raw=[json.loads(line) for line in (tmp_path/'observations.jsonl').read_text().splitlines()]
    assert raw[0]['cpu_user_seconds']==1 and raw[2]['cpu_reason']=='cleanup failed'
    for row in rows:row['cpu_complete']=False
    table,=report.summarize(rows)['table']
    assert table['cpu_measured_count']==0
    assert table['cpu_seconds'] is table['useful_bits_per_cpu_second'] is None


def test_report_zero_cpu_has_no_rate(admissible_comparison_rows):
    from throughput_report import summarize
    row=admissible_comparison_rows[0]
    row.update(cpu_complete=True,cpu_user_seconds=0.,cpu_system_seconds=0.)
    table,=summarize([row])['table']
    assert table['cpu_measured_count']==1 and table['cpu_seconds']==0
    assert table['useful_bits_per_cpu_second'] is None
