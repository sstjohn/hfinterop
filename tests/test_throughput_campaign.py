# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Immutable campaign schedules, sealed PCM retention and disk admission."""
import copy
import hashlib
import json
from types import SimpleNamespace as NS

import pytest

import interop_sweep as sweep
import sweep_backends
import throughput_plan as planning
from throughput_execution import FREE_FLOOR_BYTES


@pytest.fixture
def synthetic(monkeypatch):
    monkeypatch.setattr(sweep, 'harness_identity', lambda: {'fixture': 'fixed provenance'})
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, station, surface, receipt=None:
        dict(status='ready', reason=None, surface='native-host-parser', bandwidths_hz=[500, 2000, 2400],
             source_receipt={'fixture': station}, calibration=None,
             worker={'clock_contract': 'staged-sample/1', 'kind': 'synthetic'}))


def legacy_bundles():
    from single_impl.contracts import KITS
    hf = [dict(protocol=p, stations=[k], pairs=[[k, k]], bandwidths_hz=[500])
          for p, k in [('vara', 'v'), ('ardop1', 'a')]]
    native = [dict(protocol=KITS['mercury']['protocol'], stations=['mercury'], pairs=[['mercury', 'mercury']], bandwidths_hz=[500])]
    for name in ('initial-single/1', 'characterize-single/1', 'characterize-hf/1', 'throughput-hf/1'):
        for smoke in ([False] if name == 'initial-single/1' else [False, True]):
            yield name + ('-smoke' if smoke else ''), planning.build_plans(name,
                native if 'single' in name else hf, disk_budget=10**15, root_seed='0'*32,
                full=name == 'throughput-hf/1', smoke=smoke)


def test_legacy_plan_bytes_and_hashes(synthetic, monkeypatch):
    # Pin source identity and reduce replication so this tests serialization without native builds.
    monkeypatch.setattr(planning, 'precision', lambda *args: {'required': 2})
    expected = json.loads(__import__('pathlib').Path(__file__).with_name('throughput_legacy_hashes.json').read_text())
    for name, bundle in legacy_bundles():
        assert hashlib.sha256(sweep.canonical(bundle)).hexdigest() == expected[name]['bytes_sha256']
        assert [p['plan_sha256'] for p in bundle['plans']] == expected[name]['plan_sha256']
        for plan in bundle['plans']:
            sweep.verify_plan(plan)
            sweep.require_filter(plan)


def test_run_refuses_other_filter_coefficients(synthetic, monkeypatch):
    import channel_filters
    _, bundle = next(legacy_bundles())
    plan = copy.deepcopy(bundle['plans'][0])
    plan['cells'][0]['resolved']['filter']['coefficient_sha256'] = '0'*64
    with pytest.raises(ValueError, match='filter coefficients'):
        sweep.require_filter(plan)
    monkeypatch.setattr(channel_filters, 'COEFFICIENT_SHA256', '0'*64)
    channel_filters.coefficients.cache_clear()
    try:
        with pytest.raises(ValueError, match='pinned hash'):
            channel_filters.coefficients()
    finally:
        channel_filters.coefficients.cache_clear()


def declaration(**changes):
    return dict(conditions=[dict(model='awgn/1',snr_db=10)],callers=['A'],directions=['A->B','B->A'],
                seeds=30,batch_cells=32,prune_attempt_pcm=False)|changes


def campaign(**changes):
    selections=[dict(protocol=p,stations=[k],pairs=[[k,k]],bandwidths_hz=[500])
                for p,k in [('ardop1','ardopcf'),('ardop1','m0lte'),('ardop1','besra'),('pactor1','shrike')]]
    return planning.build_plans(planning.CAMPAIGN,selections,disk_budget=150*1024**3,root_seed='0'*32,
                                campaign=declaration(**changes))


def test_campaign_fixed_schedule_and_provenance(synthetic):
    bundle=campaign()
    assert bundle['counts']['sessions']==256
    assert bundle['counts']['observation_seconds']==256*120
    assert bundle['counts']['minimum_disk_bytes']==__import__('math').ceil(1.1*256*(145*1536000+288*1048576))
    assert len(bundle['batches'])==8
    assert sweep.canonical(campaign())==sweep.canonical(bundle)
    for plan in bundle['plans']:
        sweep.verify_plan(plan)
        assert plan['harness_sha256']=={'fixture':'fixed provenance'}
        assert plan['throughput']['workload']['profile']=='characterize'
        assert plan['throughput']['workload']['payload_bytes']==1048576
        assert len(plan['cells'])==64
        assert len([c for c in plan['cells'] if not c['channel']['noise_enabled']])==4
        for direction in ('A->B','B->A'):
            cells=[c for c in plan['cells'] if c['channel']['noise_enabled'] and c['resolved']['directions']==[direction]]
            assert [c['replicate'] for c in cells]==list(range(30))
            assert all(c['a']==c['b'] and c['caller']=='A' for c in cells)
            assert all(c['channel']['offset_hz']==c['channel']['drift_hz_per_s']==0 for c in cells)
            assert {c['channel']['realization_group'] for c in cells}=={'throughput-hf/1/awgn/1'}
    changed=copy.deepcopy(bundle['plans'][0])
    changed['throughput']['campaign']['seeds']=31
    with pytest.raises(ValueError,match='hash mismatch'):sweep.verify_plan(changed)
    assert campaign(prune_attempt_pcm=True)['counts']['minimum_disk_bytes']<bundle['counts']['minimum_disk_bytes']
    assert campaign(callers=['B'])['plans'][0]['plan_sha256']!=bundle['plans'][0]['plan_sha256']


