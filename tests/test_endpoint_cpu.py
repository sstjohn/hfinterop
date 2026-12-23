# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Endpoint ownership receipts and matched CPU denominators."""
import csv
import json
import os
import sys
from types import SimpleNamespace as NS

import pytest

import interop_ipc as ipc
from throughput_cpu import endpoint_receipt, endpoint_cpu_fields, bench_cpu_fields
from throughput_checks import admissible_comparison_rows


def owner(seconds=1.):
    process=NS(returncode=0,_cpu_usage=NS(ru_utime=seconds*.75,ru_stime=seconds*.25))
    return NS(process=process,cleanup_status='ok',cleanup_result=dict(error=None,live_processes=0))


@pytest.mark.skipif(not hasattr(os,'wait4'),reason='wait4 unavailable')
@pytest.mark.parametrize('own_group',[False,True],ids=['direct','needs_ps'])
def test_two_endpoint_burns(monkeypatch,tmp_path,own_group):
    monkeypatch.setenv('HFINTEROP_GROUP_WORKER','0' if own_group else '1')
    script='''import json,resource,sys,time
start=time.process_time()
while time.process_time()-start<float(sys.argv[1]): pass
sys.stdin.buffer.read()
usage=resource.getrusage(resource.RUSAGE_SELF)
with open(sys.argv[2], 'w') as stream: json.dump(usage.ru_utime+usage.ru_stime,stream)
'''
    endpoints=[]
    try:
        for side,burn in (('A',.15),('B',.55)):
            endpoint=ipc.OwnedPipes([sys.executable,'-c',script,str(burn),str(tmp_path/(side+'.json'))],tmp_path/(side+'.log'))
            endpoint.eof_grace=10
            endpoints.append(endpoint)
        receipts={}
        for side,endpoint in zip(('A','B'),endpoints):
            cleanup=endpoint.close()
            receipts[side]=endpoint_receipt(endpoint,{},'fixture')
            assert receipts[side]['complete'],receipts[side]
            expected=json.loads((tmp_path/(side+'.json')).read_text())
            assert receipts[side]['seconds']==pytest.approx(expected,abs=.05)
            usage=endpoint.process._cpu_usage
            assert endpoint.close()==cleanup
            assert endpoint.process._cpu_usage is usage
        assert receipts['B']['seconds']-receipts['A']['seconds']==pytest.approx(.4,abs=.1)
        fields=endpoint_cpu_fields(receipts)
        assert fields['cpu_endpoint_complete']
        assert fields['cpu_a_seconds']>=.15 and fields['cpu_b_seconds']>=.55
    finally:
        for endpoint in endpoints:endpoint.close()


@pytest.mark.parametrize('shape',['direct','pipe','native'])
def test_endpoint_owner_shapes(shape):
    endpoint=owner(2.)
    if shape=='pipe':endpoint=NS(pipe=endpoint,process=endpoint.process,cleanup_status='ok')
    if shape=='native':
        endpoint.p=endpoint.process
        endpoint=NS(native=NS(process=endpoint),cleanup_status='ok')
    receipt=endpoint_receipt(endpoint,{},'fixture')
    assert receipt['complete'] and receipt['seconds']==2.
    assert receipt['user_seconds']==1.5 and receipt['system_seconds']==.5
    assert receipt['method']=='wait4' and 'waited descendants' in receipt['scope']


@pytest.mark.parametrize('case,reason',[
    ('missing','not started'),('in-process','in-process'),('signum','in-process'),
    ('m0lte','own children'),('hf','own children'),('reaped','unavailable'),
    ('cleanup','cleanup incomplete'),('survivor','cleanup incomplete'),
    ('exit','descendant reaping'),('unsupported','unsupported-platform'),('no-cleanup','evidence missing'),
])
def test_incomplete_endpoint_never_becomes_zero(monkeypatch,case,reason):
    endpoint=owner();descriptor={};station='fixture'
    if case=='missing':endpoint=None
    if case=='in-process':endpoint=NS(cleanup_status='ok')
    if case=='signum':descriptor={'worker':{'throughput':{'endpoint':'signum-local/1'}}}
    if case in ('m0lte','hf'):station=case
    if case=='reaped':del endpoint.process._cpu_usage
    if case=='cleanup':endpoint.cleanup_result['error']='failed'
    if case=='no-cleanup':endpoint.cleanup_result=None
    if case=='survivor':endpoint.cleanup_result['live_processes']=1
    if case=='exit':endpoint.process.returncode=-9
    if case=='unsupported':monkeypatch.delattr(os,'wait4',raising=False)
    receipt=endpoint_receipt(endpoint,descriptor,station)
    assert not receipt['complete'] and receipt['seconds'] is None
    assert reason in receipt['reason'] and receipt['scope']
    fields=endpoint_cpu_fields({'A':receipt,'B':endpoint_receipt(owner(),{},'fixture')})
    assert not fields['cpu_endpoint_complete'] and fields['cpu_a_seconds'] is None
    assert bench_cpu_fields(fields|dict(cpu_complete=True,cpu_user_seconds=4.,cpu_system_seconds=1.))['bench_cpu_seconds'] is None


