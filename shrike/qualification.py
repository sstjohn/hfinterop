# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Assemble measured ordinary admission gates; no automatic eligibility."""
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET
from interop_kit import sha256
from interop_sweep import exclusive_json
from shrike.contracts import setting, require_shared_feeder


def qualify(protocol, fidelity, out, *, replays, native_tests):
    from shrike.paths import descriptor, HERE, current
    from shrike.demand import measure
    from throughput_admission import produce, validate_admission
    require_shared_feeder()
    out = Path(out); out.mkdir(parents=True, exist_ok=False)
    cfg=setting(protocol)
    evidence=json.loads(Path(fidelity).read_text())
    if evidence['setting'] != cfg or evidence['source_build'] != current():
        raise ValueError('stale native fidelity evidence')
    from shrike.replay import compare
    replay_evidence=[]
    for path in replays:
        repeated=json.loads(Path(path).read_text())
        if compare(repeated['first'],repeated['second']) != repeated:
            raise ValueError('replay comparison receipt differs')
        first=json.loads((Path(repeated['first'])/'receipt.json').read_text())
        if (first['scenario']!='acknowledged-close' or first['outcome']!='goodbye_acked' or
            first['setting']!=cfg or first['source_build']!=current()):
            raise ValueError('acknowledged-close replay source/setting differs')
        replay_evidence.append(dict(caller=first['caller'],path=str(Path(path).resolve()),sha256=sha256(path)))
    if sorted(r['caller'] for r in replay_evidence)!=['A','B']:
        raise ValueError('both callers require two isolated replays')
    native_cases=ET.parse(native_tests).findall('.//testcase')
    required={'test_every_tx_edge_is_a_deadline_and_unadmitted_work_blocks_time',
              'test_staged_uses_the_realtime_pcm_render',
              'test_realtime_session_never_enters_staged_code',
              'test_normal_opening_upgrades_from_pcm_and_delivers_p3',
              'test_fresh_processes_repeat_events_pcm_and_delivery'}
    # Parametrized cases report as name[params]; each required test must be present in some form.
    if (not required <= {c.attrib['name'].split('[')[0] for c in native_cases} or
        any(c.find(tag) is not None for c in native_cases for tag in ('failure','error','skipped'))):
        raise ValueError('native staged fidelity/isolation/replay suite incomplete')
    demand=measure(protocol, out/'round-demand.json')
    junit=out/'flow-tests.xml'
    names=('test_native_feeder_delayed_admission_and_stopped_retirement',
           'test_feeder_every_host_refill_partial_io_and_stopped_retirement')
    argv=[sys.executable,'-m','pytest','--noconftest','-p','no:cacheprovider','-q',
          *[str(HERE.parent/'tests/test_shrike.py')+'::'+name for name in names],
          '--junitxml='+str(junit)]
    with (out/'flow-tests.log').open('xb') as log:
        subprocess.run(argv,cwd=HERE.parent,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=180)
    cases=ET.parse(junit).findall('.//testcase')
    if {c.attrib['name'] for c in cases}!=set(names) or any(list(c) for c in cases):
        raise ValueError('flow gate missing, skipped, or failed')
    manifest=dict(modes=evidence['modes'],fixtures=evidence['fixtures'],
        feeder=dict(policy='saturation-feeder/2',semantics='aggregate-host-pending-excludes-arq/1',
                    host_capacity=16384,native_storage_bound=65536,encoded_storage_bound=67108864,
                    fixed_copy_bound=67108864,rate_ceiling_bps=3600 if protocol=='pactor3' else 200,
                    largest_burst_bytes=demand['maximum_bytes'],native_round_demand=demand,
                    tests=dict(fastest_no_idle=True,partial_io=True,delayed_admission=True,stopped_retirement=True),
                    test_evidence=dict(fastest_no_idle='every enabled native round at HIGH equals the 65536-byte reference',
                        partial_io='shared Feeder partial admission and every-HOST refill',
                        delayed_admission='native pending emission retains timestamped offers',
                        stopped_retirement='unchanged native snapshots and bounded shared offers',
                        junit=dict(path=str(junit.resolve()),sha256=sha256(junit)))),
        controls_mapping=dict(registered='enabled',compression='OFF',busy='native-default'),
        evidence=dict(setting_identity=cfg['identity'],replay=replay_evidence,
                      native_tests=dict(path=str(Path(native_tests).resolve()),sha256=sha256(native_tests)),
                      fidelity_path=str(Path(fidelity).resolve()),
                      fidelity_sha256=sha256(fidelity),mode_readback='MODE 0',connect='normal',
                      surface='core-session',native_controls='MYLEVEL and MODE checked in each worker'))
    d=descriptor(protocol)
    receipt=produce(manifest,d,cfg['bandwidth_hz'])
    receipt['setting_identity']=cfg['identity']
    exclusive_json(out/'admission.json',receipt)
    errors=validate_admission(receipt,d,cfg['bandwidth_hz'],protocol)
    exclusive_json(out/'assessment.json',dict(blocked_reasons=errors,setting_identity=cfg['identity']))
    if errors: raise ValueError('; '.join(errors))
    return receipt


def admission_evidence_errors(receipt, descriptor):
    """Read retained proofs; preflight never creates or repairs evidence."""
    errors=[]
    e=(receipt or {}).get('evidence',{})
    if e.get('setting_identity') != descriptor.get('setting_identity'):
        errors.append('missing or mismatched PACTOR setting identity')
    files=[e.get('native_tests',{}), (receipt or {}).get('feeder',{}).get('test_evidence',{}).get('junit',{}),
           dict(path=e.get('fidelity_path'),sha256=e.get('fidelity_sha256'))]
    replays=e.get('replay',[])
    if sorted(r.get('caller','') for r in replays)!=['A','B']:
        errors.append('missing both-caller isolated replay evidence')
    files.extend(replays)
    for item in files:
        try:
            if sha256(item['path'])!=item['sha256']:errors.append('PACTOR qualification evidence hash differs')
        except (KeyError,TypeError,OSError):errors.append('missing retained PACTOR qualification evidence')
    try:
        fidelity=json.loads(Path(e['fidelity_path']).read_text())
        if fidelity['source_build']!=descriptor['source_receipt'] or fidelity['modes']!=receipt['modes']:
            errors.append('PACTOR fidelity source or inventory differs')
    except (KeyError,TypeError,OSError,ValueError):errors.append('missing native PACTOR waveform fidelity')
    return errors
