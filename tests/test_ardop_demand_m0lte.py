# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pure contracts. No .NET compilation, execution, or pinned Python import."""
import copy
import hashlib
import json
from pathlib import Path
import pytest
from ardop import m0lte_demand_support as support
from ardop.demand_capture import original_payload, assess, COVERAGE, interval
from ardop.m0lte_demand_trace import trace_intervals
from ardop.m0lte_demand_capture import validate_runs, FINGERPRINT


@pytest.fixture
def source(tmp_path, monkeypatch):
    files = {support.ENGINE: 'int _dataInProcessLength;\nList<byte> _outbound;\n',
             support.HOST: 'var x = Engine.OutboundCount;\n',
             support.LADDER: '\n'.join(f'byte[] Modes{bw} = [{ladder}];' for bw, ladder in (
                 (200,'0x48, 0x42, 0x40, 0x44, 0x46'), (500,'0x48, 0x42, 0x40, 0x50, 0x52, 0x54'),
                 (1000,'0x4C, 0x4A, 0x50, 0x60, 0x62, 0x64'), (2000,'0x4C, 0x4A, 0x50, 0x60, 0x70, 0x72, 0x74'))),
             support.BASE+'ArdopFrameInfo.cs': '\n'.join(
                 f'0x{ft:02X} or 0x{ft+1:02X} => new ArdopFrameInfo(type, name, odd, {carriers}, ArdopModulation.Psk4, 100, {size}, 32, 30),'
                 for ft, carriers, size in ((0x48,1,16),(0x42,1,16),(0x40,1,64),(0x44,1,108),(0x46,1,128),
                 (0x4c,1,32),(0x4a,1,64),(0x50,2,64),(0x52,2,108),(0x54,2,128),
                 (0x60,4,64),(0x62,4,108),(0x64,4,128),(0x70,8,64),(0x72,8,108),(0x74,8,128)))}
    constants = dict(DataNakMin=0, DataNakMax=31, DataAckMin=224, Break=35, Idle=36,
                     Disc=41, End=44, ConRejBusy=45, ConRejBw=46, IdFrame=48, Ping=62, PingAck=61,
                     ConReqMin=49, ConReqMax=56)
    constants.update({f'ConReq{bw}{kind}':49+i for i,(kind,bw) in enumerate(
        (k,b) for k in ('M','F') for b in (200,500,1000,2000))})
    constants.update({f'ConAck{bw}':57+i for i,bw in enumerate((200,500,1000,2000))})
    files[support.BASE+'ArdopFrameType.cs']='\n'.join(f'public const byte {k} = 0x{v:02X};' for k,v in constants.items())
    files[support.BASE+'ArdopFrameInfo.cs']=' '.join('ArdopFrameType.'+k for k in constants)+'\n// 200 Hz class data.\n'+files[support.BASE+'ArdopFrameInfo.cs']
    methods=['EncodeControl','EncodeDataFrame','EncodeConReq','EncodeConAck','EncodeIdFrame','EncodePing','EncodePingAck','EncodeDataAck','EncodeDataNak']
    files[support.BASE+'ArdopFrameCodec.cs']='\n'.join('public static byte[] '+m+'() {}' for m in methods)
    files[support.ENGINE]+='\n'.join('ArdopFrameCodec.'+m+'();' for m in methods)
    files[support.ENGINE]+='\n'.join('EncodeControl(ArdopFrameType.'+k+');' for k in ('Break','Idle','Disc','End','ConRejBusy','ConRejBw'))
    files[support.ENGINE]+='private static int Negotiate() => '+','.join('=> ArdopFrameType.ConAck'+str(b) for b in (200,500,1000,2000))+'; private static int ConAckBandwidth'
    files[support.BASE+'Arq/ArdopArqTypes.cs']='ConReqFrameType() => '+','.join('=> ArdopFrameType.'+k for k in constants if k.startswith('ConReq') and k[-1] in 'MF')+'};'
    for name, content in files.items():
        p=tmp_path/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(content)
    v=dict(files={name:hashlib.sha256(content.encode()).hexdigest() for name,content in files.items()},references=support.scan(tmp_path))
    review=dict(schema='fixture',variants={'pinned':v})
    monkeypatch.setattr(support,'pinned_audit',lambda:copy.deepcopy(review))
    return tmp_path


