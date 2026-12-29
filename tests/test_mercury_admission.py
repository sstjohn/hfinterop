# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Admission regressions; native cases require a fresh isolated candidate."""
import os
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[1]


def test_mercury_has_complete_keydown_level_receipts():
    assert (ROOT/'mercury/tx.py').exists(), 'Mercury complete-keydown TX receipt producer missing'


def test_tx_probe_initializes_each_library_before_rendering_datac3():
    """Each CDLL owns a pool; enumerating the candidate cannot prime the reference."""
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    import numpy as np
    from mercury import tx

    def library():
        lib=SimpleNamespace(ready=False)
        for name in ('hfi_tx_fixture','hfi_tx_capture','hfi_tx_gain','hfi_tx_count',
                     'hfi_runtime_start','hfi_level_enable'):
            setattr(lib,name,Mock(return_value=1))
        def modes(index,mode,payload,samples):
            if index: return 0
            lib.ready=True
            mode._obj.value=12  # Native DATAC3 enum, not CLI index 12 (MFSK500).
            payload._obj.value=126
            samples._obj.value=25520
            return 1
        lib.hfi_tx_modes=Mock(side_effect=modes)
        return lib

    candidate,reference=library(),library()
    shape=dict(mode=12,prefix=-1,frames=1,nav=0,pattern=-1,geometry=-1,
               payload_bytes=126,rate_ceiling_bps=126*8*8000/25520)
    def capture(lib,request,seed):
        assert lib.ready, 'native TX fixture DATAC3 returned -2: library pool uninitialized'
        assert request==shape
        return np.array([1,-1],dtype=np.int32),np.array([.12,-.12])

    with TemporaryDirectory() as directory, \
         patch.object(tx.C,'CDLL',side_effect=[candidate,reference]), \
         patch.object(tx,'native_axes',return_value=dict(levels=8)), \
         patch.object(tx,'native_controls',return_value=[23,111]), \
         patch.object(tx,'shapes',return_value=[shape]), \
         patch.object(tx,'capture',side_effect=capture) as render, \
         patch.object(tx,'burst_measurement',return_value={}), \
         patch.object(tx,'sha256',return_value='fixture-test'), \
         patch.object(tx,'write_receipt'):
        result=tx.probe('candidate.so','reference.so',Path(directory)/'fixtures')
    assert candidate.ready and reference.ready
    assert render.call_count==16 and len(result['bursts'])==4
    assert result['modes'][0]['shape']==shape


def test_tx_probe_rejects_different_native_inventories_before_rendering():
    from tempfile import TemporaryDirectory
    from unittest import TestCase
    from unittest.mock import Mock, patch
    from mercury import tx
    mode=dict(mode=12,payload=126,samples=25520,rate_ceiling_bps=126*8*8000/25520)
    candidate,reference=Mock(),Mock()
    with TemporaryDirectory() as directory, \
         patch.object(tx.C,'CDLL',side_effect=[candidate,reference]), \
         patch.object(tx,'mode_inventory',side_effect=[[mode],[mode|dict(payload=125)]]), \
         patch.object(tx,'shapes',return_value=[]) as shapes, \
         patch.object(tx,'capture') as capture, \
         patch.object(tx,'sha256',return_value='fixture-test'), \
         patch.object(tx,'write_receipt'):
        with TestCase().assertRaisesRegex(ValueError,'native TX mode inventories differ'):
            tx.probe('candidate.so','reference.so',Path(directory)/'fixtures')
        shapes.assert_not_called()
        capture.assert_not_called()


def test_common_runner_selects_mercury_sample_endpoint():
    from throughput_runner import endpoint_class, FlowProcess
    d=dict(worker=dict(kind='mercury-sample-ipc'))
    assert endpoint_class(d) is not FlowProcess, 'Mercury common sample endpoint missing'


def test_initial_single_schedule_covers_standard_conditions_without_precision_claim():
    from throughput_plan import GRID, condition_schedule
    rows=condition_schedule('initial-single/1')
    assert rows[:2]==[(dict(model='identity/1',noise_enabled=False),1),(dict(model='awgn/1',noise_enabled=False),1)]
    assert {(c['model'],c['snr_db']) for c,n in rows[2:]}=={
        (m,s) for m in GRID for s in range(0,31,5)}
    assert all(n==1 for c,n in rows)


