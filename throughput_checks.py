# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Synthetic throughput contracts; no implementation outcomes."""
import math
import pytest
from throughput_metrics import precision, probability, goodput_interval, paired_interval


def test_peer_free_precision_and_boundaries():
    assert precision(.17, .25, .50) == dict(probability=30, goodput=30, paired=30, required=30)
    assert precision(.05, .10, .15) == dict(probability=381, goodput=185, paired=328, required=381)
    assert probability(0, 30)['interval95'] == [0, 1-.025**(1/30)]
    assert probability(30, 30)['interval95'] == [.025**(1/30), 1]
    for values in ([0]*30, [100]*30, [50]*30):
        r = goodput_interval(values, ceiling=100, requested=30, target=.25)
        assert r['interval95'][1] > r['interval95'][0]
        assert r['objective_met']
    assert goodput_interval([], ceiling=100, requested=30, target=.25)['status'] == 'insufficient evidence'
    assert goodput_interval([0]*29, ceiling=100, requested=30, target=.25)['status'] == 'insufficient evidence'
    assert goodput_interval([0], ceiling=None, requested=1, target=.25)['interval95'] is None
    p = paired_interval({i: 0 for i in range(30)}, {i: 10 for i in range(29)}, ceiling=100, requested=30, target=.5)
    assert p['n'] == 29 and p['missing_pairs'] == 1 and not p['objective_met']
    with pytest.raises(ValueError): goodput_interval([101], ceiling=100, requested=1, target=.25)


def test_peer_free_exact_enumeration_coverage():
    from scipy.stats import binom
    for n in (30, 381):
        for p in (0, .001, .01, .5, .99, .999, 1):
            coverage = 0
            for k in range(n+1):
                r = goodput_interval([1]*k+[0]*(n-k), ceiling=1, requested=n, target=.25)
                lo, hi = r['interval95']
                if lo <= p <= hi: coverage += binom.pmf(k, n, p)
            assert coverage >= .95-1e-12
            if p > probability(0, n)['interval95'][1]: assert (1-p)**n <= .025
            if p < probability(n, n)['interval95'][0]: assert p**n <= .025


def test_peer_free_incremental_payload_and_receive():
    import hashlib, zlib
    from interop_sweep import payload
    from throughput_workload import Payload, PrefixCheck
    for direction in ('A', 'B'):
        p = Payload(direction, 1048576)
        raw = payload(direction, p.size)
        assert p.sha256() == hashlib.sha256(raw).hexdigest()
        assert b''.join(p.read(i, min(251,p.size-i)) for i in range(0,p.size,251)) == raw
        assert len(zlib.compress(raw)) > .99*len(raw)
        check = PrefixCheck(p)
        for i in range(0,len(raw),65536): check.accept(raw[i:i+65536], i)
        assert check.correct == p.size and check.complete
    check = PrefixCheck(Payload('A', 1024))
    check.accept(bytes(range(8))+b'x', 480)
    assert check.correct == 8 and check.integrity_failure
    assert check.diagnosis(closed=False, start=0, end=480) == dict(category='corrupted', first_difference_offset=8, delivered_bytes=9)
    with pytest.raises(ValueError, match='receive'): check.accept(bytes(65537), 960)


def test_peer_free_streamed_delivery_diagnosis():
    from throughput_workload import Payload, PrefixCheck
    p = Payload('B', 600)
    raw = p.read(0, 600)
    def fed(*chunks):
        check = PrefixCheck(p)
        for at, blob in chunks: check.accept(blob, at)
        return check
    window = dict(start=0, end=48000)
    assert fed((480, raw[:300]), (960, raw[300:])).diagnosis(closed=False, **window) == dict(category='complete')
    short = fed((480, raw[:100]), (960, b''), (5280, raw[100:150]), (6240, raw[150:200]), (6720, b''))
    assert short.diagnosis(closed=False, **window) == dict(category='incomplete-open', delivered_prefix_bytes=200, last_progress_sample=6240,
                                                           quiet_seconds_at_end=.87, longest_earlier_gap_seconds=.1)
    assert short.diagnosis(closed=True, **window)['category'] == 'truncated-then-closed'
    assert short.diagnosis(closed=False, misdelivered=('A', 0), **window) == dict(category='misdelivered', endpoint='A', offset=0,
                                                                                  delivered_prefix_bytes=200)
    bad = bytearray(raw[:400]); bad[290] ^= 1; bad[310] ^= 1
    wrong = fed((480, bytes(bad[:300])), (960, bytes(bad[300:])), (1440, raw[400:]+b'zz'))
    assert wrong.correct == 290 and wrong.received == 602
    assert wrong.diagnosis(closed=False, **window) == dict(category='corrupted', first_difference_offset=290, delivered_bytes=602)


@pytest.mark.parametrize('mode', ['misdeliver', 'crash'])
def test_peer_free_runner_diagnoses_misdelivery_and_leaves_bench_faults_alone(monkeypatch,tmp_path,mode):
    r=observe_fixture(monkeypatch,tmp_path,mode,'A->B','A')
    transfer,=r['transfers']
    if mode=='misdeliver':
        assert r['valid_protocol_observation'] and r['termination']=='integrity-failure'
        assert transfer['delivery_diagnosis']==dict(category='misdelivered',endpoint='A',offset=0,delivered_prefix_bytes=0)
    else:
        assert r['infrastructure_status']=='adapter-error' and 'went away' in r['reason']
        assert transfer['delivery_diagnosis'] is None


