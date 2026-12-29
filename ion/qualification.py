# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit Ion fidelity/flow/TX gate; resolution never creates evidence."""
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from interop_kit import rig,sha256,write_receipt
from single_impl.sources import cache,digest
from ion.build import validate as validate_base
from ion.tx import CALIBRATION,inspect,manifest,selection
from throughput_admission import binding,qualified,validate_admission
from tx_evidence import admission

SETTINGS=(2450,)
MEMORY_BOUND=2*1024**3


def descriptor(base):
    return dict(rig=rig('ion'),status='ready',reason=None,reason_code=None,surface='native-node-ipc',
        bandwidths_hz=list(SETTINGS),source_receipt=base,source_receipt_unavailable_reason=None,
        calibration=CALIBRATION,calibration_unavailable_reason=None,python=base['python'],
        worker=dict(kind='ion-sample-ipc',clock_contract='staged-sample/1',host_stage=True,
            sample_quantum=1,native_heap_bound=MEMORY_BOUND,artifact=base['artifact'],calibrated=True))


def endpoint():
    """The staged endpoint from the validated build alone; contact cells need no throughput qualification."""
    return descriptor(validate_base())


def passed(path,names):
    cases=ET.parse(path).getroot().findall('.//testcase')
    for name in names:
        found=[c for c in cases if c.get('name')==name]
        if len(found)!=1 or any(found[0].find(k) is not None for k in ('failure','error','skipped')):
            raise ValueError('missing executed passing Ion test: '+name)


def verify_replay(out,base):
    rows=json.loads((out/'replay-twice.json').read_text())
    if [(r['calibrated'],r['bytes']) for r in rows]!=[(c,n) for c in (False,True) for n in (519,16391)]:
        raise ValueError('incomplete Ion replay inventory')
    for row in rows:
        if row['candidate_binding']!=base['binding']:raise ValueError('stale Ion replay')
        if (row['tail_end_sample']!=max(row['disconnected_samples'].values())+240000 or
            any(r['host_pending'] or r['native_arq'] for r in row['final_flow'].values())):
            raise ValueError('Ion retirement or full tail missing')
        prefix=f"{row['calibrated']}-{row['bytes']}"
        for rep in ('first','second'):
            path=out/(prefix+'-'+rep)
            if json.loads((path/'result.json').read_text())!=row:raise ValueError('Ion replay result differs')
            for name,h in row['artifacts'].items():
                if sha256(path/name)!=h:raise ValueError('Ion replay artifact differs')
        if row['bytes']==519:
            path=out/(prefix+'-ordinary');ordinary=json.loads((path/'result.json').read_text())
            if ordinary['candidate_binding']!=base['binding']:raise ValueError('stale ordinary core fidelity')
            for name,h in ordinary['artifacts'].items():
                if sha256(path/name)!=h:raise ValueError('ordinary fidelity artifact differs')
                if name.endswith('.f64le') and h!=row['artifacts'][name]:raise ValueError('ordinary/staged PCM differs')
            for key in ('calibrated','bytes','connected_samples','retired_sample','disconnected_samples','tail_end_sample'):
                if ordinary[key]!=row[key]:raise ValueError('ordinary/staged lifecycle differs')
            def journal(p):
                return [r for line in (p/'events.jsonl').read_text().splitlines()
                    if (r:=json.loads(line)).get('event')=='NATIVE-JOURNAL' or 'state' in r or 'data_hex' in r]
            if journal(path)!=journal(out/(prefix+'-first')):raise ValueError('ordinary/staged RX/journal differs')
    return rows


def rx_coverage(fixtures):
    """The RX vectors the plan selects, never rx.json's recorded count."""
    if len(selection(fixtures,manifest(fixtures)))<34:raise ValueError('missing native RX vector coverage')


def admit(directory):
    out=Path(directory).resolve()
    with admission(out,'Ion'):return admitted(out)