def test_campaign_headroom_covers_all_settings_and_controls(synthetic):
    from interop_channel import Duplex, spec_from_dict
    selections=[dict(protocol=p,stations=['shrike'],pairs=[['shrike','shrike']],bandwidths_hz=[bw])
                for p,bw in [('pactor1',500),('pactor3',2400),('pactor4',2400)]]
    def build(**changes):
        return planning.build_plans(planning.CAMPAIGN,selections,disk_budget=10**12,root_seed='0'*32,
            campaign=declaration(seeds=2,callers=['A','B'],conditions=[dict(model='watterson-good/1',snr_db=30)],**changes))
    nominal=build();quarter=build(headroom_profile='fixed-rx-quarter/1')
    assert sweep.canonical(build(headroom_profile='nominal/1'))==sweep.canonical(nominal)
    assert quarter['campaign']['headroom_profile']=='fixed-rx-quarter/1'
    assert quarter['counts']==nominal['counts']
    for old,plan in zip(nominal['plans'],quarter['plans']):
        sweep.verify_plan(plan)
        assert plan['plan_sha256']!=old['plan_sha256']
        assert plan['throughput']['campaign']==quarter['campaign']
        assert {c['channel']['model'] for c in plan['cells']}=={'identity/1','awgn/1','watterson-good/1'}
        for before,cell in zip(old['cells'],plan['cells']):
            assert cell['cell_id']!=before['cell_id']
            assert cell['channel']==before['channel']|dict(headroom_profile='fixed-rx-quarter/1',receive_gain=.25)
            pair=Duplex(spec_from_dict(cell['channel']),
                        spec_from_dict(cell['reverse_channel']) if cell['reverse_channel'] else None,staged=True)
            for channel in (pair.ab,pair.ba):
                assert channel.spec.headroom_profile=='fixed-rx-quarter/1'
                assert channel.spec.receive_gain==.25
                assert channel.spec.level_policy=='fixed-tx-rms-012/1'
        damaged=copy.deepcopy(plan)
        damaged['throughput']['campaign']['headroom_profile']='nominal/1'
        with pytest.raises(ValueError,match='hash mismatch'):sweep.verify_plan(damaged)


def test_headroom_report_surfaces_and_facets(synthetic,tmp_path):
    import csv
    from sweep_runner import base_row
    from throughput_report import export
    rows=[base_row(campaign(seeds=1,**changes)['plans'][0]['cells'][0],'fixture')
          for changes in ({},{'headroom_profile':'fixed-rx-quarter/1'})]
    report=export(tmp_path,rows)
    expected={'nominal/1','fixed-rx-quarter/1'}
    assert {r['headroom_profile'] for r in report['table']}==expected
    assert report['paired_differences']==[]
    assert 'channel.headroom_profile' in report['incompatible_comparisons'][0]['mismatches']
    csv_rows=list(csv.DictReader((tmp_path/'throughput.csv').open()))
    assert {r['headroom_profile'] for r in csv_rows}==expected
    assert {r['reverse_receive_gain'] for r in csv_rows}=={'1.0','0.25'}
    for profile in expected:assert profile in (tmp_path/'summary.txt').read_text()
    assert len(list(tmp_path.glob('*.png')))==len(list(tmp_path.glob('*.svg')))==2
    svg=''.join(p.read_text() for p in tmp_path.glob('*.svg'))
    for profile in expected:assert profile in svg


def test_representative_campaign_counts_and_independent_seed_budget():
    conditions=[dict(model=m,snr_db=s) for m,s in [('awgn/1',30),('awgn/1',10),('awgn/1',0),
        ('watterson-moderate/1',10),('watterson-poor-midlat/1',10),('watterson-flutter/1',30),('watterson-flutter/1',10)]]
    d,s=planning.campaign_schedule(declaration(conditions=conditions))
    assert planning.campaign_counts(d,s,9)['sessions']==3816
    d,s=planning.campaign_schedule(declaration(seeds=381,callers=['A','B']))
    assert planning.campaign_counts(d,s,1)['sessions']==4*(2+381)


@pytest.mark.parametrize('changes',[
    {'seeds':0},{'seeds':True},{'batch_cells':0},{'callers':['A','A']},{'directions':['A']},
    {'conditions':[{'model':'identity/1','snr_db':10}]},
    {'conditions':[{'model':'awgn/1','snr_db':float('inf')}]},
    {'conditions':[{'model':'awgn/1','snr_db':10,'offset_hz':1}]},
    {'conditions':[{'model':'awgn/1','snr_db':10},{'model':'awgn/1','snr_db':10.0}]},
    {'headroom_profile':'float-calibration/1'},{'headroom_profile':None},{'headroom_profile':[]},
    {'conditions':[{'model':'awgn/1','snr_db':10,'headroom_profile':'fixed-rx-quarter/1'}]},
])
def test_campaign_rejects_ambiguous_schedule(synthetic,changes):
    with pytest.raises(ValueError):campaign(**changes)


