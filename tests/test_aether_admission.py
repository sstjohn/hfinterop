# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free flow, demand, renderer inventory and evidence refusals."""
import copy
import pytest


def test_aether_peer_free_overcredit():
    from aether.endpoint import Endpoint
    class Pipe:
        def __init__(self):self.calls=[]
        def request(self,req):
            self.calls.append(req)
            return dict(accepted=len(bytes.fromhex(req['hex'])),host_ack_sample=40,admission_sample=40),b''
    ep=Endpoint.__new__(Endpoint);ep.now=40;ep.pipe=Pipe();ep.snapshot=lambda at:dict(native_free=7)
    assert ep.offer(b'x'*8,0,40)['accepted']==0 and not ep.pipe.calls
    assert ep.offer(b'x'*7,0,40)==dict(accepted=7,host_ack_sample=40,admission_sample=40)
    with pytest.raises(ValueError,match='stale'):ep.offer(b'x',7,39)
    for data in (b'',b'x'*257):
        with pytest.raises(ValueError,match='size'):ep.offer(data,0,40)


def test_aether_peer_free_shape_guard():
    from aether.tx import covered
    frame=dict(control=False,mode=19,rv=0,floor=False,follows=0,bytes=512)
    probe=frame|dict(mode=18,rv=2,follows=1,bytes=400)
    inventory=dict(frames=[frame|dict(samples=48000),probe|dict(samples=30000)],tail_samples=900)
    row=dict(frames=[frame],samples=48900)
    assert covered(row,inventory)
    assert covered(dict(frames=[frame|dict(bytes=3)],samples=48900),inventory)
    assert covered(dict(frames=[probe,frame],samples=78900),inventory)
    for changed in (frame|dict(rv=3),frame|dict(mode=20),frame|dict(bytes=513),frame|dict(follows=2)):
        assert not covered(dict(frames=[changed],samples=48900),inventory)
    for samples in (48899,48901):assert not covered(row|dict(samples=samples),inventory)
    assert not covered(row|dict(frames=[frame,frame]),inventory)
    assert not covered(dict(frames=[],samples=900),inventory)


SESSIONS=[dict(bw=500,fast=False,rungs=15,max_data=6),dict(bw=2300,fast=False,rungs=20,max_data=6),
          dict(bw=2300,fast=True,rungs=26,max_data=12)]


def demand_rows():
    return [dict(bw=s['bw'],fast=s['fast'],mode=m,count=n,retry=r,policy=p,bounded=100,reference=100,
                 bounded_frames=[{'payload':[1]}],reference_frames=[{'payload':[1]}])
            for s in SESSIONS for m in range(s['rungs']) for n in range(1,s['max_data']+1) for r in range(4) for p in range(3)]


def test_aether_peer_free_demand_inventory():
    from aether.demand import assess
    header=dict(inventory=dict(sessions=SESSIONS,rv_sequence=[0,0,2,3],policies=3))
    rows=demand_rows();assert assess(header,rows)==(100,[])
    retry=copy.deepcopy(rows);retry[0].update(bounded=0,reference=0);assert assess(header,retry)==(100,[])
    empty=copy.deepcopy(rows);empty[0].update(bounded_frames=[],reference_frames=[])
    assert assess(header,empty)[1]==['invalid native round accounting']
    duplicate=copy.deepcopy(rows);duplicate[-1]=duplicate[-2]
    assert assess(header,duplicate)[1]==['incomplete Aether native round inventory']
    assert assess(header,rows[:-1])[1]==['incomplete Aether native round inventory']
    # A capture without the fast session's rounds is incomplete.
    assert assess(header,[r for r in rows if r['fast'] is False])[1]==['incomplete Aether native round inventory']
    for field,value,error in (('reference',16385,'host-queue-demand-exceeded'),('bounded',99,'host-queue-round-shortened'),
                              ('bounded_frames',[],'host-queue-round-shortened'),('reference',-1,'invalid native round accounting')):
        bad=copy.deepcopy(rows);bad[0][field]=value
        assert error in assess(header,bad)[1]