def test_peer_free_feeder_aggregate_credit_and_partial_io():
    from throughput_workload import Feeder, Payload
    class Native:
        def __init__(self): self.pending=0; self.arq=100000; self.admitted=0; self.at=0; self.limit=256
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending, native_arq=self.arq,
                        native_free=16384-self.pending, admitted=self.admitted)
        def offer(self, blob, offset, at):
            n=min(self.limit,len(blob)); self.pending+=n; self.admitted+=n
            return dict(host_ack_sample=at, accepted=n, admission_sample=at)
    native=Native(); events=[]
    f=Feeder(Payload('A', 1048576), native, events.append, native_bound=131072)
    f.stage(480, deadline=5760000)
    assert native.pending == 16384 and f.offered == 16384
    native.pending=8192; native.limit=13
    f.stage(960, deadline=5760000)
    assert native.pending == 16384  # positive partial offers fill the same shared limit
    assert f.max_host_pending <= 16384 and f.max_generated <= 256
    assert any(e['event']=='NATIVE-ADMISSION' and e['sample']==960 for e in events)
    before=f.offered; f.stage(5760000, deadline=5760000); assert before==f.offered
    native.arq=131073
    with pytest.raises(ValueError, match='native'): f.stage(1440, deadline=5760000)


def test_peer_free_feeder_delayed_admission_and_fastest_idle_gaps():
    from throughput_workload import Feeder, Payload
    class Native:
        pending=0; admitted=0; delay=True
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending, native_arq=0,
                        native_free=16384-self.pending, admitted=self.admitted)
        def offer(self, blob, offset, at):
            if self.delay: return dict(host_ack_sample=at,accepted=0,admission_sample=None)
            self.pending+=len(blob);self.admitted+=len(blob)
            return dict(host_ack_sample=at,accepted=len(blob),admission_sample=at)
    native=Native();f=Feeder(Payload('A',1048576),native,lambda e:None,native_bound=131072)
    f.stage(0,deadline=480000);assert f.offered==0 and len(f.unaccepted)==256
    native.delay=False
    for at in range(480,480000,480):
        f.stage(at,deadline=480000)
        assert native.pending>=41  # ceiling 32768 bit/s, one 10ms interval
        native.pending-=41
    assert f.max_host_pending==16384


def test_peer_free_tx_admission_estimator_and_calibration(tmp_path):
    import synthetic_demand
    import numpy as np
    from throughput_admission import burst_measurement, validate_admission, binding
    from channel_filters import filter_receipt
    x=.12*2**.5*np.sin(2*np.pi*1500*np.arange(48000)/48000)
    result=burst_measurement(x)
    assert result['width_hz'] < 22 and abs(result['level_db'])<.01
    for bad in (np.array([np.nan]),np.array([1.]),np.zeros(100)):
        with pytest.raises(ValueError):burst_measurement(bad)
    desc=dict(surface='core-session',source_receipt={'source':'fixture'},worker={'kind':'synthetic'},
              calibration={'gain':1},bandwidths_hz=[500],status='ready')
    modes=[dict(id='data',kind='data',maximum_payload=256,rate_ceiling_bps=32000)]
    receipt=dict(schema='hfinterop.tx-admission/1',binding=binding(desc,500,modes),modes=modes,
                 bursts=[result|dict(mode='data',fixture_seed=i,payload_bytes=256) for i in range(4)],
                 feeder=dict(policy='saturation-feeder/2',host_capacity=16384,native_storage_bound=131072,
                             encoded_storage_bound=1048576,largest_burst_bytes=2048,rate_ceiling_bps=32000,
                             native_round_demand=synthetic_demand.evidence(tmp_path,2048),
                             semantics='aggregate-host-pending-excludes-arq/1',fixed_copy_bound=4,
                             tests={'fastest_no_idle':True,'partial_io':True,'delayed_admission':True,'stopped_retirement':True}),
                 controls_mapping={'registered':'enabled','compression':'OFF','busy':'native-default'})
    with synthetic_demand.registered():
        assert not validate_admission(receipt,desc,500)
        receipt['bursts'].pop()
        assert any('coverage' in r for r in validate_admission(receipt,desc,500))
        receipt['binding']['setting_hz']=2300
        assert any('binding' in r for r in validate_admission(receipt,desc,500))


def test_peer_free_bandwidth_reference_minimum_bin_band():
    import numpy as np
    from throughput_admission import minimum_band
    for power in ([0,1,1,0,0], [1,0,1,0,1], [0,0,2,0,0]):
        result=minimum_band(np.array(power,dtype=float),1)
        candidates=[(j-i,i,j) for i in range(len(power)) for j in range(i+1,len(power)+1)
                    if sum(power[i:j])>=.99*sum(power)]
        width,lo,hi=min(candidates)
        assert result==[lo,hi,width]


def test_peer_free_named_counts_resources_and_full_guard():
    from throughput_plan import plan_counts, condition_schedule, profile, build_plans
    assert plan_counts('characterize-hf/1',2)['sessions']==124
    assert plan_counts('characterize-hf/1',2)['observation_seconds']==14880
    assert plan_counts('characterize-hf/1',2)['maximum_seconds']==19220
    assert plan_counts('characterize-hf/1',2)['minimum_disk_bytes']==70000000000
    assert plan_counts('throughput-hf/1',1)['sessions']==64016
    assert plan_counts('throughput-hf/1',69)['sessions']==4417104
    assert len(condition_schedule('throughput-hf/1'))==44
    assert sum(n for c,n in condition_schedule('throughput-hf/1'))==16004
    assert profile('full')['payload_bytes']==16777216
    assert profile('characterize')['observation_seconds']==120
    with pytest.raises(ValueError,match='--full'):build_plans('throughput-hf/1',[],disk_budget=1,root_seed='0'*32)