@pytest.mark.parametrize('flag',['smoke','full','extension'])
def test_campaign_never_uses_smoke_or_extensions(synthetic,flag):
    with pytest.raises(ValueError,match='cannot use'):
        planning.build_plans(planning.CAMPAIGN,[],disk_budget=10**12,root_seed='0'*32,
                             campaign=declaration(),**{flag:'long-path/1' if flag=='extension' else True})


def finish_fixture(store,cell,*,valid=True):
    from sweep_runner import base_row
    attempt=store.begin(cell)
    for name in sweep.ATTEMPT_PCM:(attempt/name).write_bytes(b'PCM fixture')
    (attempt/'events.jsonl').write_text('event\n')
    (attempt/'qualification.f64le').write_bytes(b'not attempt PCM')
    row=base_row(cell,'fixture')|dict(valid_protocol_observation=valid,infrastructure_status='ok',
                                    cleanup_status='ok',useful_bits=800,connected=True,
                                    protocol_outcome='delivery',termination='delivery')
    store.finish(cell,attempt,row)
    return attempt


def seal_fixture(root,stores,owned,monkeypatch):
    import throughput_report
    monkeypatch.setattr(throughput_report,'plots',lambda *a,**k:None)
    rows=[s.row(c) for s in stores for c in s.plan['cells']]
    report=root/'report-000000'
    throughput_report.export(report,rows)
    bindings=[]
    for store,cell,path in owned:
        row=next(r for p,r,final in store.verified_attempts(cell) if p==path and final)
        bindings.append(dict(run=store.root.name,cell_id=cell['cell_id'],attempt_id=path.name,result_sha256=sweep.digest(row)))
    sweep.exclusive_json(report/'complete.json',dict(schema='hfinterop.throughput-batch/1',attempts=bindings))
    return report,rows


@pytest.fixture
def retained(synthetic,tmp_path,monkeypatch):
    bundle=campaign(seeds=1,prune_attempt_pcm=True)
    plan=bundle['plans'][0]
    store=sweep.RunStore(tmp_path/'run',plan)
    cell=plan['cells'][0]
    old=finish_fixture(store,cell,valid=False)
    new=finish_fixture(store,cell)
    earlier=sweep.RunStore(tmp_path/'earlier-run',plan)
    previous=finish_fixture(earlier,cell)
    qualification=tmp_path/'qualification'/'tx-a.f64le'
    qualification.parent.mkdir();qualification.write_bytes(b'qualification evidence')
    report,rows=seal_fixture(tmp_path,[store],[(store,cell,new)],monkeypatch)
    return NS(store=store,cell=cell,old=old,new=new,previous=previous,qualification=qualification,report=report,rows=rows)


def test_pcm_pruning_preserves_reports_and_earlier_evidence(retained):
    from throughput_report import summarize
    r=retained
    original={p:p.read_bytes() for p in r.report.iterdir()}
    r.store.prune_pcm(r.report,[(r.cell,r.new)])
    assert all(not (r.new/name).exists() for name in sweep.ATTEMPT_PCM)
    assert all((p/name).exists() for p in (r.old,r.previous) for name in sweep.ATTEMPT_PCM)
    assert r.qualification.read_bytes()==b'qualification evidence'
    assert (r.new/'qualification.f64le').exists() and (r.new/'events.jsonl').exists()
    assert all(p.read_bytes()==data for p,data in original.items())
    resumed=sweep.RunStore(r.store.root,r.store.plan,resume=True)
    assert summarize([resumed.row(c) for c in resumed.plan['cells']])==summarize(r.rows)
    assert resumed.begin(r.cell) is None
    resumed.export()
    manifest=json.loads(next((r.store.root/'retention').iterdir()).read_text())
    assert set(manifest['attempts'][0]['files'])==sweep.ATTEMPT_PCM
    assert all(set(v)=={'bytes','sha256'} for v in manifest['attempts'][0]['files'].values())


def test_pcm_pruning_resumes_after_an_unlogged_manifest(retained,monkeypatch):
    r=retained;log=r.store.log
    def crash(event):
        if event['event']=='pcm-prune-authorized':raise KeyboardInterrupt
        log(event)
    monkeypatch.setattr(r.store,'log',crash)
    with pytest.raises(KeyboardInterrupt):r.store.prune_pcm(r.report,[(r.cell,r.new)])
    assert all((r.new/name).exists() for name in sweep.ATTEMPT_PCM)
    monkeypatch.setattr(r.store,'log',log)
    r.store.prune_pcm(r.report,[(r.cell,r.new)])
    assert not any((r.new/name).exists() for name in sweep.ATTEMPT_PCM)
    assert r.store.row(r.cell)['attempt_id']==r.new.name


def test_pcm_pruning_refuses_a_different_manifest(retained):
    r=retained
    sweep.exclusive_json(r.store.root/'retention'/(r.report.name+'.json'),dict(schema='other'))
    with pytest.raises(ValueError,match='manifest differs'):r.store.prune_pcm(r.report,[(r.cell,r.new)])
    assert all((r.new/name).exists() for name in sweep.ATTEMPT_PCM)


