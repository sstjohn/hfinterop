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
    from throughput_plan import condition_schedule
    from interop_channel import PRESETS
    rows=condition_schedule('initial-single/1')
    assert rows[:2]==[(dict(model='identity/1',noise_enabled=False),1),(dict(model='awgn/1',noise_enabled=False),1)]
    assert {(c['model'],c['snr_db']) for c,n in rows[2:]}=={
        (m,s) for m in ('awgn/1',*PRESETS) for s in range(0,31,5)}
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


def test_missing_qualification_does_not_enable_mercury(tmp_path,monkeypatch):
    from single_impl import sources
    from single_impl.contracts import KITS
    from sweep_backends import resolve
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(sources,'validate',lambda kit:dict(binding='native'))
    result=resolve(KITS['mercury']['protocol'],'mercury','adapter-default')
    assert result['status']=='not-applicable'
    (tmp_path/'mercury').mkdir()
    (tmp_path/'mercury/throughput-qualified.json').write_text('{}')
    from mercury import qualification
    monkeypatch.setattr(qualification,'validate',lambda:(_ for _ in ()).throw(ValueError('stale proof')))
    with pytest.raises(ValueError,match='stale proof'):
        resolve(KITS['mercury']['protocol'],'mercury','adapter-default')


def test_current_qualification_enables_only_the_native_self_pair(tmp_path,monkeypatch):
    from single_impl import sources
    from single_impl.contracts import KITS
    from sweep_backends import resolve,saturation_capability
    from mercury import qualification
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(sources,'validate',lambda kit:dict(binding='base'))
    (tmp_path/'mercury').mkdir()
    (tmp_path/'mercury/throughput-qualified.json').write_text('{}')
    d=dict(status='ready',worker=dict(kind='mercury-sample-ipc',clock_contract='staged-sample/1',
                                    native_heap_bound=123,native_static_bytes=45))
    monkeypatch.setattr(qualification,'validate',lambda:(d,{}))
    protocol=KITS['mercury']['protocol']
    from interop_kit import rig
    assert resolve(protocol,'mercury','adapter-default')==dict(d,rig=rig('mercury'))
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