@pytest.mark.parametrize('change',['add','remove','move','edit','surrounding','new-file','missing'])
def test_audit_fails_closed(source,change):
    assert support.audit_complete(support.source_audit(source))
    p=source/support.ENGINE;s=p.read_text()
    if change=='add':s+='x = OutboundCount;\n'
    if change=='remove':s=s.replace('int _dataInProcessLength;\n','')
    if change=='move':s='\n'+s
    if change=='edit':s=s.replace('int ','long ')
    if change=='surrounding':s+='void OtherDispatch() {}\n'
    if change=='new-file':(p.parent/'Other.cs').write_text('var x = _outbound;')
    p.write_text(s)
    if change=='missing':p.unlink()
    assert not support.audit_complete(support.source_audit(source))
    with pytest.raises(ValueError,match='source differs'):support.inventory(source,500)


@pytest.mark.parametrize('bw,count,cases',[(200,10,1000),(500,12,1204),(1000,12,1204),(2000,14,1408)])
def test_inventory_and_matrix(source,bw,count,cases):
    from ardop.demand_inventory import inventory
    from ardop.demand_matrix import declaration
    modes=inventory('m0lte',bw,source)
    data=[m for m in modes if m['kind']=='data']
    assert len(data)==count
    controls={m['native_type'] for m in modes if m['kind']=='control'}
    assert len(controls)==85 and {0x2d,0x3d,0x3e}<=controls
    matrix=declaration('m0lte',modes,65535)
    assert len(matrix['cases'])==cases
    assert all(c['bound']<65536 and c['parity']==int(c['mode'],16)%2 for c in matrix['cases'])
    assert len({json.dumps(c,sort_keys=True) for c in matrix['cases']})==cases
    assert {c['entry'] for c in matrix['cases']}==set(support.ENTRIES)-{'ack-down','turn-init'}
    assert all(c['parity']==0 and c['mode']==data[count//2//2*2]['id'] for c in matrix['cases'] if c['entry'].startswith('connect-'))
    assert not any(c['entry']=='ack-up' and c['window']=='partial' for c in matrix['cases'])
    assert all(c['window']=='final' for c in matrix['cases'] if c['entry']=='completion')
    assert all(c['reason'] and c['source'] for c in matrix['unreachable'])
    assert sum(u.get('case',{}).get('entry')=='ack-down' for u in matrix['unreachable'])==count*6
    assert sum(u.get('case',{}).get('entry')=='turn-init' for u in matrix['unreachable'])==count*6


def host(b,at,queue=8,admitted=8,added=0,usable=True):
    return dict(event='HOST',stage='HOST',barrier=b,at=at,queue=queue,admitted=admitted,
                added=added,usable=usable,native_free=65536-(queue-added))


def read(b,at,stage='RX',offset=0,count=4,fresh=4,pattern=0,mode='0x48'):
    return dict(event='read',stage=stage,barrier=b,at=at,reader='ArdopArqEngine.cs:1240',
                offset=offset,bytes=count,fresh_bytes=fresh,payload_hex=original_payload(offset,count,pattern).hex(),
                mode=mode,triggered=True)


def row():
    return dict(kit='m0lte',trace_version=2,case=dict(entry='idle-resume',mode='0x48',pattern=0,window='partial'),
                queue_bound=8,available=8,initial_admitted=8,queue_origin=0,retained_ranges=[],
                events=[host(0,0),read(1,480),host(1,480),host(2,960)],
                consumed_original=4,triggered_consumed=4,reads=1,native_capacity=65536,native_host_free=65528,
                final_origin=0,final_admitted=8,final_queue=8)


def test_reads_before_and_after_host_use_different_intervals():
    r=row()
    r['events'].insert(3,read(1,480,stage='TIMERS',offset=0,count=8,fresh=4))
    r['reads']=2
    assert trace_intervals(r)['totals']==[4,4]
    # Move the second read before that same barrier's HOST: both belong to the
    # previous interval. This must change the maximum, even at identical bus time.
    r['events'][3]['stage']='RX'
    r['events'][2],r['events'][3]=r['events'][3],r['events'][2]
    r['consumed_original']=r['triggered_consumed']=8
    assert trace_intervals(r)['totals']==[8,0]


def test_unusable_host_does_not_close_interval():
    r=row();r['events'][2]['usable']=False
    assert trace_intervals(r)['totals']==[4]


@pytest.mark.parametrize('change',['phase','missing-host','duplicate-host','same-time','invalid-block','payload','fresh','final-ledger','capacity','read-count','inline-before-marker'])
def test_invalid_trace_refused(change):
    r=row()
    if change=='phase':r['events'][1]['stage']='POLL'
    if change=='missing-host':r['events'].pop(2)
    if change=='duplicate-host':r['events'].insert(3,host(1,480))
    if change=='same-time':r['events'][-1]['at']=480
    if change=='invalid-block':r['events'][-1]['at']=957
    if change=='payload':r['events'][1]['payload_hex']='00000000'
    if change=='fresh':r['events'][1]['fresh_bytes']=0
    if change=='final-ledger':r['final_origin']=1
    if change=='capacity':r['native_capacity']=65535
    if change=='read-count':r['reads']=0
    if change=='inline-before-marker':r['events'][1]['stage']='HOST'
    with pytest.raises(ValueError):trace_intervals(r)


def synthetic(source, *, current=False):
    modes=support.inventory(source,200);matrix=support.declaration(modes)
    sizes={m['id']:m['setup_frame_bytes'] for m in modes if m['kind']=='data'}
    rows=[]
    for c in matrix['cases']:
        bound=c['bound'];retained=sizes[c['from_mode']] if c['from_mode'] else 0
        r=row();r.update(case=c,queue_bound=bound,available=bound,initial_admitted=bound,
                        retained_ranges=[[0,retained]] if retained else [],actual_mode=c['mode'],
                        consumed_original=0,triggered_consumed=0,reads=0,native_host_free=65536-bound,
                        final_queue=bound,final_origin=0,final_admitted=bound,final_state='ISS',
                        pcm_hash='pcm',pulled_hash='pcm',state_hash='state',tx_count=0,retained=retained)
        e=[host(0,0,bound,bound)]
        if c['entry']=='completion':
            e.append(dict(event='retire',stage='RX',barrier=1,at=480,bytes=bound,offset=0))
            r.update(final_queue=0,final_origin=bound,final_state='IDLE',native_host_free=65536)
        elif c['entry'] not in support.ZERO_ENTRIES:
            fresh=0 if retained else 1
            e.append(read(1,480,count=1,fresh=fresh,pattern=c['pattern'],mode=c['mode']))
            e.append(dict(event='TX',stage='RX',barrier=1,at=480,kind='data',mode=c['mode']))
            r.update(consumed_original=fresh,triggered_consumed=fresh,reads=1,tx_count=1)
        e.append(host(1,480,r['final_queue'],bound))
        if current:
            from ardop.m0lte_capacity import declaration
            capacity = declaration()
            r.update(native_capacity=capacity['native_capacity'], bench_capacity=capacity['bench_capacity'],
                     capacity_enforced_by=capacity['enforced_by'])
        r['events']=e;rows.append(r)
    return dict(schema='hfinterop.ardop-round-capture/2',provenance=dict(kit='m0lte'),modes=modes,
                reference_bytes=65535,matrix=matrix,gaps=[],source_audit=support.source_audit(source),
                controls=[dict(mode=m['id'],consumed_original=0) for m in modes if m['kind']=='control']),rows


@pytest.mark.parametrize('current', [False, True])
def test_full_matrix_assessment(source, current):
    header,rows=synthetic(source, current=current)
    before = copy.deepcopy(rows)
    result=assess(header,rows)
    assert result['coverage']==COVERAGE
    assert result['reason_code'] is None and result['maximum_bytes'] == 1
    assert rows == before
    assert len(result['high_reference_self_comparisons'])==20
    header['source_audit']['references'][0]['line']+=1
    assert assess(header,rows)['coverage']=='incomplete'


@pytest.mark.parametrize('change', ['missing-capacity', 'wrong-capacity', 'missing-enforcement',
                                   'wrong-enforcement', 'wrong-native', 'full-capacity', 'free-space'])
def test_full_matrix_rejects_invalid_bench_capacity(source, change):
    header, rows = synthetic(source, current=True)
    r = rows[0]
    if change == 'missing-capacity': r.pop('bench_capacity')
    elif change == 'wrong-capacity': r['bench_capacity'] += 1
    elif change == 'missing-enforcement': r.pop('capacity_enforced_by')
    elif change == 'wrong-enforcement': r['capacity_enforced_by'] = 'unproved guard'
    elif change == 'wrong-native': r['native_capacity'] = 65536
    elif change == 'full-capacity': r['queue_bound'] = r['bench_capacity']
    elif change == 'free-space': r['events'][0]['native_free'] += 1
    with pytest.raises(ValueError, match='capacity/reference|free space'):
        assess(header, rows)


@pytest.mark.parametrize('change',['state','queue','read','admission'])
def test_completion_rejects_invalid_final(source,change):
    _,rows=synthetic(source);r=next(r for r in rows if r['case']['entry']=='completion')
    if change=='state':r['final_state']='ISS'
    if change=='queue':r['events'][-1]['queue']=1
    if change=='read':r['events'].insert(1,read(1,480,count=1,fresh=0))
    if change=='admission':r['events'][-1]['added']=1
    with pytest.raises(ValueError):interval(r)


def test_neutrality_and_perturbation(source):
    _,rows=synthetic(source);r=next(r for r in rows if r['reads'])
    baseline={k:r[k] for k in FINGERPRINT}
    perturbed=copy.deepcopy(r)
    for e in perturbed['events']:
        e['at']=e['at']//480*476
    assert validate_runs(r['case'],[r,baseline,perturbed])==r
    baseline['state_hash']='changed'
    with pytest.raises(ValueError,match='observation changed'):validate_runs(r['case'],[r,baseline,perturbed])


def test_audit_refuses_before_build(source,tmp_path,monkeypatch):
    import ardop.round_demand as demand
    (source/support.ENGINE).write_text('changed')
    monkeypatch.setattr('sweep_backends.resolve',lambda *args:dict(status='ready',source_receipt=dict(source_copy=str(source))))
    monkeypatch.setattr(demand,'build_probe',lambda *args:pytest.fail('build before audit'))
    result=demand.probe('m0lte',500,tmp_path/'probe')
    assert result['coverage']=='incomplete' and 'audit' in result['error']
    assert json.loads((tmp_path/'probe/first.jsonl').read_text())['source_audit']['complete'] is False


def test_probe_assesses_declared_capacity_and_retains_replay(source, tmp_path, monkeypatch):
    import ardop.round_demand as demand
    from ardop.m0lte_capacity import declaration
    _, rows = synthetic(source, current=True)
    monkeypatch.setattr('sweep_backends.resolve', lambda *args: dict(
        status='ready', source_receipt=dict(source_copy=str(source))))
    monkeypatch.setattr(demand, 'build_probe', lambda *args: (['fixture'], {}))
    monkeypatch.setattr(demand, 'identity', lambda *args: dict(kit='m0lte'))
    def capture(argv, header, path):
        assert header['capacity'] == declaration()
        path.write_text('\n'.join(json.dumps(r, sort_keys=True) for r in [header, *rows])+'\n')
        return rows
    monkeypatch.setattr(demand, 'capture', capture)
    result = demand.probe('m0lte', 200, tmp_path/'probe')
    assert result['coverage'] == COVERAGE and result['reason_code'] is None
    assert result['maximum_bytes'] == 1
    assert result['native_capacity'] == 'unbounded' and result['bench_capacity'] == 65536
    assert result['capture']['sha256'] == result['replay']['sha256']
    assert json.loads((tmp_path/'probe/round-demand.json').read_text()) == result


def test_csharp_uses_combined_tnc_barrier_and_native_payload_seam():
    s=(Path(__file__).parents[1]/'ardop/m0lte/Demand.cs').read_text()
    step=s.split('void Step(',1)[1].split('void Silence(',1)[0]
    positions=[step.index(token) for token in ('completion?.SetResult()', 'station.ProcessReceive(samples)',
                                              'Host(commands??[])', 'foreach(var timer', 'station.Poll()')]
    assert positions==sorted(positions) and step.count('pump.Drain()')==4
    assert 'ArdopHostTnc' in s and 'FrameTransmitted+=' in s and 'Engine.TransmitRequested+=ObserveRequest' in s
    assert 'frame.Data.SequenceEqual(Outbound.Take(length))' in s
    assert 'frame.Data.SequenceEqual(Payload(origin,length,pattern))' in s
    assert 'Set(Engine,"_state"' not in s and 'Set(Engine,"_sessionId"' not in s
    assert 'Invoke(engine' not in s and '.FrameReceived(' not in s
    assert '(480,true),(480,false),(476,true)' in s


def test_batch_capture_launches_once_and_replays_identically(source,tmp_path,monkeypatch):
    from types import SimpleNamespace
    from ardop.m0lte_demand_capture import capture
    header,rows=synthetic(source)
    row=next(r for r in rows if r['reads'])
    header['matrix']['cases']=[row['case']]
    calls=[]
    def run(argv,stdout,stderr,cwd,timeout):
        manifest=json.loads(Path(argv[-1]).read_text())
        assert manifest==dict(setting_hz=200,cases=[row['case']])
        calls.append(argv)
        stdout.write(json.dumps([row,{k:row[k] for k in FINGERPRINT},row])+'\n')
        return SimpleNamespace(returncode=0,args=argv)
    header['setting_hz']=200
    monkeypatch.setattr('ardop.m0lte_demand_capture.subprocess.run',run)
    for name in ('first','second'):
        assert capture(['dotnet-fixture'],header,tmp_path/(name+'.jsonl'))==[row]
    assert len(calls)==2
    assert (tmp_path/'first.jsonl').read_bytes()==(tmp_path/'second.jsonl').read_bytes()


def test_control_intersection_requires_real_emitters(source):
    assert len(support.controls(source))==85
    p=source/support.ENGINE
    p.write_text(p.read_text().replace('ArdopFrameCodec.EncodePingAck();',''))
    with pytest.raises(ValueError,match='producer inventory differ'):support.controls(source)


def test_duplicate_or_odd_ladder_refused(source,monkeypatch):
    monkeypatch.setattr(support,'audit_complete',lambda audit:True)
    p=source/support.LADDER
    p.write_text(p.read_text().replace('0x42','0x48'))
    with pytest.raises(ValueError,match='native ladder'):support.inventory(source,200)


def test_declared_bench_capacity_preserves_historical_ledger():
    from ardop.m0lte_capacity import declaration
    old = row()
    current = row()
    cap = declaration()
    current.update(native_capacity='unbounded', bench_capacity=cap['bench_capacity'],
                   capacity_enforced_by=cap['enforced_by'])
    assert trace_intervals(old) == trace_intervals(current)
    for key in ('bench_capacity', 'capacity_enforced_by'):
        broken = dict(current)
        broken.pop(key)
        with pytest.raises(ValueError, match='capacity/reference'):
            trace_intervals(broken)