def test_native_tx_coverage_rejects_unknown_modes_and_longer_keydowns():
    from mercury.endpoint import covered
    shape=dict(mode=1,prefix=2,frames=7,nav=0,pattern=-1,geometry=-1)
    modes=[dict(shape=shape)]
    assert covered(shape|dict(frames=1),modes)
    for k,v in (('mode',3),('prefix',3),('frames',8),('frames',0),('nav',1),('pattern',1),('geometry',1)):
        assert not covered(shape|{k:v},modes)


def test_qualification_rejects_mutated_capture_and_skipped_native_check(tmp_path):
    from mercury.qualification import retained,check_artifacts,passed_tests
    path=tmp_path/'capture';path.write_bytes(b'original')
    records=[retained(path)];check_artifacts(records)
    path.write_bytes(b'changed')
    with pytest.raises(ValueError,match='hash differs'):check_artifacts(records)
    xml=tmp_path/'tests.xml'
    for inner in ('<skipped/>','<failure/>','<error/>'):
        xml.write_text(f'<testsuites><testsuite><testcase name="native">{inner}</testcase></testsuite></testsuites>')
        with pytest.raises(ValueError,match='executed passing'):passed_tests(xml,['native'])
    xml.write_text('<testsuites><testsuite><testcase name="native"/></testsuite></testsuites>')
    passed_tests(xml,['native'])


def test_mercury_contact_cells_need_no_throughput_qualification(tmp_path,monkeypatch):
    from single_impl import sources
    from single_impl.contracts import KITS
    from sweep_backends import resolve
    from mercury import qualification
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(sources,'validate',lambda kit:dict(binding='native'))
    protocol=KITS['mercury']['protocol']
    assert resolve(protocol,'mercury','adapter-default')['status']=='not-applicable'
    (tmp_path/'mercury').mkdir();(tmp_path/'mercury/staged-candidate.json').write_text('{}')
    d=dict(status='ready',worker=dict(kind='mercury-sample-ipc',clock_contract='staged-sample/1'))
    monkeypatch.setattr(qualification,'endpoint',lambda:d)
    monkeypatch.setattr(qualification,'validate',lambda:(_ for _ in ()).throw(ValueError('stale proof')))
    from interop_kit import rig
    assert resolve(protocol,'mercury','adapter-default')==dict(d,rig=rig('mercury'))


def test_staged_endpoint_enables_only_the_native_self_pair(tmp_path,monkeypatch):
    from single_impl import sources
    from single_impl.contracts import KITS
    from sweep_backends import resolve,saturation_capability
    from mercury import qualification
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(sources,'validate',lambda kit:dict(binding='base'))
    (tmp_path/'mercury').mkdir()
    (tmp_path/'mercury/staged-candidate.json').write_text('{}')
    d=dict(status='ready',worker=dict(kind='mercury-sample-ipc',clock_contract='staged-sample/1',
                                    native_heap_bound=123,native_static_bytes=45))
    monkeypatch.setattr(qualification,'endpoint',lambda:d)
    protocol=KITS['mercury']['protocol']
    from interop_kit import rig
    assert resolve(protocol,'mercury','adapter-default')==dict(d,rig=rig('mercury'))
    assert saturation_capability(protocol,'mercury',d)['reason_code']=='native-qualification-required'
    (tmp_path/'mercury/throughput-qualified.json').write_text('{}')
    monkeypatch.setattr(qualification,'validate',lambda:(d,{}))
    assert saturation_capability(protocol,'mercury',d)['encoded_storage_bound']==168
    assert resolve(protocol,'mercury','tcp-host')['status']=='not-applicable'
    with pytest.raises(ValueError,match='cross-protocol'):resolve(protocol,'freedata','adapter-default')