def test_peer_free_named_expansion(monkeypatch):
    import sweep_backends
    from throughput_plan import build_plans
    from interop_sweep import verify_plan
    def resolve(protocol,station,surface,receipt=None):
        return dict(status='ready',reason=None,surface='native-host-parser',bandwidths_hz=[500],
                    source_receipt={'fixture':station},calibration=None,worker={'clock_contract':'staged-sample/1','kind':'synthetic'})
    monkeypatch.setattr(sweep_backends,'resolve',resolve)
    selection=[dict(protocol='vara',stations=['v'],pairs=[['v','v']],bandwidths_hz=[500]),
               dict(protocol='ardop1',stations=['a'],pairs=[['a','a']],bandwidths_hz=[500])]
    result=build_plans('characterize-hf/1',selection,disk_budget=70000000000,root_seed='0'*32)
    assert sum(len(p['cells']) for p in result['plans'])==124
    assert result['blocked_reasons']  # no fabricated admissions
    for p in result['plans']:
        verify_plan(p)
        assert {c['resolved']['observation_samples'] for c in p['cells']}=={5760000}
        assert {c['resolved']['capture_samples'] for c in p['cells']}=={6960000}
        assert all(c['resolved']['directions']==['A->B'] for c in p['cells'])
        assert sum(c['channel']['model']=='identity/1' for c in p['cells'])==1
    v,a=result['plans'];assert v['cells'][-1]['channel']['replicate']==a['cells'][-1]['channel']['replicate']==29
    assert v['cells'][-1]['resolved']['payload_sha256']==a['cells'][-1]['resolved']['payload_sha256']
    smoke=build_plans('characterize-hf/1',selection,disk_budget=70000000000,root_seed='0'*32,smoke=True,smoke_cells=4)
    assert sum(len(p['cells']) for p in smoke['plans'])==4
    with pytest.raises(ValueError):build_plans('characterize-hf/1',selection[:1],disk_budget=70000000000,root_seed='0'*32)


def test_peer_free_native_flow_seams_declared():
    from pathlib import Path
    root=Path(__file__).resolve().parent
    assert 'bench_flow' in (root/'ardop/ardopb/bridge.c').read_text()
    assert 'hfinterop_tnc_flow' in (root/'matrix_native.py').read_text()
    assert 'FLOW' in (root/'opennms/src/main.c').read_text()


def observe_fixture(monkeypatch,tmp_path,close_mode,direction,caller):
    import throughput_runner as runner
    from throughput_plan import build_plans
    import sweep_backends
    class Endpoint:
        sample_quantum=1;host_pipe=False
        def __init__(self,descriptor,cell,side,root,emit):
            self.side=side;self.got=bytearray();self.connected_sample=None;self.disconnected_sample=None
            self.terminal_type=None;self.next_event=None;self.cleanup_status='ok';self.pending=0;self.admitted=0
            self.sent=[];self.now=0
            self.tx_levels=[dict(start_sample=0,samples=480,native_peak=1.2 if side=='A' else .5,native_active_rms=.5,gain=.24,levelled_active_rms=.12)]
            endpoints[side]=self
        def command(self,c,at):
            if c=='CONNECT':
                for e in endpoints.values():e.connected_sample=at
            if c=='DISCONNECT':
                self.close_request=at
                if close_mode=='immediate':
                    for e in endpoints.values():e.disconnected_sample=at
                elif close_mode=='one-sided':self.disconnected_sample=at
                elif close_mode=='terminal':self.terminal_type='link-failure'
        def stage(self,s,at,samples=None):
            self.now=at
            if close_mode=='crash' and self.admitted>2048:raise RuntimeError('adapter went away')
            if s=='RX' and self.sent:
                blob=self.sent.pop(0);self.pending-=len(blob)
                (self if close_mode=='misdeliver' else endpoints['B' if self.side=='A' else 'A']).got.extend(blob)
            request=getattr(endpoints.get(caller), 'close_request', None)
            if request is not None and close_mode=='late' and at>=request+7200:
                for e in endpoints.values():
                    if e.disconnected_sample is None:e.disconnected_sample=at
            if request is not None and close_mode=='tail-terminal' and at>=request+7200:
                self.terminal_type='link-failure'
            if request is not None and s=='RX':
                # Deliberately invalid teardown bytes must never enter goodput.
                self.got.extend(b'after cutoff')
        def barrier(self,at):pass
        def pull_tx(self,count,at):
            import numpy as np
            return np.zeros(count)
        def close(self):pass
        def snapshot(self,at):
            pending=self.pending;arq=0
            if at>=96000 and self.side==direction[0]:
                pending=0 if close_mode in ('immediate','empty','late') else 4096
                if at>96001 and close_mode in ('draining','arq-draining','one-sided','tail-terminal'):pending=2048
                if at>96001 and close_mode=='drained':pending=0
                if close_mode=='arq-draining':arq,pending=pending,0
            return dict(sample=at,host_pending=pending,native_arq=arq,native_free=16384-pending-arq,admitted=self.admitted)
        def offer(self,blob,offset,at):
            self.sent.append(blob);self.pending+=len(blob);self.admitted+=len(blob)
            return dict(accepted=len(blob),host_ack_sample=at,admission_sample=at)
    endpoints={}
    def resolve(*a,**k):return dict(status='ready',reason=None,surface='native-host-parser',bandwidths_hz=[500],source_receipt={},calibration={},worker={'kind':'synthetic','clock_contract':'staged-sample/1'})
    monkeypatch.setattr(sweep_backends,'resolve',resolve)
    selection=[dict(protocol=p,stations=[p],pairs=[[p,p]],bandwidths_hz=[500]) for p in ('vara','ardop1')]
    c=build_plans('characterize-hf/1',selection,disk_budget=70000000000,root_seed='0'*32,smoke=True,smoke_cells=1)['plans'][0]['cells'][0]
    c['caller']=caller
    c['resolved']['directions']=[direction]
    import synthetic_demand
    c['resolved']['throughput_admissions']=[dict(feeder=dict(native_round_demand=synthetic_demand.evidence(tmp_path)))]*2
    # Shorten synthetic execution only; the named profiles themselves are frozen.
    c['resolved']['observation_samples']=2*48000;c['resolved']['capture_samples']=3*48000
    c['resolved']['deadlines'].update(connect_seconds=.5,close_seconds=.1)
    c['resolved']['workload']=c['resolved']['workload']|dict(post_close_seconds=.1)
    monkeypatch.setattr(runner,'endpoint_class',lambda d:Endpoint)
    monkeypatch.setattr(runner,'revalidate',lambda c:None)
    with synthetic_demand.registered():
        r=runner.observe(c,tmp_path,'fixture')
    return r


