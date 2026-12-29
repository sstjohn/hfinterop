# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit source-bound native fidelity, flow, level and spectrum admission."""
import json
from pathlib import Path
from interop_kit import rig,sha256,verify_evidence,write_receipt
from single_impl.sources import cache,digest
from data2g.build import validate as validate_base
from data2g.tx import CALIBRATION,SETTINGS,inspect,parse_manifest
from throughput_admission import binding,qualified,validate_admission
from throughput_demand import read_capture
from tx_evidence import admission
import xml.etree.ElementTree as ET

MEMORY_BOUND=2*1024**3


def passed(path,names):
    cases=ET.parse(path).getroot().findall('.//testcase')
    for name in names:
        found=[c for c in cases if c.get('name')==name]
        if len(found)!=1 or any(found[0].find(k) is not None for k in ('failure','error','skipped')):
            raise ValueError('missing executed passing Data2G test: '+name)


def descriptor(base):
    return dict(rig=rig('data2g'),status='ready',reason=None,reason_code=None,surface='native-core-host-ipc',
        bandwidths_hz=list(SETTINGS),source_receipt=base,source_receipt_unavailable_reason=None,
        calibration=CALIBRATION,calibration_unavailable_reason=None,python=base['python'],
        worker=dict(kind='data2g-sample-ipc',clock_contract='staged-sample/1',host_stage=True,
            sample_quantum=1,native_heap_bound=MEMORY_BOUND,artifact=base['artifact'],calibrated=True))


def endpoint():
    """The staged endpoint from the validated build alone; contact cells need no throughput qualification."""
    return descriptor(validate_base())


def verify_replay(out,base):
    rows=json.loads((out/'replay-twice.json').read_text())
    if [(r['bandwidth'],r['calibrated'],r['bytes']) for r in rows]!=[
        (bw,c,n) for bw in SETTINGS for c in (False,True) for n in (519,16391)]:raise ValueError('incomplete Data2G replay inventory')
    for row in rows:
        if (row['candidate_binding']!=base['binding'] or row['tail_end_sample']!=max(row['disconnected_samples'].values())+240000
            or any(r['host_pending'] or r['native_arq'] for r in row['final_flow'].values())):
            raise ValueError('Data2G replay retirement/tail differs')
        prefix=f"{row['bandwidth']}-{row['calibrated']}-{row['bytes']}"
        for rep in ('first','second'):
            path=out/(prefix+'-'+rep)
            if json.loads((path/'result.json').read_text())!=row:raise ValueError('Data2G replay result differs')
            for name,h in row['artifacts'].items():
                if sha256(path/name)!=h:raise ValueError('Data2G replay capture differs')
            for side in ('A','B'):
                root=path/side
                if sha256(root/'native.f64le')!=sha256(root/'ordinary.f64le'):raise ValueError('Data2G reference PCM differs')
                def events(p):return [json.loads(line) for line in p.read_text().splitlines()]
                if events(root/'native.jsonl')!=events(root/'ordinary.jsonl'):raise ValueError('Data2G reference events differ')
                cleanup=json.loads((root/'cleanup.json').read_text())
                if cleanup.get('error') or cleanup.get('live_processes') or cleanup.get('returncode')!=0:
                    raise ValueError('Data2G cleanup failed')
    return rows


def admit(directory):
    out=Path(directory).resolve()
    with admission(out,'Data2G'):return admitted(out)