def test_export_counts_retention_without_rehashing_reports(retained,monkeypatch):
    r=retained;r.store.prune_pcm(r.report,[(r.cell,r.new)])
    rows=[r.store.row(c) for c in r.store.plan['cells']]
    def rehash(directory):raise AssertionError(f'export re-hashed {directory}')
    monkeypatch.setattr(r.store,'_inventory',rehash)
    assert r.store.export(rows=rows)['retention']['deleted_files']==len(sweep.ATTEMPT_PCM)


def test_pcm_pruning_requires_frozen_opt_in(synthetic,tmp_path):
    store=sweep.RunStore(tmp_path/'run',campaign(seeds=1)['plans'][0])
    with pytest.raises(ValueError,match='does not authorize'):
        store.prune_pcm(tmp_path/'report-000000',[])


@pytest.mark.parametrize('damage',['audio','log','missing-report','old-attempt','symlink'])
def test_pcm_pruning_refuses_unverified_or_unowned_evidence(retained,damage,tmp_path):
    r=retained
    if damage in ('audio','log'):
        p=r.new/('tx-a.f64le' if damage=='audio' else 'events.jsonl')
        p.chmod(0o644);p.write_bytes(b'changed')
    elif damage=='missing-report':(r.report/'complete.json').unlink()
    elif damage=='symlink':
        # Windows refuses to delete a read-only file.
        (r.new/'tx-a.f64le').chmod(0o644);(r.new/'tx-a.f64le').unlink();(r.new/'tx-a.f64le').symlink_to(r.qualification)
    with pytest.raises((ValueError,FileNotFoundError)):
        r.store.prune_pcm(r.report,[(r.cell,r.old if damage=='old-attempt' else r.new)])
    assert (r.new/'rx-b.f64le').exists()
    assert not (r.store.root/'retention').exists()


@pytest.mark.parametrize('damage',['manifest','report','log','result','missing-manifest'])
def test_pcm_retention_still_detects_corruption(retained,damage):
    r=retained;r.store.prune_pcm(r.report,[(r.cell,r.new)])
    manifest=next((r.store.root/'retention').iterdir())
    if damage=='missing-manifest':manifest.unlink()
    else:
        path={'manifest':manifest,'report':r.report/'summary.txt','log':r.new/'events.jsonl','result':r.new/'result.json'}[damage]
        path.chmod(0o644);path.write_text('{}')
    with pytest.raises(ValueError):r.store.row(r.cell)


def test_interrupted_pcm_deletion_keeps_report_readable(retained,monkeypatch):
    from pathlib import Path
    r=retained;unlink=Path.unlink;deleted=[]
    def interrupted(path,*a,**kw):
        if path.parent==r.new and path.name in sweep.ATTEMPT_PCM:
            if deleted:raise OSError('synthetic interruption')
            deleted.append(path)
        return unlink(path,*a,**kw)
    monkeypatch.setattr(Path,'unlink',interrupted)
    with pytest.raises(OSError,match='synthetic interruption'):r.store.prune_pcm(r.report,[(r.cell,r.new)])
    assert len(deleted)==1
    assert r.store.row(r.cell)['valid_protocol_observation']
    assert not any(e['event']=='pcm-pruned' for e in r.store.history_events())


@pytest.mark.parametrize('written',[0,400])
@pytest.mark.parametrize('headroom,expected',[(0,0),(999,0),(1000,1),(1999,1),(2000,2),(2999,2),(3000,3)])
def test_admission_reserves_active_writes_and_drains(monkeypatch,tmp_path,headroom,expected,written):
    import throughput_execution as execution
    import sweep_runner
    cells=[dict(cell_id=str(i),resolved={'deadlines':{'wall_seconds':30}}) for i in range(3)]
    starts=[];finished=[];events=[];polls=[]
    def begin(cell):
        path=tmp_path/('attempt-'+cell['cell_id']);path.mkdir();starts.append(cell['cell_id'])
        (path/'written').write_bytes(b'x'*written)
        return path
    store=NS(root=tmp_path,plan={'disk_budget_bytes':10**9,'cells':cells},selected=lambda c:None,
             attempts=lambda c:[],verified_attempts=lambda c:[],begin=begin,
             finish=lambda c,p,r:finished.append(c['cell_id']),log=events.append)
    monkeypatch.setattr(execution.os,'cpu_count',lambda:4)
    monkeypatch.setattr(execution,'reservation',lambda c:1000)
    # Only already-written bytes can release an active worker's reservation.
    monkeypatch.setattr(execution,'exclusive_json',lambda *a:None)
    monkeypatch.setattr(execution.shutil,'disk_usage',lambda p:NS(free=execution.FREE_FLOOR_BYTES+headroom-len(starts)*written))
    monkeypatch.setattr(sweep_runner,'process_identity',lambda p:'fixture')
    monkeypatch.setattr(sweep_runner,'base_row',lambda *a:dict(cleanup_status='ok'))
    monkeypatch.setattr(execution.portable,'spawn',lambda *a,**k:NS(pid=len(starts),returncode=0))
    monkeypatch.setattr(execution,'wait_unreaped',lambda pid,t:polls.append(pid) or True)
    monkeypatch.setattr(execution,'retire_process',lambda *a,**k:{})
    monkeypatch.setattr(execution.time,'sleep',lambda *a:None)
    state={}
    execution.execute_plans([store],'fixture',workers=3,wall_budget=60,report_reserve=0,state=state)
    assert len(starts)==len(finished)==expected
    assert polls==list(range(1,expected+1))
    assert state['stopped']==(expected<3)
    if expected<3:
        event,=events
        assert event['reason']=='free-space-floor'
        assert event['active_remaining_bytes']==(1000-written)*expected
        assert event['free_floor_bytes']==110*1024**3