def test_aether_tx_inventory_follows_the_native_sessions():
    from aether.tx import expected_ids
    ids=expected_ids([dict(bw=500,rungs=15,max_data=6,rvs=[0,2,3],controls=3),dict(bw=2300,rungs=26,max_data=12,rvs=[0,2,3],controls=3)])
    assert '2300-25-3-12-2-3' in ids and '500-14-0-6-0-0' in ids
    assert '500-14-0-7-0-0' not in ids and '2300-26-0-1-0-0' not in ids and '500-0-1-1-0-0' not in ids


def tx_plan(out,seconds):
    import json
    from aether.tx import SETTINGS
    sessions=[dict(bw=bw,rungs=1,max_data=2,rvs=[0],controls=1) for bw in SETTINGS]
    catalog=[dict(bw=bw,controls=[.4,3.2],connect=[0,0],tail=10,resample=2,rungs=[dict(bytes=8,seconds=seconds)]) for bw in SETTINGS]
    frame=lambda **k:dict(control=False,mode=0,rv=0,floor=False,follows=0,payload=[1]*8)|k
    rows=[];omitted=[]
    for bw in SETTINGS:
        for seed in range(4):
            for count in (1,2):
                name=f'{bw}-0-0-{count}-0-{seed}'
                if count*seconds>29:omitted.append(name);continue
                rows.append(dict(id=name,bw=bw,seed=seed,frames=[frame(follows=count-i-1) for i in range(count)],baseband=[100]*count))
            rows.append(dict(id=f'{bw}-connect-{seed}',bw=bw,seed=seed,frames=[frame(follows=1),frame()],baseband=[100,100]))
            for floor in ('false','true'):
                rows.append(dict(id=f'{bw}-control-{floor}-{seed}',bw=bw,seed=seed,
                    frames=[dict(control=True,mode=0,rv=0,floor=floor=='true',follows=0,payload=[seed]*7)],baseband=[50]))
    for name,value in (('sessions',sessions),('catalog',catalog),('omitted',omitted),('manifest',rows)):
        (out/f'{name}.json').write_text(json.dumps(value))
    return rows


def test_aether_tx_inventory_omits_exactly_the_trains_past_the_keydown_budget(tmp_path,monkeypatch):
    import json
    from aether import tx
    from aether.tx import verify_inventory
    monkeypatch.setattr(tx,'declared_rvs',lambda:[0])
    rows=tx_plan(tmp_path,20)
    assert [r['id'] for r in verify_inventory(tmp_path)[0]]==[r['id'] for r in rows]
    assert json.loads((tmp_path/'omitted.json').read_text())[0]=='500-0-0-2-0-0'
    (tmp_path/'omitted.json').write_text('[]')
    with pytest.raises(ValueError,match='omissions'):verify_inventory(tmp_path)
    rows=tx_plan(tmp_path,10)
    (tmp_path/'manifest.json').write_text(json.dumps([r for r in rows if r['id']!='2300-0-0-2-0-3']))
    with pytest.raises(ValueError,match='incomplete'):verify_inventory(tmp_path)


def test_aether_tx_inventory_carries_every_declared_redundancy_version(tmp_path,monkeypatch):
    import json
    from aether import tx
    tree=tmp_path/'tree/core/aether-link/src';tree.mkdir(parents=True)
    (tree/'granted.rs').write_text('/// The redundancy version of each transmission of a block (ADR-0043).\n'
                                   'const RV_SEQUENCE: [u8; 4] = [0, 0, 2, 3];\n')
    monkeypatch.setattr(tx,'source',lambda offline:tmp_path/'tree')
    assert tx.declared_rvs()==[0,2,3]
    out=tmp_path/'out';out.mkdir();tx_plan(out,10)
    for rvs in ([0],[0,2],[0,1,2,3]):
        (out/'sessions.json').write_text(json.dumps([dict(bw=bw,rungs=1,max_data=2,rvs=rvs,controls=1) for bw in tx.SETTINGS]))
        with pytest.raises(ValueError,match='RV_SEQUENCE'):tx.verify_inventory(out)
    # Each air is checked, not only the first.
    for first,second in (([0,2,3],[0,2]),([0,2],[0,2,3])):
        (out/'sessions.json').write_text(json.dumps([dict(bw=bw,rungs=1,max_data=2,rvs=rvs,controls=1)
                                                     for bw,rvs in zip(tx.SETTINGS,(first,second))]))
        with pytest.raises(ValueError,match='RV_SEQUENCE'):tx.verify_inventory(out)
    # Only a declaration at the start of a line counts.
    (tree/'granted.rs').write_text('// const RV_SEQUENCE: [u8; 4] = [0, 1, 2, 3];\n'
                                   'const RV_SEQUENCE: [u8; 4] = [0, 0, 2, 3];\n')
    assert tx.declared_rvs()==[0,2,3]
    (tree/'granted.rs').write_text('const RV_SEQUENCE_X: [u8; 1] = [0];\n')
    with pytest.raises(ValueError,match='declares no RV_SEQUENCE'):tx.declared_rvs()