@pytest.mark.skipif(not os.environ.get('HFINTEROP_TEST_MERCURY_STAGED'),reason='fresh Linux ARM64 staged candidate required')
def test_native_partial_offer_and_delayed_admission(tmp_path):
    from ardop.sources import environment
    from single_impl.ipc import Process
    from mercury.staged_build import validate_candidate
    base,candidate=validate_candidate()
    pipe=Process([base['python'],'-I','-B',str(ROOT/'mercury/sample_worker.py'),candidate['artifact'],
                  'W9AAA','500','--calibrated'],tmp_path/'worker.log',env=environment(tmp_path),cwd=tmp_path,timeout=60)
    try:
        assert pipe.read()[0]['ready']
        for stage in ('COMPLETE','TX-COMPLETE','RX','HOST','TIMERS'):
            pipe.request(dict(op='stage',stage=stage,sample=0,count=0))
        pipe.request(dict(op='tx',sample=0,count=6),size=48)
        for stage in ('COMPLETE','TX-COMPLETE','RX'):
            pipe.request(dict(op='stage',stage=stage,sample=6,count=6 if stage=='RX' else 0),
                         b'\0'*48 if stage=='RX' else b'')
        before=pipe.request(dict(op='flow'))[0]
        pipe.request(dict(op='host',kind='send',hex=b'1234567'.hex()))
        queued=pipe.request(dict(op='flow'))[0]
        assert queued['admitted']==before['admitted']==0
        assert queued['host_reserved']==queued['host_pending']==7
        pipe.request(dict(op='stage',stage='HOST',sample=6))
        after=pipe.request(dict(op='flow'))[0]
        assert after['admitted']==after['ring_pending']==7 and after['host_reserved']==0
        reply=pipe.request(dict(op='offer',sample=6,hex=b'abc'.hex()))[0]
        assert reply['admission']==dict(accepted=3,host_ack_sample=6,admission_sample=6)
        final=pipe.request(dict(op='flow'))[0]
        assert final['admitted']==final['host_pending']==10 and final['retired']==0
        assert 0<final['encoded_storage']<=final['native_heap_bound']
        assert pipe.request(dict(op='flow'))[0]==final
    finally:
        cleanup=pipe.close()
        assert cleanup['returncode']==0 and not cleanup.get('live_processes') and not cleanup.get('error')


def test_mercury_contact_cell_refuses_an_unadmitted_tx_shape(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from throughput_workload import UncoveredTxShape
    import mercury.endpoint as endpoint
    from mercury import qualification
    from single_impl import sources
    class Pipe:
        def __init__(self,*args,**kwargs):self.process=SimpleNamespace(pid=0,returncode=None)
        def read(self):return dict(ready=True,candidate=True,throughput_eligible=False),b''
    monkeypatch.setattr(endpoint,'Process',Pipe);monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    shape=dict(mode=12,prefix=-1,nav=1,pattern=-1,geometry=-1,frames=2)
    monkeypatch.setattr(qualification,'validate',lambda:({},dict(admissions={'2300':dict(modes=[dict(shape=shape)])})))
    descriptor=dict(python='/python',worker=dict(kind='mercury-sample-ipc',artifact='/artifact'))
    cell=dict(caller='A',bandwidth_hz=2300,resolved={})
    with pytest.raises(ValueError,match='no stated native TX inventory'):
        endpoint.Endpoint(descriptor,cell,'A',tmp_path,lambda event:None)
    (tmp_path/'mercury').mkdir();(tmp_path/'mercury/throughput-qualified.json').write_text('{}')
    emitted=[];ep=endpoint.Endpoint(descriptor,cell,'B',tmp_path,emitted.append)
    ep.events([dict(native_tx=shape)])
    with pytest.raises(UncoveredTxShape,match='uncovered native Mercury TX shape'):ep.events([dict(native_tx=shape|dict(mode=13))])
    assert [e['event'] for e in emitted]==['NATIVE-TX']


@pytest.fixture
def mercury_build(tmp_path,monkeypatch):
    """A staged Mercury build with every receipt real; only its admissions are taken as qualified."""
    import json,platform
    from interop_kit import rig,sha256
    from single_impl import sources
    from single_impl.sources import CHECKS,adapter_identity,digest,inventory
    from mercury import qualification,staged_build
    monkeypatch.setenv('HFMODEM_INTEROP_CACHE',str(tmp_path))
    monkeypatch.setattr(platform,'system',lambda:'Linux')
    monkeypatch.setattr(staged_build,'_built',set(),raising=False)
    monkeypatch.setattr(qualification,'qualified',lambda *a:None)
    hashed=[]
    monkeypatch.setattr(sources,'inventory',lambda root:hashed.append(str(root)) or inventory(root))
    root=tmp_path/'single-impl/mercury'
    files={}
    def put(name,data=b'x'):
        path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data);files[name]=path;return path
    for name in ('base/source/a.c','staged/source/a.c','tx/source/a.c','base/mercury.so','base/native-vectors',
                 'runtime/libpython.so','staged/mercury-sample.so','staged/sample-vectors','tx/tx-reference.so',
                 'qualified/capture.f64le','fidelity/host.json','fidelity/kept.pcm'):
        put(name,name.encode())
    tree=lambda name:digest(inventory(root/name))

    def receipts():
        base=dict(schema='hfinterop.single-build/1',kit='mercury',rig=rig('mercury'),sources={},
                  adapter=adapter_identity('mercury'),platform=platform.platform(),python='python3',
                  artifacts={str(files[n]):sha256(files[n]) for n in ('base/mercury.so','base/native-vectors')},
                  runtime_files={str(files['runtime/libpython.so']):sha256(files['runtime/libpython.so'])},
                  trees={str(root/'base/source'):tree('base/source')},fidelity_path=str(root/'fidelity/fidelity.json'))
        base['binding']=digest({k:v for k,v in base.items() if k!='fidelity_path'})
        check=dict(artifact='host.json',sha256=sha256(files['fidelity/host.json']),**{'pass':True})
        (root/'fidelity/fidelity.json').write_text(json.dumps(dict(schema='hfinterop.single-fidelity/1',binding=base['binding'],
            checks={c:check for c in CHECKS},differences=[],artifacts={'kept.pcm':sha256(files['fidelity/kept.pcm'])})))
        (root/'build.json').write_text(json.dumps(base))
        artifact,probe=files['staged/mercury-sample.so'],files['staged/sample-vectors']
        record=dict(base_binding=base['binding'],adapter=adapter_identity('mercury'),platform=platform.platform(),
                    artifact=str(artifact),artifact_sha256=sha256(artifact),probe=str(probe),probe_sha256=sha256(probe),
                    source=str(root/'staged/source'),source_digest=tree('staged/source'),storage=dict(static_bytes=1))
        record['binding']=digest(record)
        (root/'staged-candidate.json').write_text(json.dumps(record))
        d=qualification.descriptor(base,record)
        r=dict(schema='hfinterop.mercury-throughput-qualified/1',candidate_binding=record['binding'],endpoint_sha256=digest(d),
               admissions={str(b):dict(modes=[]) for b in qualification.SETTINGS},
               evidence=[qualification.retained(files[n]) for n in ('qualified/capture.f64le','tx/tx-reference.so')],
               native_tx_reference=dict(source=str(root/'tx/source'),source_digest=tree('tx/source')))
        r['sha256']=digest(r)
        (root/'throughput-qualified.json').write_text(json.dumps(r))
        hashed.clear()

    receipts()
    return root,files,receipts,hashed