@pytest.mark.parametrize('prune',[False,True])
@pytest.mark.parametrize('stop',[False,True])
@pytest.mark.parametrize('headroom',[None,'fixed-rx-quarter/1'])
def test_cli_freezes_batches_before_execution_and_resumes(synthetic,monkeypatch,tmp_path,prune,stop,headroom):
    import channel_validation
    import throughput
    import throughput_execution
    import throughput_report
    build=planning.build_plans
    def unblocked(*a,**kw):
        bundle=build(*a,**kw)
        bundle['blocked_reasons']=[]
        return bundle
    monkeypatch.setattr(throughput,'build_plans',unblocked)
    monkeypatch.setattr(throughput,'harness_identity',sweep.harness_identity)
    monkeypatch.setattr(channel_validation,'require_validation',lambda *a:'fixture')
    monkeypatch.setattr(throughput_execution,'machine',lambda:{'synthetic':True})
    monkeypatch.setattr(throughput_report,'plots',lambda *a,**kw:None)
    out=tmp_path/'campaign';launched_paths=[];stop_once=stop
    def execute(stores,validation,*,jobs,launched,state,**kw):
        nonlocal stop_once
        manifest=json.loads((out/'throughput-plan.json').read_text())
        assert manifest['sha256']==sweep.digest({k:v for k,v in manifest.items() if k!='sha256'})
        assert manifest['campaign']['seeds']==2
        assert manifest['campaign'].get('headroom_profile','nominal/1')==(headroom or 'nominal/1')
        for store,cell in jobs:
            assert cell['channel']['headroom_profile']==(headroom or 'nominal/1')
            sweep.verify_plan(json.loads((store.root/'plan.json').read_text()))
            if store.selected(cell):continue
            path=finish_fixture(store,cell);launched.append((store,cell,path));launched_paths.append(path)
        state['stopped']=stop_once;stop_once=False
    monkeypatch.setattr(throughput,'execute_plans',execute)
    args=['--plan',planning.CAMPAIGN,'--setting','ardop1:ardopcf:500','--condition','awgn/1:10',
          '--caller','B','--direction','A->B','--direction','B->A','--seeds','2','--batch-cells','3',
          '--disk-budget-bytes',str(10**10),'--validation',str(tmp_path/'validation'),'--out',str(out),'--workers','1']
    if prune:args.append('--prune-attempt-pcm')
    if headroom:args.extend(['--headroom-profile',headroom])
    assert throughput.main(args)==(1 if stop else 0)
    assert len(launched_paths)==(3 if stop else 8)
    assert len(list(out.glob('report-*/complete.json')))==(1 if stop else 3)
    assert all((p/'tx-a.f64le').exists()!=prune for p in launched_paths)
    last=json.loads((out/'aggregate-000000'/'throughput.json').read_text())
    assert {r['caller'] for r in last['table']}=={'B'}
    assert {r['requested'] for r in last['table'] if r['snr_db'] is not None}=={2}
    original=(out/'throughput-plan.json').read_bytes()
    assert throughput.main(['--resume','--wall-budget-seconds','3600','--disk-budget-bytes',str(10**10),
                            '--validation',str(tmp_path/'validation'),'--out',str(out),'--workers','1'])==0
    assert len(launched_paths)==8
    assert (out/'throughput-plan.json').read_bytes()==original


@pytest.mark.parametrize('profile',['nominal/1','fixed-rx-quarter/1'])
@pytest.mark.parametrize('flag',['--headroom','--headroom-profile'])
def test_cli_headroom_refuses_resume_and_other_plans(tmp_path,capsys,profile,flag):
    import throughput
    base=['--disk-budget-bytes',str(10**10),'--validation',str(tmp_path/'absent'),
          '--out',str(tmp_path/'absent'),flag,profile]
    with pytest.raises(SystemExit):throughput.main(base+['--resume'])
    assert 'original immutable campaign schedule' in capsys.readouterr().err
    with pytest.raises(SystemExit):throughput.main(base)
    assert 'campaign flags require' in capsys.readouterr().err



def test_cli_campaign_refuses_snr3000(tmp_path,capsys):
    import throughput
    with pytest.raises(SystemExit):
        throughput.main(['--plan','characterize-campaign/1','--setting','x','--condition','awgn:10','--caller','A',
                         '--direction','A->B','--seeds','1','--batch-cells','1','--snr-reference','3000',
                         '--disk-budget-bytes',str(10**10),'--validation',str(tmp_path/'absent'),'--out',str(tmp_path/'absent')])
    assert '--snr-reference 3000 is not available with --plan characterize-campaign/1' in capsys.readouterr().err

