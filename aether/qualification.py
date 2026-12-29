# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit Aether evidence gate; a candidate never implies admission."""
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET
from aether.build import validate as validate_base
from aether.tx import CALIBRATION,SETTINGS,inspect
from interop_kit import rig,sha256,verify_evidence,write_receipt
from single_impl.sources import cache,digest
from throughput_admission import binding,qualified,validate_admission
from tx_evidence import admission

MEMORY_BOUND=2*1024**3
DEFERRED_SURFACES={'tcp-host':'surface-deferred','kiss':'datagram-surface-deferred'}
REQUIRED_TESTS=('test_aether_peer_free_overcredit','test_aether_peer_free_pin_is_fail_closed',
    'test_aether_peer_free_shape_guard','test_aether_peer_free_demand_inventory',
    'test_aether_peer_free_executed_tests','test_aether_peer_free_sample_owner',
    'test_aether_peer_free_shared_runner','test_aether_peer_free_native_flow_storage',
    'test_shared_feeder_tops_up_after_inline_framing',
    'test_shared_host_rounds_at_same_sample_refill_before_each_round')


def descriptor(base):
    return dict(rig=rig('aether'),status='ready',reason=None,reason_code=None,surface='native-granted-ipc',
        bandwidths_hz=list(SETTINGS),source_receipt=base,source_receipt_unavailable_reason=None,
        calibration=CALIBRATION,calibration_unavailable_reason=None,python=base['python'],
        worker=dict(kind='aether-sample-ipc',clock_contract='staged-sample/1',host_stage=True,
            sample_quantum=1,native_heap_bound=MEMORY_BOUND,artifact=base['artifact'],calibrated=True))


def endpoint():
    """The staged endpoint from the validated build alone; contact cells need no throughput qualification."""
    return descriptor(validate_base())


def passed(path,names):
    cases=ET.parse(path).getroot().findall('.//testcase')
    for name in names:
        found=[c for c in cases if c.get('name')==name]
        if len(found)!=1 or any(found[0].find(k) is not None for k in ('failure','error','skipped')):
            raise ValueError('missing executed passing Aether test: '+name)


def native(out):
    from aether.endpoint import Endpoint
    from throughput_workload import Payload
    base=validate_base();out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False);rows=[]
    driver=Path(__file__).parents[1]/'single_impl/reference_driver.py'
    for bw in SETTINGS:
        for size in (519,16391):
            path=out/f'{bw}-{size}.json'
            payload_path=out/f'{bw}-{size}.payload'
            payload_path.write_bytes(Payload('A',size).read(0,size))
            with path.open('xb') as log:
                subprocess.run([base['python'],'-I','-B',str(driver),base['native_session'],str(bw),str(size),str(payload_path)],
                    stdout=log,stderr=subprocess.PIPE,cwd=out,check=True,timeout=3600)
            value=json.loads(path.read_text())
            payload=list(Payload('A',size).read(0,size))
            if (value['bytes']!=size or value['payload']!=payload or not value['connected'] or not value['closed'] or
                value['tail_samples']!=240000):raise ValueError('Aether native Station reference failed')
            rows.append(dict(path=str(path),sha256=sha256(path),bw=bw,bytes=size))
    cell=dict(bandwidth_hz=500);d=dict(python=base['python'],worker=dict(artifact=base['artifact']))
    ep=Endpoint(d,cell,'A',out,lambda e:None)
    try:
        isolation=ep.pipe.request(dict(op='isolation'))[0]
        if (not all(r['denied'] for r in isolation['sockets']) or not isolation['device']['denied'] or
            any(r['target'].startswith('socket:') for r in isolation['descriptors'])):
            raise ValueError('Aether isolation failed')
    finally:cleanup=ep.close()
    if ep.cleanup_status!='ok':raise ValueError('Aether isolation worker cleanup failed')
    result=dict(candidate_binding=base['binding'],sessions=rows,isolation=isolation,cleanup=cleanup,
        reference='native Station audio-clock harness, following core/aetherd/src/station.rs and tests/two_daemons.rs',
        differences=['Native Station retains PTT Instant measurements and station policies; only exact payload and orderly close are compared.',
            'Staged endpoint drives GrantedEngine and HfAir directly; native-reference PCM/RX fidelity is checked separately.',
            'Network host parser and KISS datagrams are outside this native connected-byte-stream surface.'])
    write_receipt(out/'native.json',result);return result


def verify_replay(out,base):
    rows=json.loads((out/'replay-twice.json').read_text())
    expected=[(bw,c,n) for bw in SETTINGS for c in (False,True) for n in (519,16391)]
    if [(r['bandwidth_hz'],r['calibrated'],r['bytes']) for r in rows]!=expected:raise ValueError('incomplete Aether replay inventory')
    for row in rows:
        if row['candidate_binding']!=base['binding']:raise ValueError('stale Aether replay')
        if (row['tail_end_sample']!=max(row['disconnected_samples'].values())+240000 or
            any(r['host_pending'] or r['native_arq'] for r in row['final_flow'].values())):
            raise ValueError('Aether native retirement or full tail missing')
        for rep in ('first','second'):
            path=out/f"{row['bandwidth_hz']}-{row['calibrated']}-{row['bytes']}-{rep}"
            if json.loads((path/'result.json').read_text())!= {k:v for k,v in row.items() if k!='bandwidth_hz'}:
                raise ValueError('Aether replay result differs')
            for name,h in row['artifacts'].items():
                if sha256(path/name)!=h:raise ValueError('Aether replay artifact differs')
    cleanups=list(out.rglob('cleanup.json'))
    if len(cleanups)!=32:raise ValueError('missing Aether cleanup inventory')
    for path in cleanups:
        r=json.loads(path.read_text())
        if r.get('error') or r.get('live_processes') or r.get('returncode')!=0:raise ValueError('Aether cleanup failed')
    return rows