def contact():
    from single_impl.contracts import KITS
    from sweep_backends import resolve
    from throughput_workload import stated_tx
    resolve(KITS['mercury']['protocol'],'mercury','adapter-default')
    for side in 'AB':stated_tx('mercury',dict(resolved={},bandwidth_hz=500),side)


def test_contacts_hash_each_source_tree_once_per_build(mercury_build):
    root,files,receipts,hashed=mercury_build
    for _ in range(3):contact()
    assert sorted(hashed)==sorted(str(root/t) for t in ('base/source','staged/source','tx/source'))
    files['staged/source/a.c'].write_bytes(b'rebuilt');receipts()
    contact()
    assert hashed==[str(root/'staged/source')]


@pytest.mark.parametrize('name',['runtime/libpython.so','base/mercury.so','base/native-vectors','staged/mercury-sample.so',
                                 'staged/sample-vectors','tx/tx-reference.so','qualified/capture.f64le',
                                 'fidelity/host.json','fidelity/kept.pcm'])
def test_every_contact_rehashes_what_it_runs_or_trusts(mercury_build,name):
    root,files,receipts,hashed=mercury_build
    contact()
    original=files[name].read_bytes()
    files[name].write_bytes(b'tampered')
    with pytest.raises((RuntimeError,ValueError)):contact()
    files[name].write_bytes(original)
    contact()


@pytest.mark.parametrize('name,field',[('build.json','binding'),('fidelity/fidelity.json','binding'),
                                       ('staged-candidate.json','binding'),('throughput-qualified.json','sha256')])
def test_every_contact_rereads_each_receipt(mercury_build,name,field):
    import json
    root,files,receipts,hashed=mercury_build
    contact()
    path=root/name;original=path.read_text()
    path.write_text(json.dumps(dict(json.loads(original),**{field:'stale'})))
    with pytest.raises((RuntimeError,ValueError)):contact()
    path.write_text(original)
    contact()