def test_cli_report_failure_never_prunes(retained,monkeypatch):
    import throughput
    import throughput_report
    r=retained
    def execute(*a,launched,state,**kw):
        launched.append((r.store,r.cell,r.new));state['stopped']=True
    monkeypatch.setattr(throughput,'execute_plans',execute)
    def fail(*a,**kw):raise TimeoutError('synthetic report failure')
    monkeypatch.setattr(throughput_report,'export',fail)
    bundle=dict(campaign=declaration(seeds=1,prune_attempt_pcm=True),batches=[])
    jobs=[dict(plan=0,cell_id=c['cell_id']) for c in r.store.plan['cells']]
    bundle['batches']=[jobs]
    r.store.plan['throughput']['campaign']=bundle['campaign']
    result=throughput.run_batches(NS(out=r.report.parent,workers=1,resume=False,free_floor_bytes=FREE_FLOOR_BYTES),[r.store],bundle,'fixture',
                                  __import__('time').monotonic()+3600,1800)
    assert result==1
    assert all((r.new/name).exists() for name in sweep.ATTEMPT_PCM)
    assert not (r.store.root/'retention').exists()


def recovery_run(tmp_path,monkeypatch,*,seeds=4,batch_cells=2):
    import throughput_execution
    import throughput_report
    bundle=planning.build_plans(planning.CAMPAIGN,
        [dict(protocol='ardop1',stations=['ardopcf'],pairs=[['ardopcf','ardopcf']],bandwidths_hz=[500])],
        disk_budget=10**12,root_seed='0'*32,
        campaign=declaration(seeds=seeds,batch_cells=batch_cells,directions=['A->B'],prune_attempt_pcm=True))
    store=sweep.RunStore(tmp_path/'0000-ardop1',bundle['plans'][0])
    manifest={k:v for k,v in bundle.items() if k!='plans'}|dict(
        runs=[dict(path=store.root.name,plan_sha256=store.plan['plan_sha256'])],validation='fixture')
    manifest['sha256']=sweep.digest(manifest)
    sweep.exclusive_json(tmp_path/'throughput-plan.json',manifest)
    monkeypatch.setattr(throughput_execution,'machine',lambda:{'fixture':True})
    monkeypatch.setattr(throughput_report,'plots',lambda *a,**k:None)
    return store,bundle


@pytest.mark.parametrize('repeat',[False,True])
def test_report_only_recovers_legacy_batch_without_retrying_failures(synthetic,tmp_path,monkeypatch,repeat):
    import throughput
    import throughput_report
    store,bundle=recovery_run(tmp_path,monkeypatch)
    cells=store.plan['cells']
    prior=finish_fixture(store,cells[-1],valid=False)
    paths=[finish_fixture(store,c,valid=i not in (0,5)) for i,c in enumerate(cells)]
    old,original_rows=seal_fixture(tmp_path,[store],[(store,c,p) for c,p in zip(cells[:2],paths[:2])],monkeypatch)
    store.prune_pcm(old,list(zip(cells[:2],paths[:2])))
    original={p:p.read_bytes() for p in (tmp_path/'throughput-plan.json',store.root/'plan.json',*old.iterdir(),
                                       *(p/'result.json' for p in paths))}
    events_before=store.history_events()
    def forbidden(*a,**kw):raise AssertionError('report-only must never launch, retry, or finalize attempts')
    monkeypatch.setattr(throughput,'execute_plans',forbidden)
    monkeypatch.setattr(sweep.RunStore,'begin',forbidden)
    monkeypatch.setattr(sweep.RunStore,'finalize',forbidden)
    monkeypatch.setattr(sweep.RunStore,'complete_finalization',forbidden)
    monkeypatch.setattr(throughput,'harness_identity',lambda:{'changed':'reporting code'})
    args=['report-only','--out',str(tmp_path),'--batch-index','2']
    assert throughput.main(args)==0
    if repeat:assert throughput.main(args)==0
    assert all(p.read_bytes()==data for p,data in original.items())
    assert [len(store.attempts(c)) for c in cells]==[1,1,1,1,1,2]
    assert (prior/'tx-a.f64le').exists()
    assert all(not (p/'tx-a.f64le').exists() for p in paths[:2]+paths[4:])
    assert all((p/'tx-a.f64le').exists() for p in paths[2:4])
    new_events=store.history_events()[len(events_before):]
    assert [e['event'] for e in new_events]==['pcm-prune-authorized','pcm-pruned']
    report=json.loads((tmp_path/'report-000001'/'complete.json').read_text())
    assert report['batch_index']==2
    assert {a['attempt_id'] for a in report['attempts']}=={p.name for p in paths[4:]}
    final=json.loads((tmp_path/'aggregate-000000'/'throughput.json').read_text())
    assert final==throughput_report.summarize(original_rows)
    delta=[json.loads(line) for line in (tmp_path/'report-000001'/'observations.jsonl').read_text().splitlines()]
    assert len(delta)==2 and not delta[-1]['valid_protocol_observation']