def admit(directory):
    out=Path(directory).resolve()
    with admission(out,'Aether'):return admitted(out)


def admitted(out):
    from throughput_workload import Payload
    base=validate_base();d=descriptor(base)
    if (out/'throughput-qualified.json').exists():raise ValueError('fresh Aether qualification output required')
    passed(out/'installed-green.xml',REQUIRED_TESTS)
    demand=json.loads((out/'native-demand/round-demand.json').read_text())
    flow=json.loads((out/'native-flow/flow.json').read_text())
    if (flow['candidate_binding']!=base['binding'] or flow['host_pending']!=16384 or
        not 0<flow['native_arq']<=16384 or flow['short_offer_bytes']!=7 or len(flow['captures'])!=2):
        raise ValueError('Aether stopped retirement evidence missing')
    for capture in flow['captures']:
        if sha256(capture['path'])!=capture['sha256']:raise ValueError('Aether flow capture differs')
        raw=json.loads(Path(capture['path']).read_text())
        if raw!={k:flow[k] for k in ('host_pending','native_arq','short_offer_bytes')}:raise ValueError('Aether flow summary differs')
    verify_replay(out/'replay',base)
    ref=json.loads((out/'native-reference/native.json').read_text())
    if (ref['candidate_binding']!=base['binding'] or
        [(r['bw'],r['bytes']) for r in ref['sessions']]!=[(b,n) for b in SETTINGS for n in (519,16391)]):
        raise ValueError('Aether native reference inventory differs')
    if (not all(r['denied'] for r in ref['isolation']['sockets']) or not ref['isolation']['device']['denied'] or
        ref['cleanup'].get('returncode')!=0 or ref['cleanup'].get('error') or ref['cleanup'].get('live_processes')):
        raise ValueError('Aether native isolation or cleanup evidence failed')
    for session in ref['sessions']:
        if sha256(session['path'])!=session['sha256']:raise ValueError('Aether native session capture differs')
        value=json.loads(Path(session['path']).read_text());n=session['bytes']
        if (value['bytes']!=n or value['payload']!=list(Payload('A',n).read(0,n)) or
            not value['connected'] or not value['closed'] or value['tail_samples']!=240000):
            raise ValueError('Aether native session outcome differs')
    tx=inspect(out/'tx-fixtures',base)
    if json.loads(json.dumps(tx))!=json.loads((out/'tx-fixtures/tx.json').read_text()):raise ValueError('Aether TX evidence differs')
    admissions={}
    for bw in SETTINGS:
        current=tx['settings'][bw];modes=current['modes']
        r=dict(schema='hfinterop.tx-admission/1',rig=d['rig'],binding=binding(d,bw,modes),modes=modes,bursts=current['bursts'],
            feeder=dict(policy='saturation-feeder/2',semantics='aggregate-host-pending-excludes-arq/1',host_capacity=16384,
                native_storage_bound=65536,encoded_storage_bound=MEMORY_BOUND,fixed_copy_bound=16*1024**2,
                largest_burst_bytes=max(b['payload_bytes'] for b in current['bursts']),native_round_demand=demand,rate_ceiling_bps=max(m['rate_ceiling_bps'] for m in modes),
                tests=dict(fastest_no_idle=True,partial_io=True,delayed_admission=True,stopped_retirement=True)),
            controls_mapping=dict(compression='OFF',busy_policy='native HfAir carrier sense on new exchanges',
                mode_policy='native adaptive engine',host_chunk_bytes=256,channel_partition_samples=480,timers='exact native deadlines, ceiling to samples',tx_completion='exact final playback sample',
                host='direct native connected stream; VARA-compatible network and KISS frontends deferred'),
            evidence=dict(candidate_binding=base['binding'],tx_shapes=current['shapes']))
        # Each throughput cell checks native round demand itself.
        errors=validate_admission(r,d,bw,demand=False)
        if errors:raise ValueError('; '.join(errors))
        admissions[str(bw)]=r
    evidence=[dict(path=str(p),sha256=sha256(p)) for p in sorted(out.rglob('*')) if p.is_file() and p!=out/'.run.lock']
    r=dict(schema='hfinterop.aether-throughput-qualified/1',candidate_binding=base['binding'],rig=d['rig'],
        descriptor_sha256=digest(d),admissions=admissions,composition=tx['composition'],evidence=evidence)
    r['sha256']=digest(r);write_receipt(cache()/'aether/throughput-qualified.json',r)
    write_receipt(out/'throughput-qualified.json',r);return r


def validate():
    base=validate_base();d=descriptor(base);r=json.loads((cache()/'aether/throughput-qualified.json').read_text())
    if (r['schema']!='hfinterop.aether-throughput-qualified/1' or r['candidate_binding']!=base['binding'] or
        r['rig']!=d['rig'] or r['descriptor_sha256']!=digest(d) or not r['evidence'] or
        r['sha256']!=digest({k:v for k,v in r.items() if k!='sha256'}) or set(r['admissions'])!={'500','2300'}):
        raise ValueError('stale Aether qualification')
    verify_evidence(r,cache()/'aether/evidence-identity.json')
    qualified(r['admissions'],d,SETTINGS)
    return d,r
