# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free repeated campaigns retain channel exclusions and reject kit failures."""
import copy
import importlib
import json
from types import SimpleNamespace

import pytest


@pytest.fixture(params=['mercury','freedata','ion','data2g','aether'])
def campaign(request,monkeypatch,tmp_path):
    module=importlib.import_module(request.param+'.campaign')
    cells=[dict(cell_id=name,resolved=dict(deadlines=dict(wall_seconds=1))) for name in ('valid','clipped')]
    plan=dict(cells=cells,estimated_audio_bytes=1)
    worker=dict(returncode=0,error=None,live_processes=0,cleanup_status='ok')
    valid=dict(infrastructure_status='ok',cleanup_status='ok',valid_protocol_observation=True,
               protocol_outcome='administrative-deadline',termination='administrative-deadline',
               workers={'A':worker,'B':worker},channels={'A->B':{'linear_valid':True},'B->A':{'linear_valid':True}})
    clipped=copy.deepcopy(valid)
    clipped.update(infrastructure_status='invalid-channel',valid_protocol_observation=False)
    clipped['channels']['A->B']['linear_valid']=False
    rows={repetition:[copy.deepcopy(valid),copy.deepcopy(clipped)] for repetition in ('first','second')}
    executions=[];reports={};state=SimpleNamespace(corrupt_pcm=False)

    class Store:
        def __init__(self,root,plan):
            self.root=root;self.plan=plan
            for cell in cells:
                attempt=root/'attempts'/cell['cell_id']/'attempt'
                attempt.mkdir(parents=True)
                for name in ('events.jsonl','tx-a.f64le','tx-b.f64le','rx-a.f64le','rx-b.f64le'):
                    (attempt/name).write_bytes(b'same evidence')
        def row(self,cell):
            repetition=self.root.name.split('-')[0]
            return rows[repetition][cells.index(cell)]|dict(cell_id=cell['cell_id'],attempt_id='attempt')
        def export(self):pass

    def export(path,observations):
        reports[path.name]=copy.deepcopy(observations)
        path.mkdir();(path/'summary.txt').write_text('common report\n')

    def execute(stores,*a,**k):
        root=stores[0].root;executions.append(root.name)
        if state.corrupt_pcm and root.name=='second-0':
            (root/'attempts'/'clipped'/'attempt'/'rx-b.f64le').write_bytes(b'different evidence')

    monkeypatch.setattr(module,'validate',lambda:(None,{'admissions':{str(bw):{} for bw in module.SETTINGS}}))
    monkeypatch.setattr(module,'require_validation',lambda *a: {})
    monkeypatch.setattr(module,'build_plans',lambda *a,**k:dict(plans=[plan],blocked_reasons=[]))
    monkeypatch.setattr(module.shutil,'disk_usage',lambda p:SimpleNamespace(free=10**15))
    monkeypatch.setattr(module,'RunStore',Store)
    monkeypatch.setattr(module,'execute_plans',execute)
    monkeypatch.setattr(module,'export',export)
    state.run=lambda:module.run(tmp_path/'campaign','validation.json')
    state.out=tmp_path/'campaign';state.rows=rows;state.executions=executions;state.reports=reports
    return state


def test_channel_exclusion_reaches_second_pass_and_repeatability(campaign):
    campaign.run()
    assert campaign.executions==['first-0','second-0']
    assert list(campaign.reports)==['report-first','report-second']
    assert campaign.reports['report-first'][1]['infrastructure_status']=='invalid-channel'
    receipt=json.loads((campaign.out/'repeatability.json').read_text())
    assert receipt['repeated_identically'] and receipt['independent_replicates']==1
    assert [c['cell_id'] for c in receipt['cells']]==['valid','clipped']
    assert all(len(c['sha256'])==5 for c in receipt['cells'])
    assert receipt['cells'][0]['excluded_reasons']==[]
    assert receipt['cells'][1]['excluded_reasons']==[
        'infrastructure_status=invalid-channel','valid_protocol_observation=False']


@pytest.mark.parametrize('failure',[
    {'infrastructure_status':'adapter-crash','valid_protocol_observation':False},
    {'cleanup_status':'failed'},
    {'infrastructure_status':'not-run','valid_protocol_observation':False},
    {'infrastructure_status':'ok','valid_protocol_observation':False},
    {'infrastructure_status':'not-applicable','valid_protocol_observation':False},
    {'reason':'native admission failed'},
    {'reason_code':'native-round-demand-unverified'},
    {'workers':{'A':{'returncode':1,'cleanup_status':'ok'}}},
    {'workers':{'A':{'returncode':0,'cleanup_status':'failed'}}},
    {'workers':{'A':{'returncode':0,'error':'cleanup failed'}}},
    {'workers':{'A':{'returncode':0,'live_processes':1}}},
    {'attempt_cleanup':[{'status':'failed'}]},
    {'close_status':'infrastructure-failure'},
    {'channels':{}},
    {'protocol_outcome':None},
])
def test_infrastructure_failure_remains_fatal_after_report(campaign,failure):
    campaign.rows['first'][1].update(failure)
    with pytest.raises(ValueError,match='first: missing or invalid common throughput observation'):
        campaign.run()
    assert campaign.executions==['first-0']
    assert 'report-first' in campaign.reports
    assert not (campaign.out/'repeatability.json').exists()


@pytest.mark.parametrize('change',['validity','reason','channel','pcm'])
def test_repeatability_requires_same_exclusion_and_evidence(campaign,change):
    row=campaign.rows['second'][1]
    if change=='validity':row.update(infrastructure_status='ok',valid_protocol_observation=True)
    elif change=='reason':row['reason']='clipping or nonfinite samples'
    elif change=='channel':row['channels']['A->B']['levels']={'rx':{'clipping_count':2}}
    else:campaign.corrupt_pcm=True
    with pytest.raises(ValueError,match='same-seed common .* differs'):
        campaign.run()
    assert campaign.executions==['first-0','second-0']
    assert not (campaign.out/'repeatability.json').exists()


def test_repeatability_rejects_exclusion_moving_to_another_cell(campaign):
    campaign.rows['second'].reverse()
    with pytest.raises(ValueError,match='same-seed common observation differs: valid'):
        campaign.run()
    assert not (campaign.out/'repeatability.json').exists()