@pytest.mark.parametrize('failure',['unfinished','corrupt-pcm','timeout','campaign-lock','run-lock'])
def test_report_only_failure_preserves_pcm(synthetic,tmp_path,monkeypatch,failure):
    import portable
    import throughput
    import throughput_report
    store,bundle=recovery_run(tmp_path,monkeypatch)
    cells=store.plan['cells']
    paths=[finish_fixture(store,c) for c in cells[:-1]]
    if failure=='unfinished':paths.append(store.begin(cells[-1]))
    else:paths.append(finish_fixture(store,cells[-1],valid=False))
    if failure=='corrupt-pcm':
        path=paths[-1]/'tx-a.f64le';path.chmod(0o644);path.write_bytes(b'corrupt')
    def forbidden(*a,**kw):raise AssertionError('report-only launched a cell')
    monkeypatch.setattr(throughput,'execute_plans',forbidden)
    if failure=='timeout':
        def timeout(*a,**kw):raise TimeoutError('fixture report deadline')
        monkeypatch.setattr(throughput_report,'export',timeout)
    lock_path=tmp_path/'.throughput.lock' if failure=='campaign-lock' else store.root/'.run.lock'
    with lock_path.open('a') as lock:
        if failure.endswith('lock'):portable.try_lock(lock)
        args=['report-only','--out',str(tmp_path),'--batch-index','2']
        if failure=='timeout':assert throughput.main(args)==1
        else:
            with pytest.raises(ValueError):throughput.main(args)
    assert all((p/'tx-a.f64le').exists() for p in paths if (p/'result.json').exists())
    assert not list(tmp_path.glob('report-*/complete.json'))
    assert not (store.root/'retention').exists()
    assert all(len(store.attempts(c))==1 for c in cells)


def test_verification_pass_hashes_retained_report_once_and_detects_changes(retained,monkeypatch):
    import interop_kit
    r=retained;r.store.prune_pcm(r.report,[(r.cell,r.new)])
    hashed=[];sha256=interop_kit.sha256
    def counted(path):hashed.append(path);return sha256(path)
    monkeypatch.setattr(interop_kit,'sha256',counted)
    with r.store.verification():
        r.store.row(r.cell);r.store.row(r.cell)
        assert hashed.count(r.report/'observations.jsonl')==1
        path=r.report/'summary.txt';path.write_text(path.read_text()+'changed')
        with pytest.raises(ValueError,match='retained report integrity'):r.store.row(r.cell)
    assert r.store._verification is None


