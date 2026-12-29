# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit FreeDATA native timing, flow and complete-keydown admission gate."""
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
from interop_kit import rig,sha256,write_receipt
from single_impl.sources import cache,digest,validate as validate_base
from freedata.tx import CALIBRATION
from freedata.probes import SETTINGS
from throughput_admission import binding,qualified,validate_admission,burst_measurement

MEMORY_BOUND=2*1024**3


def setting_inventory(tx, bandwidth):
    """Bind the self-pair's enabled data speeds and all native control modes."""
    if bandwidth not in SETTINGS:raise ValueError('unsupported FreeDATA bandwidth')
    modes=[m for m in tx['modes'] if m['kind']=='control' or m['bandwidth_hz']<=bandwidth]
    ids={m['id'] for m in modes}
    return modes,[b for b in tx['bursts'] if b['mode'] in ids]


def descriptor(base):
    return dict(rig=rig('freedata'),status='ready',reason=None,reason_code=None,surface='native-raw-arq-ipc',
        bandwidths_hz=list(SETTINGS),source_receipt=base,source_receipt_unavailable_reason=None,
        calibration=CALIBRATION,calibration_unavailable_reason=None,python=base['python'],
        worker=dict(kind='freedata-sample-ipc',clock_contract='staged-sample/1',host_stage=True,
                    sample_quantum=1,native_heap_bound=MEMORY_BOUND,message_sessions=True))


def endpoint():
    """The staged endpoint from the validated build alone; contact cells need no throughput qualification."""
    return descriptor(validate_base('freedata'))


def passed(path,names):
    cases=ET.parse(path).getroot().findall('.//testcase')
    for name in names:
        found=[c for c in cases if c.get('name')==name]
        if len(found)!=1 or any(found[0].find(k) is not None for k in ('failure','error','skipped')):
            raise ValueError('missing executed passing qualification test: '+name)


