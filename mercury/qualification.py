# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit admission of a current candidate; reading never creates evidence."""
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

from interop_kit import rig, sha256, write_receipt
from single_impl.sources import cache, digest, verify_tree
from mercury.staged_build import validate_candidate
from mercury.tx import CALIBRATION
from throughput_admission import binding, validate_admission

SETTINGS=(500,2300,2750)
HEAP_BOUND=2*1024**3
COPY_BOUND=8*1024**2


def descriptor(base, candidate):
    return dict(rig=rig('mercury'),status='ready',reason=None,reason_code=None,surface='native-tnc-ipc',
        bandwidths_hz=list(SETTINGS),source_receipt=dict(native=base,staged=candidate),
        source_receipt_unavailable_reason=None,calibration=CALIBRATION,
        calibration_unavailable_reason=None,python=base['python'],
        worker=dict(kind='mercury-sample-ipc',clock_contract='staged-sample/1',
                    host_stage=True,sample_quantum=6,artifact=candidate['artifact'],
                    artifact_sha256=candidate['artifact_sha256'],native_heap_bound=HEAP_BOUND,
                    native_static_bytes=candidate['storage']['static_bytes']))


def retained(path):
    path=Path(path).resolve()
    return dict(path=str(path),sha256=sha256(path))


def check_artifacts(records):
    if not records:raise ValueError('empty qualification evidence')
    for entry in records:
        if sha256(entry['path'])!=entry['sha256']:raise ValueError('qualification artifact hash differs')


def passed_tests(path, required):
    cases=ET.parse(path).getroot().findall('.//testcase')
    for name in required:
        matches=[c for c in cases if c.get('name')==name]
        if len(matches)!=1 or any(matches[0].find(x) is not None for x in ('failure','error','skipped')):
            raise ValueError('missing executed passing qualification test: '+name)


def assess(out, candidate):
    """Validate the actual native witnesses before assigning admission flags."""
    demand=json.loads((out/'mercury-round-demand/round-demand.json').read_text())
    if (demand['status']!='high-limit-covers-native-rounds' or not demand['repeated_identically'] or
        demand['high_watermark_shortened_rounds'] or demand['maximum_synchronous_read_bytes']>16384):
        raise ValueError('native round demand failed')
    from mercury.round_demand import assess as demand_assess
    fresh=demand_assess(demand['rows'])
    if fresh['status']!='high-limit-covers-native-rounds':raise ValueError('native demand rows failed')
    flows=json.loads((out/'native-flow/flow-twice.json').read_text())
    replay=json.loads((out/'calibrated-replay/replay-twice.json').read_text())
    if [r['bandwidth'] for r in flows]!=list(SETTINGS) or [r['bandwidth'] for r in replay]!=list(SETTINGS):
        raise ValueError('native flow/replay setting coverage differs')
    for rows,subdir in ((flows,'native-flow'),(replay,'calibrated-replay')):
        for row in rows:
            if row['candidate_binding']!=candidate['binding']:raise ValueError('native witness binding differs')
            for name in ('first','second'):
                directory=out/subdir/f"{row['bandwidth']}-{name}"
                if json.loads((directory/'result.json').read_text())!=row:raise ValueError('repeated native witness differs')
                cleanup=json.loads((directory/'cleanup.json').read_text())
                if isinstance(cleanup,dict):cleanup=[cleanup]
                if any(c.get('error') or c.get('live_processes') or c.get('returncode')!=0 for c in cleanup):
                    raise ValueError('native witness cleanup failed')
    for row in flows:
        if row['feeder']['offered_bytes']!=16384 or not row['held'] or any(
            r['admitted']!=16384 or r['host_pending']!=16384 or r['native_arq'] or r['retired'] for r in row['held']):
            raise ValueError('native held-queue witness failed')
    for row in replay:
        if (not row['calibrated'] or row['connected']!=[True,True] or any(row['final_keyed']) or
            row['tail_end_sample']!=max(row['disconnected_samples'])+5*48000 or
            not row['delivered_sample']<=row['retired_sample']<row['disconnect_request_sample'] or
            any(f['host_pending'] or f['native_arq'] or f['retired']!=256 for f in row['final_flow'])):
            raise ValueError('calibrated retirement/disconnect/tail witness failed')
    vectors=json.loads((out/'staged-vectors/vectors.json').read_text())
    if vectors['candidate_binding']!=candidate['binding'] or not vectors['artifacts']:
        raise ValueError('native backend vector binding differs')
    passed_tests(out/'installed-green.xml',[
        'test_sample_runtime_deadlines_conditions_and_frozen_observation',
        'test_fix1_event_housekeeping_runs_in_same_sample_timers',
        'test_fix2_tx_delay_and_complete_keyed_window_match_native[0]',
        'test_fix2_tx_delay_and_complete_keyed_window_match_native[10]',
        'test_fix3_owner_parser_can_join_tuning_continuation',
        'test_fix4_joined_slots_reuse_with_stale_handles_and_creation_order',
        'test_fix5_static_and_dynamic_recursive_mutexes'])
    passed_tests(out/'native-lifecycles.xml',['test_sample_worker_tune_start_stop_and_monitor_cycles',
                                           'test_native_partial_offer_and_delayed_admission'])
    return demand