def test_incremental_campaign_report_benchmark(synthetic,tmp_path,monkeypatch):
    from collections import Counter
    from pathlib import Path
    import time
    import throughput
    import throughput_report
    from sweep_runner import base_row
    measurements=[]
    for count in (200,800):
        root=tmp_path/str(count)
        store,bundle=recovery_run(root,monkeypatch,seeds=count-2,batch_cells=100)
        (store.root/'cells').mkdir()
        with store.history.open('wb') as journal:
            for cell in store.plan['cells']:
                attempt=store.root/'attempts'/cell['cell_id']/'000000-fixture';attempt.mkdir(parents=True)
                (attempt/'start.json').write_text('{}\n')
                (attempt/'tx-a.f64le').write_bytes(b'PCM')
                row=base_row(cell,'fixture')|dict(valid_protocol_observation=True,infrastructure_status='ok',
                    cleanup_status='ok',useful_bits=800,connected=True,protocol_outcome='delivery',termination='delivery',
                    cell_id=cell['cell_id'],attempt_id=attempt.name,plan_sha256=store.plan['plan_sha256'],
                    artifacts=sweep.artifact_inventory(attempt),synthetic_payload='x'*(64*1024))
                pin=sweep.digest(row);(attempt/'result.json').write_bytes(sweep.canonical(row)+b'\n')
                binding=dict(cell_id=cell['cell_id'],attempt_id=attempt.name)
                prepare=dict(event='prepare-finalization',**binding,plan_sha256=store.plan['plan_sha256'],
                    commit_event='finished',files={'result.json':row},digests={'result.json':pin})
                for event in (dict(event='started',**binding),prepare,
                              dict(event='finished',**binding,prepare_sha256=sweep.digest(prepare),result_sha256=pin)):
                    journal.write(sweep.canonical(event)+b'\n')
                (store.root/'cells'/f"{cell['cell_id']}.json").write_bytes(sweep.canonical(binding|dict(result_sha256=pin)))
        sizes=[];reads=Counter();parsed=0;verified=Counter()
        export=throughput_report.export;read_text=Path.read_text;loads=json.loads;verify=sweep.RunStore.verified_attempts
        def execute(*a,jobs,launched,state,**kw):
            launched.extend((s,c,s.root/'attempts'/c['cell_id']/'000000-fixture') for s,c in jobs)
            state['stopped']=False
        def counted_export(directory,rows,**kw):sizes.append(len(rows));return export(directory,rows,**kw)
        def counted_read(path,*a,**kw):reads[path]+=1;return read_text(path,*a,**kw)
        def counted_load(raw,*a,**kw):
            nonlocal parsed
            parsed+=len(raw);return loads(raw,*a,**kw)
        def counted_verify(self,cell,**kw):verified[cell['cell_id']]+=1;return verify(self,cell,**kw)
        with monkeypatch.context() as patch:
            patch.setattr(throughput,'execute_plans',execute)
            patch.setattr(throughput_report,'export',counted_export)
            patch.setattr(Path,'read_text',counted_read)
            patch.setattr(json,'loads',counted_load)
            patch.setattr(sweep.RunStore,'verified_attempts',counted_verify)
            started=time.perf_counter()
            assert throughput.run_batches(NS(out=root,workers=1,resume=False,free_floor_bytes=FREE_FLOOR_BYTES),[store],bundle,'fixture',
                                           time.monotonic()+3600,1800)==0
            elapsed=time.perf_counter()-started
        assert sizes==[100]*(count//100)+[count]
        assert sum(sizes)==2*count
        assert {n for p,n in reads.items() if p.name=='result.json'}=={1}
        assert len([p for p in reads if p.name=='result.json'])==count
        assert set(verified.values())=={2}
        assert all(not p.exists() for p in store.root.glob('attempts/*/*/tx-a.f64le'))
        measurements.append((elapsed,parsed))
        print(f'incremental report benchmark: cells={count} batch=100 seconds={elapsed:.3f} parsed_bytes={parsed} exported_rows={sum(sizes)}')
    small,large=measurements
    assert large[1]/small[1]==pytest.approx(4,rel=.03)
    # Exact row and byte counts establish scaling without a fragile wall-clock threshold.
    assert large[0]<7*small[0]


def test_stopped_resume_keeps_later_existing_rows(synthetic,tmp_path,monkeypatch):
    import time
    import throughput
    import throughput_report
    store,bundle=recovery_run(tmp_path,monkeypatch)
    for cell in store.plan['cells']:finish_fixture(store,cell)
    original=[store.row(c) for c in store.plan['cells']]
    verified=[];verify=store.verified_attempts
    def counted(cell,**kw):verified.append(cell['cell_id']);return verify(cell,**kw)
    monkeypatch.setattr(store,'verified_attempts',counted)
    def stopped(*a,state,**kw):state['stopped']=True
    monkeypatch.setattr(throughput,'execute_plans',stopped)
    assert throughput.run_batches(NS(out=tmp_path,workers=1,resume=True,free_floor_bytes=FREE_FLOOR_BYTES),[store],bundle,'fixture',
                                  time.monotonic()+3600,1800)==0
    assert verified==[c['cell_id'] for c in store.plan['cells']]
    assert json.loads((tmp_path/'aggregate-000000'/'throughput.json').read_text())==throughput_report.summarize(original)


def test_report_admission_evidence_is_read_once_and_revalidated(tmp_path,monkeypatch):
    from collections import Counter
    from pathlib import Path
    import interop_kit
    import shrike.qualification as qualification
    from throughput_admission import comparison_group
    from sweep_checks import plan
    cell=sweep.expand(plan())['cells'][0]
    cell['protocol']='pactor3'
    files={}
    for name in ('native','flow','a','b','fidelity','capture'):
        path=tmp_path/name
        path.write_text(json.dumps(dict(source_build={},modes=[])) if name=='fidelity' else name)
        files[name]=dict(path=str(path),sha256=interop_kit.sha256(path))
    receipt=dict(modes=[],bursts=[dict(capture=files['capture'])],
        feeder=dict(test_evidence=dict(junit=files['flow'])),
        evidence=dict(setting_identity='fixture',native_tests=files['native'],
            fidelity_path=files['fidelity']['path'],fidelity_sha256=files['fidelity']['sha256'],
            replay=[files['a']|dict(caller='A'),files['b']|dict(caller='B')]))
    cell['resolved']['throughput_admissions']=[receipt,receipt]
    for endpoint in cell['resolved']['endpoints']:
        endpoint.update(setting_identity='fixture',source_receipt={})
    expected=comparison_group(cell)
    hashed=Counter();parsed=Counter();sha256=interop_kit.sha256;read_text=Path.read_text
    def hash_file(path):hashed[Path(path)]+=1;return sha256(path)
    def parse_file(path,*a,**kw):parsed[path]+=1;return read_text(path,*a,**kw)
    monkeypatch.setattr(interop_kit,'sha256',hash_file)
    monkeypatch.setattr(qualification,'sha256',hash_file)
    monkeypatch.setattr(Path,'read_text',parse_file)
    cache=sweep.EvidenceCache()
    for _ in range(10):assert comparison_group(cell,evidence_cache=cache)==expected
    assert hashed==Counter({Path(v['path']):1 for v in files.values()})
    fidelity=Path(files['fidelity']['path'])
    assert parsed==Counter({fidelity:1})
    fidelity.write_text('{}')
    errors=comparison_group(cell,evidence_cache=cache)[1]
    assert 'PACTOR qualification evidence hash differs' in errors
    assert 'missing native PACTOR waveform fidelity' in errors
    assert hashed[fidelity]==2 and parsed[fidelity]==2
    Path(files['capture']['path']).unlink()
    assert 'missing admission fixture capture' in comparison_group(cell,evidence_cache=cache)[1]