def admit(directory):
    import numpy as np
    import math
    out=Path(directory).resolve();base=validate_base('freedata');d=descriptor(base)
    passed(out/'installed-green.xml',[
        'test_wait_backoff_event_timer_and_join_use_samples','test_queue_condition_lock_and_creation_order',
        'test_event_set_clear_latches_existing_waiter_and_seed_repeats','test_worker_exceptions_fail_closed',
        'test_pinned_native_round_inventory','test_pinned_native_admission_retirement_and_backoff',
        'test_common_feeder_keeps_delayed_reservations_until_native_admission',
        'test_common_feeder_rejects_retrospective_asynchronous_admission',
        'test_f2_setting_inventory_and_aggregation','test_f2_pinned_negotiation_inventory',
        'test_f3_idle_gap_does_not_latch_pair_closure',
        'test_f3_runner_drains_reserved_messages_across_close_deadline',
        'test_f4_qualified_ordinary_dispatch_is_explicitly_excluded',
        'test_f5_clock_change_invalidates_existing_receipt',
        'test_shared_feeder_tops_up_after_inline_framing',
        'test_shared_host_rounds_at_same_sample_refill_before_each_round'])
    probe=json.loads((out/'native-probes/probes.json').read_text())
    if probe['base_binding']!=base['binding'] or not probe['repeated_identically']:
        raise ValueError('native probe binding differs')
    for rep in ('first','second'):
        raw=json.loads((out/f'native-probes/{rep}/result.json').read_text())
        if any(raw[k]!=probe[k] for k in raw):raise ValueError('native probe replay differs')
    if probe['retained']['native_arq']!=16384 or probe['retained']['host_reserved']!=16384 or probe['retained']['admitted']!=16384:
        raise ValueError('native stopped-retirement witness failed')
    demand=probe['native_round_demand']
    for subdir,calibrated in (('replay',False),('calibrated-replay',True)):
        rows=json.loads((out/subdir/'replay-twice.json').read_text())
        if [r['bandwidth'] for r in rows]!=list(SETTINGS):raise ValueError('native replay coverage differs')
        for row in rows:
            if row['base_binding']!=base['binding'] or row['calibrated']!=calibrated or row['bytes']!=519 or row['retirements']!=3:
                raise ValueError('native successive session witness failed')
            if row['tail_end_sample']!=row['retired_sample']+5*48000:raise ValueError('native full tail missing')
            for rep in ('first','second'):
                path=out/subdir/f"{row['bandwidth']}-{rep}"
                if json.loads((path/'result.json').read_text())!=row:raise ValueError('native session replay differs')
                if sha256(path/'events.jsonl')!=row['journal_sha256']:raise ValueError('native journal differs')
                for name,h in row['pcm_sha256'].items():
                    if sha256(path/(name+'.f64le'))!=h:raise ValueError('native PCM differs')
    for path in out.rglob('cleanup.json'):
        r=json.loads(path.read_text())
        if r.get('error') or r.get('live_processes') or r.get('returncode')!=0:raise ValueError('native cleanup failed')
    tx=json.loads((out/'tx-fixtures/tx.json').read_text())
    if tx['base_binding']!=base['binding'] or tx['calibration']!=CALIBRATION:
        raise ValueError('native TX binding differs')
    for burst in tx['bursts']:
        if not burst['native_renderer_equal']:raise ValueError('native renderer differs')
        measured=burst_measurement(np.fromfile(burst['capture']['path'],'<f8'))
        if any(not math.isclose(burst[k],v,rel_tol=1e-12,abs_tol=1e-12) if isinstance(v,float) else burst[k]!=v
               for k,v in measured.items()):raise ValueError('TX measurement differs')
    admissions={}
    for bw in SETTINGS:
        # Include every enabled adaptive and control mode. Occupied bandwidth is
        # reported as measured; nominal class fit never excludes this setting.
        modes,bursts=setting_inventory(tx,bw)
        receipt=dict(schema='hfinterop.tx-admission/1',rig=d['rig'],binding=binding(d,bw,modes),
            modes=modes,bursts=bursts,feeder=dict(policy='saturation-feeder/2',
                semantics='aggregate-host-pending-excludes-arq/1',host_capacity=16384,native_storage_bound=65536,
                encoded_storage_bound=MEMORY_BOUND,fixed_copy_bound=8*1024**2,
                largest_burst_bytes=max(b['payload_bytes'] for b in bursts),native_round_demand=demand,
                rate_ceiling_bps=max(m['rate_ceiling_bps'] for m in modes),
                tests=dict(fastest_no_idle=True,partial_io=True,delayed_admission=True,stopped_retirement=True),
                evidence=dict(fastest_no_idle='conservative global all-rung witness: executed native send_data at HIGH and 65536',
                    partial_io='successive native 256/7/256-byte messages',
                    delayed_admission='actual post-backoff native session registration stamps',
                    stopped_retirement='full HIGH reservation held without command; full native session retirement',
                    storage='64 KiB bounded raw storage; 2 GiB process RLIMIT_AS including C, stacks and Python')),
            controls_mapping=dict(compression='raw/OFF',busy_policy='native-default',mode_policy='native adaptive',
                session_semantics='successive native raw messages; no synthetic connect',host_chunk_bytes=256),
            evidence=dict(base_binding=base['binding']))
        # Each throughput cell checks native round demand itself.
        errors=validate_admission(receipt,d,bw,demand=False)
        if errors:raise ValueError('; '.join(errors))
        admissions[str(bw)]=receipt
    artifacts=[dict(path=str(p),sha256=sha256(p)) for p in sorted(out.rglob('*'))
               if p.is_file() and p.suffix in ('.json','.jsonl','.xml','.f64le')]
    record=dict(schema='hfinterop.freedata-throughput-qualified/1',rig=d['rig'],base_binding=base['binding'],
        descriptor_sha256=digest(d),admissions=admissions,evidence=artifacts)
    record['sha256']=digest(record)
    write_receipt(cache()/'freedata/throughput-qualified.json',record)
    write_receipt(out/'throughput-qualified.json',record)
    return record


def validate():
    base=validate_base('freedata');d=descriptor(base)
    r=json.loads((cache()/'freedata/throughput-qualified.json').read_text())
    if (r['schema']!='hfinterop.freedata-throughput-qualified/1' or r['base_binding']!=base['binding'] or
        r['descriptor_sha256']!=digest(d) or r['sha256']!=digest({k:v for k,v in r.items() if k!='sha256'}) or
        set(r['admissions'])!={str(b) for b in SETTINGS}):raise ValueError('stale FreeDATA qualification')
    for artifact in r['evidence']:
        if sha256(artifact['path'])!=artifact['sha256']:raise ValueError('FreeDATA qualification evidence differs')
    qualified(r['admissions'],d,SETTINGS)
    return d,r


if __name__=='__main__':admit(sys.argv[1])