@pytest.mark.parametrize('close_mode,expected', [
    ('immediate', 'orderly'),
    ('draining', 'draining-at-cutoff'),
    ('arq-draining', 'draining-at-cutoff'),
    ('stalled', 'administrative-deadline'),
    ('empty', 'administrative-deadline'),
    ('drained', 'administrative-deadline'),
    ('one-sided', 'administrative-deadline'),
    ('late', 'administrative-deadline'),
    ('terminal', 'link-failure'),
    ('tail-terminal', 'link-failure'),
])
@pytest.mark.parametrize('direction', ['A->B', 'B->A'])
@pytest.mark.parametrize('caller', ['A', 'B'])
def test_peer_free_runner_observation_deadline(monkeypatch,tmp_path,close_mode,expected,direction,caller):
    r=observe_fixture(monkeypatch,tmp_path,close_mode,direction,caller)
    assert r['valid_protocol_observation'],r
    assert {d:v['status'] for d,v in r['received_snr'].items()}=={'A->B':'noise-free','B->A':'noise-free'}
    assert not r['cpu_endpoint_complete']
    assert r['cpu_a_seconds'] is r['cpu_b_seconds'] is r['bench_cpu_seconds'] is None
    assert all('in-process' in receipt['reason'] for receipt in r['cpu_endpoints'].values())
    assert r['observation_samples']==96000
    assert r['useful_bits']>0 and r['transfers'][0]['completion_conditioned_goodput_bps'] is None
    assert r['transfers'][0]['observed_until_sample']==96000
    assert r['simulated_samples']>96000
    assert r['close_status']==expected
    assert r['close_deadline_status']==('orderly' if close_mode=='immediate' else
                                        'link-failure' if close_mode=='terminal' else 'administrative-deadline')
    assert r['close']['request_sample']==96001
    assert r['close']['deadline_sample']==100801
    assert r['close']['completion_sample']==(96001 if close_mode=='immediate' else
                                            103201 if close_mode=='late' else None)
    assert r['close']['late_completion']==(close_mode=='late')
    if close_mode in ('draining','arq-draining'):
        queue=r['close']['queues_at_wait_end'][direction[0]]
        assert queue['host_pending']+queue['native_arq']==2048
        assert r['close']['queues_at_cutoff'][direction[0]]['sample']==96000
    assert [b['native_peak'] for b in r['transmit_levels']['A']]==[1.2] and r['transmit_levels']['B'][0]['effective_snr_db'] is None
    assert [(f['finding'],f['endpoint']) for f in r['transmit_findings']]==[('native-pcm-at-or-above-full-scale','A')]
    assert r['transfers'][0]['received_bytes']==r['transfers'][0]['unique_correct_bytes']
    assert r['useful_bits']==8*r['transfers'][0]['unique_correct_bytes']
    assert not r['transfers'][0]['integrity_failure']
    diagnosis=r['transfers'][0]['delivery_diagnosis']
    assert diagnosis['category']=='incomplete-open' and diagnosis['last_progress_sample']<=96000
    assert diagnosis['quiet_seconds_at_end']==(96000-diagnosis['last_progress_sample'])/48000
    assert r['transfers'][0]['delivery_diagnosis']['delivered_prefix_bytes']==r['transfers'][0]['received_bytes']
    assert r['transfers'][0]['budget_goodput_bps']==r['useful_bits']*48000/96000
    assert max(e['sample'] for e in map(__import__('json').loads,(tmp_path/'events.jsonl').read_text().splitlines()) if e['event']=='HOST-OFFER')<96000