@pytest.mark.parametrize('cell_complete,endpoint_complete',[(True,True),(True,False),(False,True),(False,False)])
def test_bench_requires_every_scope(cell_complete,endpoint_complete):
    row=dict(cpu_complete=cell_complete,cpu_endpoint_complete=endpoint_complete,
             cpu_user_seconds=7.,cpu_system_seconds=3.,cpu_a_seconds=1.,cpu_b_seconds=2.)
    receipt=bench_cpu_fields(row)
    if cell_complete and endpoint_complete:
        assert receipt==dict(bench_cpu_seconds=7.,bench_cpu_reason=None)
    else:
        assert receipt['bench_cpu_seconds'] is None and receipt['bench_cpu_reason']


def test_bench_rejects_overlapping_scopes():
    receipt=bench_cpu_fields(dict(cpu_complete=True,cpu_endpoint_complete=True,
        cpu_user_seconds=1.,cpu_system_seconds=0.,cpu_a_seconds=1.,cpu_b_seconds=2.))
    assert receipt['bench_cpu_seconds'] is None and 'exceeds' in receipt['bench_cpu_reason']


def test_observe_collects_retired_endpoint_usage(admissible_comparison_rows,monkeypatch,tmp_path):
    import throughput_runner as runner
    cell=admissible_comparison_rows[0]['condition']
    cell['capability']['status']='ready'
    def endpoint(descriptor,cell,side,*args):
        result=owner(1. if side=='A' else 3.)
        usage=result.process._cpu_usage
        del result.process._cpu_usage
        def close():result.process._cpu_usage=usage
        result.close=close
        return result
    def fail_clock(*args,**kwargs):raise RuntimeError('synthetic observation failure')
    monkeypatch.setattr(runner,'endpoint_class',lambda d:endpoint)
    monkeypatch.setattr(runner,'revalidate',lambda c:None)
    monkeypatch.setattr(runner,'demand_defect',lambda *a:None)
    monkeypatch.setattr(runner,'SampleClock',fail_clock)
    row=runner.observe(cell,tmp_path,'fixture')
    assert row['infrastructure_status']=='adapter-error'
    assert row['cpu_endpoint_complete'] and row['cpu_a_seconds']==1. and row['cpu_b_seconds']==3.
    assert row['bench_cpu_seconds'] is None
    assert set(row['workers'])=={'A','B'}


def test_report_endpoint_columns_and_matched_observations(admissible_comparison_rows,monkeypatch,tmp_path):
    import throughput_report as report
    rows=admissible_comparison_rows[:9]
    for row in rows:
        row.update(cpu_complete=True,cpu_user_seconds=3.,cpu_system_seconds=1.,
                   cpu_endpoint_complete=True,cpu_a_seconds=.25,cpu_b_seconds=.75)
    rows[0]['useful_bits']=100
    rows[1].update(useful_bits=0,cpu_a_seconds=1.,cpu_b_seconds=2.)
    rows[2].update(cpu_endpoint_complete=False,cpu_a_seconds=None)
    for key in ('cpu_endpoint_complete','cpu_a_seconds','cpu_b_seconds'):rows[3].pop(key)
    rows[4]['infrastructure_status']='adapter-crash'
    rows[5]['valid_protocol_observation']=False
    rows[6]['cleanup_status']='failed'
    rows[7]['requested_level_eligible']=False
    rows[8].update(cpu_complete=False,cpu_user_seconds=None,cpu_system_seconds=None,useful_bits=50)
    monkeypatch.setattr(report,'plots',lambda *a,**kw:None)
    table,=report.export(tmp_path,rows)['table']
    assert table['endpoint_cpu_measured_count']==3
    assert table['endpoint_cpu_seconds']==5.
    assert table['useful_bits_per_endpoint_cpu_second']==30.
    assert table['cpu_measured_count']==4
    saved=json.loads((tmp_path/'throughput.json').read_text())['table'][0]
    assert saved['useful_bits_per_endpoint_cpu_second']==30.
    with (tmp_path/'throughput.csv').open() as stream:csv_row,=csv.DictReader(stream)
    assert csv_row['endpoint_cpu_seconds']=='5.0' and csv_row['endpoint_cpu_measured_count']=='3'
    assert csv_row['useful_bits_per_endpoint_cpu_second']=='30.0'
    raw=[json.loads(line) for line in (tmp_path/'observations.jsonl').read_text().splitlines()]
    assert raw[0]['cpu_a_seconds']==.25 and raw[2]['cpu_a_seconds'] is None
    for row in rows:row['cpu_endpoint_complete']=False
    table,=report.summarize(rows)['table']
    assert table['endpoint_cpu_measured_count']==0
    assert table['endpoint_cpu_seconds'] is table['useful_bits_per_endpoint_cpu_second'] is None


def test_report_zero_endpoint_cpu_has_no_rate(admissible_comparison_rows):
    from throughput_report import summarize
    row=admissible_comparison_rows[0]
    row.update(cpu_endpoint_complete=True,cpu_a_seconds=0.,cpu_b_seconds=0.)
    table,=summarize([row])['table']
    assert table['endpoint_cpu_measured_count']==1 and table['endpoint_cpu_seconds']==0
    assert table['useful_bits_per_endpoint_cpu_second'] is None