def admitted(out):
    base=validate_base();d=descriptor(base)
    if (out/'throughput-qualified.json').exists():raise ValueError('fresh Data2G qualification output required')
    passed(out/'installed-green.xml',[
        'test_data2g_pinned_native_contract','test_data2g_native_ownership','test_data2g_owner_partition_invariance',
        'test_data2g_owner_backpressure_and_inline_admission','test_data2g_reframing_keeps_native_ownership_and_host_refill_credit','test_data2g_owner_rejects_stale_and_reordered_work','test_data2g_flow_and_playback_never_dispatch_native_work',
        'test_data2g_common_endpoint_refuses_overcredit','test_data2g_demand_rejects_duplicates_and_short_rounds',
        'test_data2g_replay_rejects_missing_inventory','test_data2g_admission_renders_and_measures_every_fixture_again','test_shared_finish_drains_both_synchronous_engines_before_protocol_end',
        'test_shared_feeder_tops_up_after_inline_framing'])
    demand=json.loads((out/'native-demand/round-demand.json').read_text())
    flow=json.loads((out/'native-flow/flow.json').read_text())
    if (flow['candidate_binding']!=base['binding'] or flow['host_pending']!=16384 or
        not 0<flow['native_arq']<=16384 or flow['short_offer_bytes']!=7 or len(flow['captures'])!=2):
        raise ValueError('Data2G native queue witness failed')
    for capture in flow['captures']:
        if sha256(capture['path'])!=capture['sha256']:raise ValueError('Data2G queue capture differs')
    tag,host,arq,short=Path(flow['captures'][0]['path']).read_text().split()
    if (tag,host,arq,short)!=('FLOW',str(flow['host_pending']),str(flow['native_arq']),'7'):
        raise ValueError('Data2G queue summary differs')
    if flow['captures'][0]['sha256']!=flow['captures'][1]['sha256']:raise ValueError('Data2G flow repeat differs')
    verify_replay(out/'replay',base)
    fixtures=parse_manifest(out/'tx-fixtures')
    # The TX fixtures must cover every round the native demand probe enumerated.
    if sha256(demand['capture']['path'])!=demand['capture']['sha256']:raise ValueError('Data2G demand capture differs')
    rounds=read_capture(demand['capture']['path'])[1]
    keys={(r['cap'],r['mode'],r['hint'],bool(r['dup'])) for r in fixtures if r['hint']>=0}
    if keys!={(r['cap'],r['mode'],r['hint'],r['duplicate']) for r in rounds}:raise ValueError('incomplete Data2G adaptive TX inventory')
    for r in rounds:
        wanted={(control,seed,rv,prefix) for prefix in (False,True) for control in (False,True) for seed in (range(1) if control else range(4)) for rv in range(r['rv_cycle'])}
        actual=[f for f in fixtures if (f['cap'],f['mode'],f['hint'],bool(f['dup']))==(r['cap'],r['mode'],r['hint'],r['duplicate'])]
        if len(actual)!=len(wanted) or {(f['control'],f['seed'],f['rv'],f['prefix_id']) for f in actual}!=wanted:
            raise ValueError('incomplete Data2G RV/seed inventory')
    for cap in range(3):
        controls=[f for f in fixtures if f['cap']==cap and f['hint']<0]
        if len([f for f in controls if f['hint']==-1])!=2 or len([f for f in controls if f['hint']==-2])!=20*2*8*8:
            raise ValueError('incomplete Data2G ID/nod inventory')
    tx=inspect(out/'tx-fixtures',base)
    if json.loads(json.dumps(tx))!=json.loads((out/'tx-fixtures/tx.json').read_text()):raise ValueError('Data2G TX summary differs')
    admissions={}
    for bw in SETTINGS:
        modes=tx['modes'][str(bw)]
        receipt=dict(schema='hfinterop.tx-admission/1',rig=d['rig'],binding=binding(d,bw,modes),modes=modes,
            bursts=tx['bursts'][str(bw)],feeder=dict(policy='saturation-feeder/2',
                semantics='aggregate-host-pending-excludes-arq/1',host_capacity=16384,native_storage_bound=65536,
                encoded_storage_bound=MEMORY_BOUND,fixed_copy_bound=MEMORY_BOUND,largest_burst_bytes=max(b['payload_bytes'] for b in tx['bursts'][str(bw)]),
                native_round_demand=demand,rate_ceiling_bps=max(m['rate_ceiling_bps'] for m in modes),
                tests=dict(fastest_no_idle=True,partial_io=True,delayed_admission=True,stopped_retirement=True),
                evidence=dict(fastest_no_idle='native whole rounds identical at HIGH and 65536 for all allowed modes, size hints and duplication choices',
                    partial_io='519 and 16391 byte common stream replays; 256 byte host offers and short suffix',
                    delayed_admission='synchronous Host.data_in admission at HOST; no queued transport acknowledgement',
                    stopped_retirement='held native pending queue, framed unacknowledged bytes, refill and 7 byte suffix',
                    storage='64 KiB native application ownership; isolated RLIMIT_AS 2 GiB')),
            controls_mapping=dict(compression='OFF via DATA2G_COMPRESS=0',mode_policy='native adaptive GearPolicy',
                busy_policy='native receiver and carrier hold',host_chunk_bytes=256,poll_samples=480,
                conversion='single_impl.audio.Convert',native_clock='Engine.n / 8000',
                scheduling='synchronous combined step at TIMERS after HOST; fixed 80 sample native blocks'),
            evidence=dict(candidate_binding=base['binding'],tx_shapes=tx['shapes'][str(bw)]))
        # Each throughput cell checks native round demand itself.
        errors=validate_admission(receipt,d,bw,demand=False)
        if errors:raise ValueError('; '.join(errors))
        admissions[str(bw)]=receipt
    evidence=[dict(path=str(p),sha256=sha256(p)) for p in sorted(out.rglob('*')) if p.is_file() and p!=out/'.run.lock']
    r=dict(schema='hfinterop.data2g-throughput-qualified/1',rig=d['rig'],candidate_binding=base['binding'],
        descriptor_sha256=digest(d),admissions=admissions,evidence=evidence)
    r['sha256']=digest(r);write_receipt(cache()/'data2g/throughput-qualified.json',r)
    write_receipt(out/'throughput-qualified.json',r);return r


def validate():
    base=validate_base();d=descriptor(base);r=json.loads((cache()/'data2g/throughput-qualified.json').read_text())
    if (r['schema']!='hfinterop.data2g-throughput-qualified/1' or r['candidate_binding']!=base['binding'] or
        r['descriptor_sha256']!=digest(d) or r['sha256']!=digest({k:v for k,v in r.items() if k!='sha256'}) or
        set(r['admissions'])!={str(bw) for bw in SETTINGS} or not r['evidence']):raise ValueError('stale Data2G qualification')
    verify_evidence(r,cache()/'data2g/evidence-identity.json')
    qualified(r['admissions'],d,SETTINGS)
    return d,r