def test_peer_free_timing_and_worker_bounds():
    from throughput_execution import default_workers, estimate, timing_receipt
    import os
    assert default_workers()==max(1,(os.cpu_count() or 1)//2)
    d={'source_receipt':{},'surface':'native-host-parser','worker':{'kind':'fixture'}}
    cell=dict(a='a',b='a',resolved={'endpoints':[d,d],'capture_samples':48000,'deadlines':{'wall_seconds':180}})
    rows=[dict(condition=cell,simulated_samples=48000,elapsed_wall_seconds=.1,infrastructure_status='ok')]
    receipt=timing_receipt(rows)
    serial=estimate([cell]*4,receipt,workers=1,overhead=0)
    parallel=estimate([cell]*4,receipt,workers=2,overhead=0)
    assert serial['estimated_wall_seconds']==pytest.approx(.4)
    assert parallel['estimated_wall_seconds']==pytest.approx(.2)
    assert estimate([cell],None,workers=2)['estimated_wall_seconds'] is None


def test_peer_free_parallel_serial_result_identity(tmp_path,monkeypatch):
    from throughput_execution import execute_plans
    from throughput_plan import freeze
    from interop_sweep import expand,RunStore
    from sweep_checks import plan
    p=expand(plan(channel={'models':['identity/1','awgn/1'],'noise_enabled':False}))
    # A real subprocess worker exercises ownership/storage scheduling. Synthetic
    # signal fixtures deliberately remain N/A, with identical PCM and receipts.
    limit=30
    for c in p['cells']:c['resolved']['deadlines']['wall_seconds']=limit
    p=freeze(p)
    # The comparison needs every cell run, even serially on a loaded host with
    # less free disk than a campaign's floor, which has its own check.
    budget=2*limit*len(p['cells'])
    outputs=[]
    for workers in (1,2):
        root=tmp_path/str(workers);store=RunStore(root,p)
        execute_plans([store],'fixture',workers=workers,wall_budget=budget,report_reserve=0,free_floor=0)
        outputs.append([store.row(c) for c in p['cells']])
    for a,b in zip(*outputs):
        assert a['infrastructure_status']==b['infrastructure_status']=='not-applicable'
        assert a['condition']==b['condition']
        for file in ('tx-a.f64le','tx-b.f64le','rx-a.f64le','rx-b.f64le'):
            assert a['artifacts'][file]==b['artifacts'][file]


def test_peer_free_reports_tables_and_plots(tmp_path,monkeypatch):
    import copy,json,csv
    from throughput_report import summarize,export
    from throughput_plan import build_plans
    import sweep_backends
    def resolve(*a,**k):return dict(status='ready',reason=None,surface='native-host-parser',bandwidths_hz=[500],source_receipt={},calibration={},worker={'kind':'synthetic','clock_contract':'staged-sample/1'})
    monkeypatch.setattr(sweep_backends,'resolve',resolve)
    selection=[dict(protocol=p,stations=[p],pairs=[[p,p]],bandwidths_hz=[500]) for p in ('vara','ardop1')]
    plan=build_plans('characterize-hf/1',selection,disk_budget=70000000000,root_seed='0'*32)
    rows=[]
    for p in plan['plans']:
        for c in p['cells']:
            rows.append(dict(condition=c,valid_protocol_observation=True,coverage='exercised',connected=True,
                 connection_attempted=True,cleanup_status='ok',infrastructure_status='ok',termination='administrative-deadline',
                 protocol_outcome='administrative-deadline',observation_samples=5760000,useful_bits=1200,transfers=[]))
    report=summarize(rows)
    assert len(report['table'])==8
    for r in report['table']:
        assert r['budget_goodput_bps']==10
        assert r['status']=='insufficient evidence' or r['status']=='deterministic repeatability'
        assert r['completion_goodput_bps'] is None
    export(tmp_path,rows)
    saved=json.loads((tmp_path/'throughput.json').read_text())
    table=list(csv.DictReader((tmp_path/'throughput.csv').open()))
    assert len(table)==len(saved['table'])
    assert all(float(r['budget_goodput_bps'])==10 for r in table)
    assert list(tmp_path.glob('*.svg')) and list(tmp_path.glob('*.png'))
    with pytest.raises(ValueError,match='duplicate'):summarize(rows+[rows[0]])


def test_peer_free_comparison_refuses_changed_conditions(monkeypatch):
    from throughput_report import contract_mismatches
    a=dict(protocol='vara',endpoint_a='a',endpoint_b='a',setting=500,surfaces=['core-session']*2,
           occupied_class_hz=500,payload_sha256='a',native_controls={'compression':'OFF'},channel={'snr_db':10})
    b=a|dict(protocol='ardop1',endpoint_a='b',endpoint_b='b')
    assert not contract_mismatches(a,b)
    b['surfaces']=['native-host-parser']*2;b['payload_sha256']='b'
    assert contract_mismatches(a,b)==['payload_sha256','surfaces']


@pytest.fixture
def admissible_comparison_rows(monkeypatch):
    import copy
    import sweep_backends,throughput_admission
    from throughput_plan import build_plans
    monkeypatch.setattr(sweep_backends,'resolve',lambda *a,**k:dict(status='ready',reason=None,
        surface='native-host-parser',bandwidths_hz=[500],source_receipt={},calibration={},
        worker={'kind':'synthetic','clock_contract':'staged-sample/1'}))
    monkeypatch.setattr(throughput_admission,'validate_admission',lambda *a,**kw:[])
    selection=[dict(protocol=p,stations=[p],pairs=[[p,p]],bandwidths_hz=[500]) for p in ('vara','ardop1')]
    admission=dict(modes=[dict(rate_ceiling_bps=100)],controls_mapping={},bursts=[])
    plan=build_plans('characterize-hf/1',selection,disk_budget=70000000000,root_seed='0'*32,
                     admissions={'vara:vara:500':admission})
    rows=[]
    for side in ('left','right'):
        for source in plan['plans'][0]['cells']:
            if not source['channel']['noise_enabled'] or source['channel']['model']!='awgn/1':continue
            c=copy.deepcopy(source);c.update(a=side,b=side)
            c['resolved']['comparison']['blocked_reasons']=[]
            rows.append(dict(condition=c,valid_protocol_observation=True,coverage='exercised',connected=True,
                connection_attempted=True,cleanup_status='ok',infrastructure_status='ok',termination='administrative-deadline',
                protocol_outcome='administrative-deadline',observation_samples=5760000,
                useful_bits=1200 if side=='left' else 2400,transfers=[]))
    return rows


def test_peer_free_admissible_paired_comparison(admissible_comparison_rows):
    from throughput_report import summarize
    report=summarize(admissible_comparison_rows)
    assert all(r['status']=='objective met' for r in report['table'])
    pair,=report['paired_differences']
    assert pair['status']=='objective met' and pair['objective_met']
    assert pair['n']==30 and pair['missing_pairs']==0 and pair['mean_bps']==10


def test_peer_free_invalid_channel_is_reported_without_protocol_credit(admissible_comparison_rows,tmp_path,monkeypatch):
    import csv,json
    from interop_metrics import aggregate
    import throughput_report
    rows=admissible_comparison_rows
    rows[0].update(infrastructure_status='invalid-channel',valid_protocol_observation=False,useful_bits=999999)
    monkeypatch.setattr(throughput_report,'plots',lambda *a,**k:None)
    report=throughput_report.export(tmp_path,rows)
    left=report['table'][0]
    assert (left['n'],left['requested'],left['missing'])==(29,30,1)
    assert left['useful_bits']==29*1200 and left['budget_goodput_bps']==10
    assert left['connection']['denominator']==29 and left['delivery']['denominator']==29
    assert left['status']=='insufficient evidence'
    assert 'infrastructure_status=invalid-channel' in left['blocked_reasons']
    assert 'valid_protocol_observation=False' in left['blocked_reasons']
    pair,=report['paired_differences']
    assert (pair['n'],pair['missing_pairs'],pair['mean_bps'])==(29,1,10)
    summary=aggregate(rows,requested=60)
    assert summary['infrastructure_only']==1 and summary['failed']==59
    assert summary['valid']==59 and summary['aggregate_budget_goodput_bps']==pytest.approx(890/59)
    saved=json.loads((tmp_path/'throughput.json').read_text())
    assert saved['table'][0]['infrastructure_categories']=={'invalid-channel':1,'ok':29}
    csv_rows=list(csv.DictReader((tmp_path/'throughput.csv').open()))
    assert 'infrastructure_status=invalid-channel' in csv_rows[0]['blocked_reasons']
    raw=[json.loads(line) for line in (tmp_path/'observations.jsonl').read_text().splitlines()]
    assert len(raw)==60 and raw[0]['infrastructure_status']=='invalid-channel'


@pytest.mark.parametrize('side',[0,30])
@pytest.mark.parametrize('field,value',[
    ('cleanup_status','teardown-failure'),('infrastructure_status','worker-failure'),
    ('cleanup_status',None),('infrastructure_status',None),
    ('valid_protocol_observation',False),
])
def test_peer_free_paired_comparison_rejects_failed_observations(admissible_comparison_rows,side,field,value):
    from throughput_report import summarize
    rows=admissible_comparison_rows
    if value is None:rows[side].pop(field)
    else:rows[side][field]=value
    report=summarize(rows)
    assert report['table'][side//30]['status']=='insufficient evidence'
    pair,=report['paired_differences']
    assert pair['status']=='insufficient evidence' and not pair['objective_met']
    assert pair['n']==29 and pair['missing_pairs']==1
    assert pair['mean_bps']==10
    assert any(field in reason and str(value if value is not None else 'unknown') in reason
               for reason in pair['blocked_reasons'])


@pytest.mark.parametrize('reason',['missing admission evidence','smoke workload'])
def test_peer_free_paired_comparison_rejects_inadmissible_groups(admissible_comparison_rows,reason):
    from throughput_report import summarize
    for row in admissible_comparison_rows:
        if reason=='smoke workload':row['condition']['resolved']['workload']['profile']='smoke'
        else:row['condition']['resolved']['comparison']['blocked_reasons']=[reason]
    report=summarize(admissible_comparison_rows)
    assert all(r['status']=='insufficient evidence' for r in report['table'])
    pair,=report['paired_differences']
    assert pair['status']=='insufficient evidence' and not pair['objective_met']
    assert pair['n']==0 and pair['missing_pairs']==30
    assert any(reason in r for r in pair['blocked_reasons'])


def test_peer_free_paired_comparison_requires_individual_probability_precision(admissible_comparison_rows):
    import copy
    from throughput_report import summarize
    rows=[]
    for source in (admissible_comparison_rows[0],admissible_comparison_rows[30]):
        for replicate in range(328):  # Paired full-profile precision needs 328; probability needs 381.
            row=copy.deepcopy(source);c=row['condition']
            c['replicate']=c['channel']['replicate']=replicate
            c['resolved']['workload']['profile']='full'
            rows.append(row)
    report=summarize(rows)
    assert all(r['status']=='insufficient evidence' for r in report['table'])
    pair,=report['paired_differences']
    assert pair['n']==328 and pair['missing_pairs']==0
    assert pair['half_width_bps']<=pair['target_fraction']*pair['ceiling_bps']
    assert pair['status']=='insufficient evidence' and not pair['objective_met']
    assert 'probability precision objective not met' in pair['blocked_reasons']


def test_peer_free_cli_plan_only_blocks_without_evidence(tmp_path,monkeypatch,capsys):
    import throughput
    from throughput_plan import build_plans
    import sweep_backends,channel_validation
    monkeypatch.setattr(channel_validation,'require_validation',lambda *args:'fixture')
    def resolve(*a,**k):return dict(status='ready',reason=None,surface='native-host-parser',bandwidths_hz=[500],source_receipt={},calibration={},worker={'kind':'synthetic','clock_contract':'staged-sample/1'})
    monkeypatch.setattr(sweep_backends,'resolve',resolve)
    args=['--pair','vara:v:v','--pair','ardop1:a:a','--disk-budget-bytes','70000000000','--validation',str(tmp_path/'validation'),'--out',str(tmp_path/'plan'),'--plan-only']
    assert throughput.main(args)==2
    import json
    result=json.loads(capsys.readouterr().out)
    assert result['counts']['sessions']==124 and result['blocked_reasons']
    assert result['timing']['estimated_wall_seconds'] is None
    assert not list((tmp_path/'plan').rglob('attempts'))


def test_peer_free_bootstrap_keeps_seed_clusters():
    from throughput_metrics import cluster_bootstrap
    result=cluster_bootstrap({i:[i,2*i,3*i] for i in range(30)},seed=42)
    again=cluster_bootstrap({i:[i,2*i,3*i] for i in reversed(range(30))},seed=42)
    assert result==again
    for row in result['interval95']:
        assert row[1]==pytest.approx(2*row[0]);assert row[2]==pytest.approx(3*row[0])
    assert result['n']==30


def test_peer_free_rejects_nonfinite_admission_and_missing_native_semantics():
    from throughput_admission import validate_admission
    desc=dict(surface='core-session',source_receipt={},worker={},calibration={})
    for record in ({}, {'schema':'hfinterop.tx-admission/1','modes':[],'bursts':[]}):
        assert validate_admission(record,desc,500)


def test_peer_free_no_inferred_feeder_capability(monkeypatch):
    from throughput_plan import build_plans
    import sweep_backends
    def resolve(*a,**k):return dict(status='ready',reason=None,surface='native-host-parser',bandwidths_hz=[500],source_receipt={},calibration={},worker={'kind':'staged-pipe','clock_contract':'staged-sample/1'})
    monkeypatch.setattr(sweep_backends,'resolve',resolve)
    s=[dict(protocol=p,stations=[p],pairs=[[p,p]],bandwidths_hz=[500]) for p in ('vara','ardop1')]
    result=build_plans('characterize-hf/1',s,disk_budget=70000000000,root_seed='0'*32,smoke=True,smoke_cells=1)
    assert result['plans'][0]['cells'][0]['capability']['status']=='not-applicable'


def test_peer_free_receipt_producer_reads_complete_native_records(tmp_path):
    import numpy as np
    from throughput_admission import produce
    x=.12*2**.5*np.sin(2*np.pi*1500*np.arange(4800)/48000)
    path=tmp_path/'native.f64le';path.write_bytes(x.astype('<f8').tobytes())
    manifest=dict(modes=[dict(id='data',kind='data',maximum_payload=256,rate_ceiling_bps=32000)],
                  fixtures=[dict(path=str(path),mode='data',fixture_seed=i,payload_bytes=256,
                                 native_complete_burst=True) for i in range(4)],feeder={},controls_mapping={})
    desc=dict(surface='core-session',source_receipt={},worker={},calibration={})
    receipt=produce(manifest,desc,500)
    assert len(receipt['bursts'])==4
    assert all(b['samples']==4800 for b in receipt['bursts'])
    manifest['fixtures'][0]['native_complete_burst']=False
    with pytest.raises(ValueError,match='complete'):produce(manifest,desc,500)


def test_peer_free_spectrum_independent_reference_within_one_hz():
    import numpy as np
    from throughput_admission import burst_measurement
    rng=np.random.default_rng(17)
    for freq in (500,1500,2300):
        t=np.arange(4800)/48000
        x=.06*np.sin(2*np.pi*freq*t)+.04*np.sin(2*np.pi*(freq+150)*t)
        result=burst_measurement(x)
        p=np.abs(np.fft.rfft(np.pad(x,(480,480)),65536))**2;p[1:-1]*=2
        c=np.r_[0,np.cumsum(p)];target=.99*c[-1]
        lo,hi=1,len(p)
        while lo<hi:
            width=(lo+hi)//2
            if np.max(c[width:]-c[:-width])>=target:hi=width
            else:lo=width+1
        assert abs(result['width_hz']-lo*48000/65536)<=1


def test_peer_free_report_deadline_is_enforced(tmp_path):
    import time
    from throughput_report import export
    with pytest.raises(TimeoutError,match='report'):
        export(tmp_path,[],deadline=time.monotonic()-1)


def test_peer_free_missing_clean_control_is_insufficient(monkeypatch):
    from throughput_plan import build_plans
    from throughput_report import summarize
    import sweep_backends
    monkeypatch.setattr(sweep_backends,'resolve',lambda *a,**k:dict(status='ready',reason=None,surface='native-host-parser',
        bandwidths_hz=[500],source_receipt={},calibration={},worker={'kind':'synthetic','clock_contract':'staged-sample/1'}))
    s=[dict(protocol=p,stations=[p],pairs=[[p,p]],bandwidths_hz=[500]) for p in ('vara','ardop1')]
    c=build_plans('characterize-hf/1',s,disk_budget=70000000000,root_seed='0'*32,smoke=True,smoke_cells=1)['plans'][0]['cells'][0]
    table=summarize([dict(condition=c,valid_protocol_observation=False,infrastructure_status='not-run')])['table']
    assert table[0]['status']=='insufficient evidence' and table[0]['n']==0


@pytest.mark.parametrize('kind', ['native-pipe', 'native-host-pipe', 'ardop-pipe'])
def test_peer_free_native_credit_survives_smaller_retry(kind):
    from throughput_runner import endpoint_class
    cls = endpoint_class({'worker': {'kind': kind}})
    endpoint = cls.__new__(cls)
    raw = {}
    def request(*args, **kwargs):
        endpoint.response_events = ['FLOW ' + ' '.join(str(raw[k]) for k in
            ('sample', 'host_pending', 'native_arq', 'native_free', 'admitted', 'encoded_storage'))]
        return {'flow': dict(raw)}, None
    endpoint.request = request
    def snapshot(at, pending, arq, admitted=17152):
        raw.update(sample=at, host_pending=pending, native_arq=arq,
                   native_free=65536-pending-arq, admitted=admitted, encoded_storage=0)
        state = endpoint.snapshot(at)
        assert state['host_pending'] + state['native_arq'] == pending + arq
        assert state['native_free'] == raw['native_free']
        return state['host_pending'], state['native_arq']
    # Cell 36fc4b9e's native sequence. Resizing retires no bytes.
    assert snapshot(3581760, 7967, 1420) == (7967, 1420)
    assert snapshot(3582240, 8916, 471) == (7967, 1420)
    assert snapshot(3582240, 8916, 471) == (7967, 1420)  # frozen clock
    # Only an actual native queue reduction retires the ACKed prefix.
    assert snapshot(3582720, 8916, 0) == (7967, 949)
    assert snapshot(3583200, 9172, 0, admitted=17408) == (8223, 949)
    assert snapshot(3583680, 8223, 0, admitted=17408) == (8223, 0)
    assert snapshot(3584160, 0, 0, admitted=17408) == (0, 0)  # explicit purge
    assert snapshot(3584640, 256, 0, admitted=17664) == (256, 0)


def test_peer_free_native_credit_keeps_unadmitted_host_reservations():
    from throughput_workload import NativeCredit
    credit = NativeCredit()
    def observe(pending, arq, reserved, admitted):
        return credit.observe(dict(host_pending=pending, native_arq=arq,
                                   host_reserved=reserved, admitted=admitted))
    assert observe(256, 0, 256, 0)['host_pending'] == 256
    assert observe(0, 256, 0, 256)['native_arq'] == 256
    assert observe(384, 128, 256, 256)['host_pending'] == 256
    assert observe(128, 384, 0, 512)['native_arq'] == 384
    assert observe(256, 0, 256, 512)['native_arq'] == 0


def test_peer_free_throughput_plans_carry_front_ends(monkeypatch):
    import sweep_backends
    from channel_rng import canonical
    from interop_sweep import verify_plan
    from throughput_plan import build_plans
    from throughput_report import summarize
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, station, surface, receipt=None:
        dict(status='ready', reason=None, surface='native-host-parser', bandwidths_hz=[500], source_receipt={'fixture': station},
             calibration=None, worker={'clock_contract': 'staged-sample/1', 'kind': 'synthetic'}))
    selection = [dict(protocol=p, stations=[k], pairs=[[k, k]], bandwidths_hz=[500]) for p, k in (('vara', 'v'), ('ardop1', 'a'))]
    def build(**extra):
        return build_plans('characterize-hf/1', selection, disk_budget=10**15, root_seed='0'*32, smoke=True, **extra)
    plain, ideal = build(), build(front_end=dict(A='ideal/1', B='ideal/1'))
    assert [p['cells'] for p in plain['plans']] == [p['cells'] for p in ideal['plans']]
    declared = build(front_end=dict(B=dict(profile='ssb-narrow/1', key_up_ms=40)))
    cells = [c for p in declared['plans'] for c in p['cells']]
    assert all(c['front_end']['declared'] == dict(B=dict(profile='ssb-narrow/1', key_up_ms=40.)) for c in cells)
    assert all(b'front_end' in canonical(c['resolved']['comparison']['group']) for c in cells)
    for p in declared['plans']:
        verify_plan(p)
    [row] = summarize([dict(condition=cells[0], valid_protocol_observation=False, infrastructure_status='not-run')])['table']
    assert row['channel'].endswith(' +front-end')


def test_peer_free_front_end_tx_keeps_snr_and_bursts_at_low_duty():
    import numpy as np
    from scipy import signal
    from front_end import PROFILES, Station, resolve, sos
    from interop_channel import Channel, ChannelSpec
    from throughput_standard import received_snr
    from winlink.spectrum import Bursts
    on, period, bursts = 14400, 48000, 10
    n = np.arange(period*bursts)
    tone = .12*np.sqrt(2)*np.cos(2*np.pi*1500*n/48000)
    tx = np.where(n % period < on, tone, 0.)
    rig = Station(resolve('ssb-narrow/1'))
    channel = Channel(ChannelSpec(model='awgn/1', snr_db=10., root_seed_hex='0'*31+'1', realization_group='front-end-duty/1',
                                  horizon_samples=len(tx)+48000))
    keyed, split = [], Bursts(measure=False)
    for at in range(0, len(tx), 480):
        y = rig.tx(tx[at:at+480])
        keyed.append(y)
        split.add(y)
        channel.process(y)
    y = np.concatenate(keyed)
    assert not y[n % period >= on+480].any()
    assert split.receipt()['bursts'] == bursts
    p = PROFILES['ssb-narrow/1']['filter']
    loss = 20*np.log10(abs(signal.sosfreqz(sos(p['design'], p['order'], p['ripple_db'], *p['edges_hz']), [1500], fs=48000)[1][0]))
    snr = received_snr(channel.receipt())
    assert snr['within_tolerance'] and abs(snr['difference_db']-loss) <= .25, (snr, loss)