def test_aether_composition_sample_draws_rv_from_the_native_sequence():
    """Every train the fixture generator's sample() builds keys rv 0 or a draw from the native sequence."""
    import re
    from pathlib import Path
    text=(Path(__file__).resolve().parents[1]/'aether/fixtures.rs').read_text()
    body=text[text.index('fn sample('):];body=body[:body.index('\n}\n')]
    assert 'rvs:&[u8]' in body.split('{',1)[0]
    assert re.search(r'sample\(&mut random,[^;]*&rvs\(\)',text)
    def tuples(s):
        for start in (m.start() for m in re.finditer(r'\((?:true|false),',s)):
            depth=0
            for i in range(start,len(s)):
                depth+={'(':1,')':-1}.get(s[i],0)
                if depth==0:yield s[start+1:i];break
    def fields(t):
        out,depth,cur=[],0,''
        for c in t:
            if c==',' and depth==0:out.append(cur);cur='';continue
            depth+={'(':1,')':-1,'[':1,']':-1}.get(c,0);cur+=c
        return out+[cur]
    rvs=[fields(t)[2].strip() for t in tuples(body)]
    assert len(rvs)>=5 and set(rvs)<={'0','rvs[r.below(rvs.len())]'},rvs


def test_aether_tx_reservation_follows_native_durations(monkeypatch):
    from aether import tx
    monkeypatch.setattr(tx,'BATCH',2)
    tables={500:dict(tail=10,resample=2)}
    rows=[dict(bw=500,seed=s,baseband=b) for s,b in ((0,[100]),(1,[300,300]),(0,[40]),(2,[100]))]
    # kept: seed 0 at 4 bytes a sample; batch: four f32 renders of the longest pair
    assert tx.reservation(rows,tables)==4*(220+100)+16*(220+1220)+tx.MARGIN
    rows[1]['baseband']=[300]
    assert tx.reservation(rows,tables)==4*(220+100)+16*(220+620)+tx.MARGIN
    rows[2]['baseband']=[1000]
    assert tx.reservation(rows,tables)==4*(220+2020)+16*(2020+220)+tx.MARGIN


def tx_render(out,row,scale=1.0):
    import json
    import numpy as np
    n=(sum(row['baseband'])+10)*2;raw=(np.sin(np.arange(n)*.3)*.5).astype('<f4');raw[-20:]=0
    cal=(raw.astype('<f8')*(.12/np.sqrt(np.dot(raw.astype('<f8'),raw.astype('<f8'))/np.count_nonzero(raw)))*scale).astype('<f4')
    for prefix in ('ordinary','staged'):
        raw.tofile(out/f"{row['id']}.{prefix}.f32le")
    cal.tofile(out/f"{row['id']}.cal.f32le");cal.tofile(out/f"{row['id']}.ordinary-cal.f32le")
    if row['seed']==0:
        for name in ('rx','ordinary-rx'):(out/f"{row['id']}.{name}.json").write_text(json.dumps([dict(rung=0)]))