# The pinned carousel's ladders (carousel.c LADDER, LADDER_500, LADDER_2750,
# BW_TOP) and control modes, in native mode numbers.
LADDERS={500:[103,22,18,12,28,29,30],2300:[100,104,110,12,10,24,25,31],2750:[100,104,110,12,10,26,27,32]}
CONTROLS=[23,111]


def carousel(levels,deep=1,controls=CONTROLS):
    """A native library whose TX inventory hook reports LEVELS levels per bandwidth."""
    from types import SimpleNamespace
    def setting(bw,index,mode,frames):
        rows=[(1,m) for m in LADDERS[bw][:levels(bw)]]+[(2,103)]*deep+[(3,m) for m in controls]
        if index>=len(rows):return 0
        kind,mode._obj.value=rows[index];frames._obj.value=1 if kind==3 else 4
        return kind
    return SimpleNamespace(hfi_tx_setting=setting,car_max_level_for_bw=lambda bw:levels(bw)-1,
                           car_bw_level_mode=lambda bw,lv:LADDERS[bw][lv])


NATIVE_MODES=[dict(mode=m,payload=100,samples=10000,rate_ceiling_bps=80.)
              for m in sorted({m for ladder in LADDERS.values() for m in ladder}|set(CONTROLS))]
COMPLETE=lambda bw:len(LADDERS[bw])


@pytest.mark.parametrize('bandwidth',sorted(LADDERS))
def test_tx_inventory_holds_every_level_the_session_can_select(bandwidth):
    from mercury import tx
    inventory=tx.shapes(NATIVE_MODES,carousel(COMPLETE),bandwidth,8,CONTROLS)
    for mode in LADDERS[bandwidth]+CONTROLS:
        assert dict(mode=mode,prefix=-1,frames=1,nav=0,pattern=-1,geometry=-1).items()<=next(
            s for s in inventory if s['mode']==mode and s['frames']==1 and s['prefix']==-1).items()
    for mode in LADDERS[bandwidth]:
        assert any(s['mode']==mode and s['nav']==1 for s in inventory)


@pytest.mark.parametrize('bandwidth',sorted(LADDERS))
@pytest.mark.parametrize('lib',[
    # The hook drops the top level; the carousel's ladder still names it.
    lambda:carousel(COMPLETE).__dict__|dict(hfi_tx_setting=carousel(lambda bw:COMPLETE(bw)-1).hfi_tx_setting),
    # The hook and car_max_level_for_bw agree on one level fewer than carousel.h's CAR_NLEVELS.
    lambda:carousel(lambda bw:COMPLETE(bw)-1).__dict__,
    lambda:carousel(COMPLETE,deep=0).__dict__,
    lambda:carousel(COMPLETE,deep=2).__dict__,
    lambda:carousel(COMPLETE,controls=CONTROLS[:1]).__dict__,
    lambda:carousel(COMPLETE,controls=CONTROLS[::-1]).__dict__,
],ids=['level-dropped','ladder-short','no-deep-floor','two-deep-floors','one-control','controls-swapped'])
def test_tx_inventory_refuses_an_incomplete_native_setting_list(bandwidth,lib):
    from types import SimpleNamespace
    from mercury import tx
    with pytest.raises(ValueError,match=f'at {bandwidth} Hz|the {bandwidth} Hz ladder'):
        tx.shapes(NATIVE_MODES,SimpleNamespace(**lib()),bandwidth,8,CONTROLS)


def test_control_modes_resolve_through_the_pinned_mode_definitions(tmp_path,monkeypatch):
    from mercury import tx
    for name,text in (('modem/freedv/freedv_api.h','#define FREEDV_MODE_DATAC15 22\n#define FREEDV_MODE_DATAC16 23\n'),
                      ('modem/modem_mfsk.h','#define MERCURY_MODE_MFSK 100\n'),
                      ('modem/modem_psk.h','#define MERCURY_MODE_PSKC 111\n'),
                      ('datalink_arq/arq_protocol.h','#define ARQ_CONTROL_MODE  FREEDV_MODE_DATAC16\n'
                                                      '#define ARQ_CONTROL_MODE_FAST MERCURY_MODE_PSKC\n')):
        (tmp_path/name).parent.mkdir(parents=True,exist_ok=True);(tmp_path/name).write_text(text)
    monkeypatch.setattr(tx,'fetch',lambda kit,offline:tmp_path)
    assert tx.native_controls()==[23,111]