def admit(directory):
    out=Path(directory).resolve();base,candidate=validate_candidate()
    demand=assess(out,candidate);d=descriptor(base,candidate)
    if (demand['source_pin']!=base['sources']['mercury'] or
        demand['fixture_sha256']!=sha256(Path(__file__).with_name('round_demand.c'))):
        raise ValueError('native round demand source/fixture binding differs')
    tx=json.loads((out/'tx-fixtures/tx.json').read_text())
    if (tx['artifact_sha256']!=candidate['artifact_sha256'] or tx['calibration']!=CALIBRATION or
        not tx['bursts'] or not all(b['native_renderer_equal'] for b in tx['bursts'])):
        raise ValueError('native TX receipt binding/renderer comparison differs')
    ref=json.loads((out/'tx-reference/reference.json').read_text())
    if (ref['base_binding']!=base['binding'] or sha256(ref['artifact'])!=tx['reference_sha256'] or
        ref['fixture_sha256']!=sha256(Path(__file__).with_name('tx_level.c'))):
        raise ValueError('native TX reference binding differs')
    verify_tree(ref['source'],ref['source_digest'])
    admissions={}
    for bw in SETTINGS:
        ids={f'shape-{i}' for i in tx['settings'][str(bw)]}
        modes=[m for m in tx['modes'] if m['id'] in ids]
        bursts=[b for b in tx['bursts'] if b['mode'] in ids]
        receipt=dict(schema='hfinterop.tx-admission/1',rig=d['rig'],binding=binding(d,bw,modes),modes=modes,bursts=bursts,
            feeder=dict(policy='saturation-feeder/2',semantics='aggregate-host-pending-excludes-arq/1',
                host_capacity=65536,native_storage_bound=65536,encoded_storage_bound=HEAP_BOUND+candidate['storage']['static_bytes'],
                fixed_copy_bound=COPY_BOUND,largest_burst_bytes=demand['maximum_synchronous_read_bytes'],
                native_round_demand=demand['native_round_demand'],
                rate_ceiling_bps=max(m['rate_ceiling_bps'] for m in modes),
                tests=dict(fastest_no_idle=True,partial_io=True,delayed_admission=True,stopped_retirement=True),
                test_evidence=dict(fastest_no_idle='all enabled native rounds at HIGH equal the 65536-byte reference',
                    partial_io='native 7-byte offer; fragmented IPC replay',
                    delayed_admission='reservation observed before HOST; exact ring admission after HOST',
                    stopped_retirement='native held ring and full-tail native ARQ retirement'),
                storage=dict(native_static=candidate['storage'],native_heap='link-wrapped allocation and alignment functions; direct mmap forbidden; hard 2 GiB bound including continuation stacks',
                    fixed_copies='8 MiB bound: 16 KiB HOST FIFO, 1 MiB IPC frame, 64 KiB receive/poll buffers, 480-sample bus partitions and converter state',
                    no_application_credit_from='encoded storage, remote delivery or TX counters')),
            controls_mapping=dict(registered='native TNC MYCALL; no registration gate',compression='native ARQ_CRYPTO=0; uncompressed byte stream',
                busy_policy='native-default',mode_policy='unchanged adaptive ladder',host_chunk_bytes=256),
            evidence=dict(candidate_binding=candidate['binding'],tx=retained(out/'tx-fixtures/tx.json')))
        errors=validate_admission(receipt,d,bw)
        if errors:raise ValueError(f'{bw}: '+'; '.join(errors))
        admissions[str(bw)]=receipt
    # Retain every proof input (including captures and worker cleanup), not just
    # a summary flag. Source/build artifacts are independently revalidated.
    evidence=[retained(p) for p in sorted(out.rglob('*')) if p.is_file() and p.suffix in
              ('.json','.jsonl','.xml','.f64le','.pcm','.rx')]
    evidence.append(retained(ref['artifact']))
    record=dict(schema='hfinterop.mercury-throughput-qualified/1',rig=d['rig'],candidate_binding=candidate['binding'],
        endpoint_sha256=digest(d),admissions=admissions,evidence=evidence,native_tx_reference=ref)
    record['sha256']=digest(record)
    write_receipt(cache()/'mercury/throughput-qualified.json',record)
    write_receipt(out/'throughput-qualified.json',record)
    return record


def validate():
    base,candidate=validate_candidate()
    r=json.loads((cache()/'mercury/throughput-qualified.json').read_text())
    d=descriptor(base,candidate)
    if (r.get('schema')!='hfinterop.mercury-throughput-qualified/1' or
        r.get('sha256')!=digest({k:v for k,v in r.items() if k!='sha256'}) or
        r['candidate_binding']!=candidate['binding'] or r['endpoint_sha256']!=digest(d) or
        set(r['admissions'])!={str(b) for b in SETTINGS}):raise ValueError('stale Mercury qualification')
    check_artifacts(r['evidence'])
    verify_tree(r['native_tx_reference']['source'],r['native_tx_reference']['source_digest'])
    for bw in SETTINGS:
        errors=validate_admission(r['admissions'][str(bw)],d,bw)
        if errors:raise ValueError('; '.join(errors))
    return d,r


if __name__=='__main__':
    if len(sys.argv)!=2:raise SystemExit('usage: python -m mercury.qualification OUTPUT-EVIDENCE-ROOT')
    admit(sys.argv[1])