def test_aether_tx_keeps_only_the_received_capture_and_admission_renders_again(tmp_path,monkeypatch):
    import json
    import shutil
    import numpy as np
    from aether import tx
    from throughput_admission import burst_measurement
    out=tmp_path/'tx';out.mkdir()
    rows=[r for r in tx_plan(out,20) if r['bw']==500];tables={500:json.loads((out/'catalog.json').read_text())[0]}
    def render(out,base,first,end,dest):
        shutil.copy(out/'catalog.json',dest/'ordinary-catalog.json')
        for row in rows[first:end]:tx_render(dest,row)
    def generate(base,dest):
        dest.mkdir();tx_plan(dest,20);(dest/'compose.json').write_text('[{"max_abs_error": 0.0}]')
    monkeypatch.setattr(tx,'render',render);monkeypatch.setattr(tx,'generate',generate);monkeypatch.setattr(tx,'BATCH',5)
    (out/'compose.json').write_text('[{"max_abs_error": 0.0}]')
    monkeypatch.setattr(tx,'verify_inventory',lambda out:(rows,tables))
    monkeypatch.setattr(tx,'verify_composition',lambda *args:{})
    with (out/'measured.jsonl').open('x') as journal:
        for _,record in tx.rendered(out,None,rows,tables,out):journal.write(json.dumps(record)+'\n')
    assert sorted(p.name for p in out.glob('*.f32le'))==sorted(f"{r['id']}.cal.f32le" for r in rows if r['seed']==0)
    check=lambda:tx.inspect(out,dict(binding='b'*64))
    result=check()['settings'][500]
    assert [p.name for p in tmp_path.iterdir()]==['tx']
    assert [m['id'] for m in result['modes']]==['500-0-0-1-0','500-connect','500-control-false','500-control-true']
    assert [(b['mode'],b['fixture_seed'],'capture' in b) for b in result['bursts'] if b['mode']=='500-0-0-1-0']==[
        ('500-0-0-1-0',s,s==0) for s in range(4)]
    for name,change in (('sessions.json',lambda v:v[0].update(max_data=1)),('manifest.json',lambda v:v[0]['frames'][0]['payload'].__setitem__(0,2)),
                        ('compose.json',lambda v:v[0].update(max_abs_error=1e-9))):
        original=(out/name).read_text();value=json.loads(original);change(value);(out/name).write_text(json.dumps(value))
        with pytest.raises(ValueError,match='plan differs: '+name):check()
        (out/name).write_text(original)
    (tmp_path/'.aether-tx-killed').mkdir();(tmp_path/'.aether-tx-killed/x.f32le').write_bytes(b'0'*8);check()
    assert [p.name for p in tmp_path.iterdir()]==['tx']
    journal=(out/'measured.jsonl').read_text();records=[json.loads(line) for line in journal.splitlines()]
    def forged(change):
        edited=json.loads(json.dumps(records));change(edited)
        (out/'measured.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in edited))
    seed1=next(i for i,r in enumerate(rows) if r['seed']==1)
    forged(lambda r:r[seed1]['measured'].update(upper_hz=1.,width_hz=.5,fixture_sha256='f'*64) or r[seed1].update(raw_sha256='0'*64))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    forged(lambda r:r[seed1]['measured'].update(upper_hz=1.,width_hz=.5))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    kept=out/'500-0-0-1-0-0.cal.f32le';original=kept.read_bytes()
    x=np.frombuffer(original,'<f4');y=np.random.default_rng(1).standard_normal(len(x));y[x==0]=0
    y=(y*.12/np.sqrt(np.dot(y,y)/np.count_nonzero(y))).astype('<f4');y.tofile(kept)
    forged(lambda r:None)
    with pytest.raises(ValueError,match='kept capture differs'):check()
    forged(lambda r:r[0].update(capture=tx.capture(kept),measured=json.loads(json.dumps(burst_measurement(y.astype('<f8'))))))
    with pytest.raises(ValueError,match='differs from its native render'):check()
    kept.write_bytes(original);forged(lambda r:None);check()
    rx=out/'500-0-0-1-0-0.rx.json';rx.write_text('[{"rung": 1}]')
    with pytest.raises(ValueError,match='kept RX differs'):check()
    tx_render(out,rows[0]);(out/'500-0-0-1-0-0.ordinary.f32le').unlink();(out/'500-0-0-1-0-0.staged.f32le').unlink()
    (out/'500-0-0-1-0-0.ordinary-cal.f32le').unlink();check()
    forged(lambda r:r.pop())
    with pytest.raises(ValueError,match='incomplete Aether TX measurements'):check()
    (out/'measured.jsonl').unlink()
    with pytest.raises(ValueError,match='no measurement journal'):check()
    assert [p.name for p in tmp_path.iterdir()]==['tx']
    row=dict(next(r for r in rows if r['seed']==1),id='500-0-0-1-0-9')
    tx_render(out,row);(out/'500-0-0-1-0-9.ordinary.f32le').write_bytes(b'\0'*8)
    with pytest.raises(ValueError,match='renderer differs'):tx.measure(out,row,tables[500])
    tx_render(out,row,scale=1.01)
    with pytest.raises(ValueError,match='scalar differs'):tx.measure(out,row,tables[500])
    tx_render(out,row);assert 'capture' not in tx.measure(out,row,tables[500])


def test_aether_peer_free_executed_tests(tmp_path):
    from aether.qualification import passed
    path=tmp_path/'green.xml'
    for status in ('skipped','failure','error'):
        path.write_text(f'<testsuite><testcase name="required"><{status}/></testcase></testsuite>')
        with pytest.raises(ValueError,match='executed'):passed(path,['required'])
    path.write_text('<testsuite><testcase name="required"/></testsuite>');passed(path,['required'])
    with pytest.raises(ValueError,match='executed'):passed(path,['absent'])


def test_qualification_evidence_hashed_once_until_rewritten(monkeypatch,tmp_path):
    import os
    import time
    import interop_kit
    from interop_kit import sha256,verify_evidence
    evidence=tmp_path/'capture.f32le';evidence.write_bytes(b'a'*64);record=tmp_path/'identity.json'
    os.utime(evidence,(1,1))  # a rewrite then changes mtime even on coarse-tick filesystems
    now=time.time_ns;monkeypatch.setattr(time,'time_ns',lambda:now()+10**10)
    hashed=[];monkeypatch.setattr(interop_kit,'sha256',lambda path:hashed.append(path) or sha256(path))
    r=dict(sha256='0'*64,evidence=[dict(path=str(evidence),sha256=sha256(evidence))])
    verify_evidence(r,record);verify_evidence(r,record);assert len(hashed)==1
    evidence.write_bytes(b'b'*64)
    with pytest.raises(ValueError,match='evidence differs'):verify_evidence(r,record)
    assert len(hashed)==2


def test_aether_peer_free_replay_requires_complete_inventory(tmp_path):
    from aether.qualification import verify_replay
    (tmp_path/'replay-twice.json').write_text('[]')
    with pytest.raises(ValueError,match='inventory'):verify_replay(tmp_path,{})


def test_aether_peer_free_snapshot_limits_both_ownership_classes():
    from aether.endpoint import Endpoint
    class Pipe:
        def request(self,req):return dict(sample=480,host_pending=16377,native_arq=49152,admitted=65529),b''
    ep=Endpoint.__new__(Endpoint);ep.pipe=Pipe()
    assert ep.snapshot(480)['native_free']==7
    with pytest.raises(ValueError,match='stale'):ep.snapshot(481)


def test_aether_peer_free_shared_feeder_retains_arq():
    from throughput_workload import Feeder,Payload,HIGH
    class Endpoint:
        def __init__(self):self.host=self.arq=self.admitted=0
        def snapshot(self,at):
            return dict(sample=at,host_pending=self.host,native_arq=self.arq,
                native_free=min(HIGH-self.host,65536-self.host-self.arq),encoded_storage=65536,admitted=self.admitted)
        def offer(self,blob,offset,at):
            self.host+=len(blob);self.admitted+=len(blob)
            return dict(accepted=len(blob),host_ack_sample=at,admission_sample=at)
    ep=Endpoint();feeder=Feeder(Payload('A',HIGH*2+7),ep,lambda e:None,native_bound=65536)
    feeder.stage(0,deadline=999);assert ep.host==HIGH
    ep.host-=256;ep.arq=256
    feeder.stage(1,deadline=999);assert ep.host==HIGH and ep.arq==256
    assert feeder.offered==HIGH+256


def test_a_shortened_native_round_still_writes_the_qualification(tmp_path,monkeypatch):
    import json
    from aether import qualification as q
    from interop_kit import sha256
    from throughput_demand import COVERAGE,defect,produced,write_capture
    from throughput_workload import Payload
    base=dict(binding='b'*64,python='/python',artifact='/artifact');out=tmp_path/'out'
    for name in ('native-demand','native-flow','native-reference','tx-fixtures','cache/aether'):(tmp_path/name if name.startswith('cache') else out/name).mkdir(parents=True)
    monkeypatch.setattr(q,'validate_base',lambda:base);monkeypatch.setattr(q,'cache',lambda:tmp_path/'cache')
    monkeypatch.setattr(q,'passed',lambda *args:None);monkeypatch.setattr(q,'verify_replay',lambda *args:None)
    sessions=[dict(bw=bw,fast=False,rungs=1,max_data=1) for bw in q.SETTINGS]
    rows=[dict(bw=bw,fast=False,mode=0,count=1,retry=0,policy=0,bounded=900,reference=900,
               bounded_frames=[{'mode':0}],reference_frames=[{'mode':0}]) for bw in q.SETTINGS]
    rows[0]['bounded']=899
    header=dict(kit='aether',implementation=base['binding'],inventory=dict(sessions=sessions,rv_sequence=[0],policies=1))
    for name in ('capture','replay'):write_capture(out/f'native-demand/{name}.jsonl',header,rows)
    demand=produced('aether',out/'native-demand/capture.jsonl',out/'native-demand/replay.jsonl',900,COVERAGE)
    (out/'native-demand/round-demand.json').write_text(json.dumps(demand))
    summary=dict(host_pending=16384,native_arq=4096,short_offer_bytes=7);captures=[]
    for k in range(2):
        path=out/f'native-flow/{k}.json';path.write_text(json.dumps(summary));captures.append(dict(path=str(path),sha256=sha256(path)))
    (out/'native-flow/flow.json').write_text(json.dumps(dict(summary,candidate_binding=base['binding'],captures=captures)))
    references=[]
    for bw in q.SETTINGS:
        for n in (519,16391):
            path=out/f'native-reference/{bw}-{n}.json'
            path.write_text(json.dumps(dict(bytes=n,payload=list(Payload('A',n).read(0,n)),connected=True,closed=True,tail_samples=240000)))
            references.append(dict(path=str(path),sha256=sha256(path),bw=bw,bytes=n))
    (out/'native-reference/native.json').write_text(json.dumps(dict(candidate_binding=base['binding'],sessions=references,
        isolation=dict(sockets=[dict(denied=True)],device=dict(denied=True)),cleanup=dict(returncode=0))))
    tx=dict(composition={},settings={bw:dict(modes=[dict(id=f'{bw}-0-0-1-0',kind='data',rate_ceiling_bps=100)],
        bursts=[dict(mode=f'{bw}-0-0-1-0',payload_bytes=64),dict(mode=f'{bw}-0-0-1-0',payload_bytes=96)],shapes={}) for bw in q.SETTINGS})
    monkeypatch.setattr(q,'inspect',lambda *args:tx);(out/'tx-fixtures/tx.json').write_text(json.dumps(tx))
    monkeypatch.setattr(q,'validate_admission',lambda r,d,bw,demand=True:
        __import__('throughput_admission').validate_demand(r,d,bw) if demand else [])
    import portable
    with (out/'.run.lock').open('a') as held:
        portable.try_lock(held)
        with pytest.raises(ValueError,match='active admission'):q.admit(out)
    assert not (tmp_path/'cache/aether/throughput-qualified.json').exists()
    r=q.admit(out)
    assert (tmp_path/'cache/aether/throughput-qualified.json').exists()
    assert all(not e['path'].endswith('.run.lock') for e in r['evidence'])
    admission=r['admissions']['2300']
    assert admission['feeder']['largest_burst_bytes']==96 and admission['feeder']['native_round_demand']==demand
    d=q.descriptor(base)
    assert defect([admission,admission],[d,d],2300)[0]=='native-round-demand-unverified'
    assert 'host-queue-round-shortened' in defect([admission,admission],[d,d],2300)[1]


def test_aether_replay_reserves_each_session_before_it_writes(tmp_path,monkeypatch):
    import shutil
    from pathlib import Path
    from types import SimpleNamespace
    from aether import probes
    seen=[]
    monkeypatch.setattr(shutil,'disk_usage',lambda path:seen.append(Path(path)) or SimpleNamespace(free=probes.SESSION-1))
    with pytest.raises(ValueError,match='Aether replay session needs'):probes.replay_once(tmp_path/'first',{},False)
    assert seen==[tmp_path] and not (tmp_path/'first').exists()
    assert probes.SESSION==32*(1800*48000+240000)+1024**3