def admitted(out):
    if (out/'throughput-qualified.json').exists():raise ValueError('fresh Ion qualification output required')
    base=validate_base();d=descriptor(base)
    passed(out/'installed-green.xml',[
        'test_ion_native_inventory_and_default_policy','test_ion_native_node_and_timing_seams',
        'test_ion_common_endpoint_refuses_overcredit','test_ion_shape_guard_rejects_unknown_geometry',
        'test_ion_receipt_requires_executed_tests','test_ion_replay_rejects_missing_inventory',
        'test_f1_ion_playback_clock_before_callback','test_f1_pinned_native_go_end_anchor',
        'test_f4_qualified_ordinary_dispatch_is_explicitly_excluded',
        'test_shared_feeder_tops_up_after_inline_framing',
        'test_shared_host_rounds_at_same_sample_refill_before_each_round'])
    demand=json.loads((out/'native-demand/round-demand.json').read_text())
    flow=json.loads((out/'native-flow/flow.json').read_text())
    if (flow['candidate_binding']!=base['binding'] or not flow['repeated_identically'] or
        flow['host_pending']!=16384 or not 0<flow['native_arq']<=16384 or flow['short_offer_bytes']!=7):
        raise ValueError('Ion stopped-retirement fixture failed')
    for capture in flow['captures']:
        if sha256(capture['path'])!=capture['sha256']:raise ValueError('Ion flow capture differs')
    if len(flow['captures'])!=2 or flow['captures'][0]['sha256']!=flow['captures'][1]['sha256']:
        raise ValueError('Ion native flow replay differs')
    verify_replay(out/'replay',base)
    cleanups=list((out/'replay').rglob('cleanup.json'))
    if len(cleanups)!=20:raise ValueError('missing Ion endpoint cleanup evidence')
    for path in cleanups:
        r=json.loads(path.read_text())
        if r.get('error') or r.get('live_processes') or r.get('returncode')!=0:raise ValueError('Ion cleanup failed')
    # Plan, render, measure and decode every fixture again; never trust a recorded measurement or RX receipt.
    tx=inspect(out/'tx-fixtures',base)
    rx_coverage(out/'tx-fixtures')
    if json.loads(json.dumps(tx))!=json.loads((out/'tx-fixtures/tx.json').read_text()):raise ValueError('Ion TX evidence changed')
    admission=dict(schema='hfinterop.tx-admission/1',rig=d['rig'],binding=binding(d,2450,tx['modes']),
        modes=tx['modes'],bursts=tx['bursts'],feeder=dict(policy='saturation-feeder/2',
            semantics='aggregate-host-pending-excludes-arq/1',host_capacity=16384,
            native_storage_bound=65536,encoded_storage_bound=MEMORY_BOUND,fixed_copy_bound=8*1024**2,
            largest_burst_bytes=max(b['payload_bytes'] for b in tx['bursts']),native_round_demand=demand,
            rate_ceiling_bps=max(m['rate_ceiling_bps'] for m in tx['modes']),
            tests=dict(fastest_no_idle=True,partial_io=True,delayed_admission=True,stopped_retirement=True),
            evidence=dict(fastest_no_idle='native complete rounds identical at HIGH and 65536 across every rung and stream option',
                partial_io='native 256-byte offers and 7-byte suffix; 519 and 16391 byte replay vectors',
                delayed_admission='synchronous Station.send at HOST only; full/stale requests rejected, no transport credit',
                stopped_retirement='full unconnected native queue held; native framed storage retained while HOST refills',
                storage='64 KiB aggregate native input; isolated process RLIMIT_AS 2 GiB; file limit 256 MiB')),
        controls_mapping=dict(compression='OFF',busy_policy='native Node carrier sense',mode_policy='native adaptive default',
            host_chunk_bytes=256,poll_samples=480,tx_completion='exact final playback sample'),
        evidence=dict(candidate_binding=base['binding'],tx_shapes=tx['shapes']))
    # Each throughput cell checks native round demand itself.
    errors=validate_admission(admission,d,2450,demand=False)
    if errors:raise ValueError('; '.join(errors))
    evidence=[dict(path=str(p),sha256=sha256(p)) for p in sorted(out.rglob('*'))
              if p.is_file() and p.suffix in ('.json','.jsonl','.xml','.f64le','.f32le','.tsv','.txt','.wire')]
    r=dict(schema='hfinterop.ion-throughput-qualified/1',rig=d['rig'],candidate_binding=base['binding'],
        descriptor_sha256=digest(d),admissions={'2450':admission},evidence=evidence)
    r['sha256']=digest(r)
    write_receipt(cache()/'ion/throughput-qualified.json',r)
    write_receipt(out/'throughput-qualified.json',r)
    return r


def validate():
    base=validate_base();d=descriptor(base)
    r=json.loads((cache()/'ion/throughput-qualified.json').read_text())
    if (r['schema']!='hfinterop.ion-throughput-qualified/1' or r['candidate_binding']!=base['binding'] or
        r['descriptor_sha256']!=digest(d) or r['sha256']!=digest({k:v for k,v in r.items() if k!='sha256'}) or
        set(r['admissions'])!={'2450'}):raise ValueError('stale Ion qualification')
    if not r['evidence']:raise ValueError('missing Ion evidence')
    for artifact in r['evidence']:
        if sha256(artifact['path'])!=artifact['sha256']:raise ValueError('Ion qualification evidence differs')
    qualified(r['admissions'],d,(2450,))
    return d,r


if __name__=='__main__':admit(sys.argv[1])
