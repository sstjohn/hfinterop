# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Synthetic single-implementation contracts; never fetch or run a modem."""
import pytest


def test_peer_free_structural_na_is_not_delivery_success():
    from single_impl.contracts import applicability
    assert applicability('mercury', 'mercury') == {
        'pair_kind': 'self', 'interop': 'not-applicable',
        'interop_reason_code': 'no-second-implementation', 'interop_denominator': 0}
    with pytest.raises(ValueError, match='cross-protocol'):
        applicability('mercury', 'freedata')


def test_peer_free_settings_scenarios_and_counts():
    from single_impl.contracts import KITS, scenarios, plan_counts
    assert KITS['mercury']['settings'] == [500, 2300, 2750]
    assert KITS['freedata']['settings'] == [250, 500, 1700, 2438]
    for kit, spec in KITS.items():
        cells = scenarios(kit)
        assert {c['bandwidth_hz'] for c in cells} == set(spec['settings'])
        assert {c['caller'] for c in cells} == {'A', 'B'}
        assert {c['direction'] for c in cells} == {'A->B', 'B->A'}
        assert all(c['interop_denominator'] == 0 for c in cells)
    assert plan_counts(3)['sessions'] == 3 * 64016


def test_peer_free_clock_and_raw_admission_exclusions():
    from single_impl.contracts import capability, admission
    for kit in ('mercury', 'freedata'):
        assert capability(kit)['reason_code'] == 'combined-native-step'
        assert capability(kit)['status'] == 'not-applicable'
        assert not admission(kit)['eligible']
    assert 'whole-object-admission' in admission('freedata')['reason_codes']
    assert admission('freedata')['deferred_surfaces']['p2p'] == 'native-compression-required'


def test_peer_free_source_inventory_is_strict(tmp_path):
    from single_impl.sources import inventory, digest, verify_tree
    (tmp_path/'a').write_bytes(b'source')
    expected = digest(inventory(tmp_path))
    verify_tree(tmp_path, expected)
    (tmp_path/'extra').write_text('unreviewed')
    with pytest.raises(RuntimeError, match='inventory'):
        verify_tree(tmp_path, expected)


def test_peer_free_fidelity_must_bind_native_reference(tmp_path):
    from single_impl.sources import validate_evidence
    with pytest.raises(RuntimeError, match='fidelity'):
        validate_evidence({}, {'build': 'synthetic'}, tmp_path)


def test_peer_free_preflight_never_fetches(tmp_path, monkeypatch):
    from single_impl import sources
    import urllib.request
    monkeypatch.setenv('HFMODEM_INTEROP_CACHE', str(tmp_path))
    monkeypatch.setattr(urllib.request, 'urlopen', lambda *a, **k: pytest.fail('test-time download'))
    with pytest.raises(RuntimeError, match='setup'):
        sources.validate('mercury')


def test_peer_free_conversion_partition_invariance():
    import numpy as np
    from scipy.signal import lfilter
    from single_impl.audio import Convert, COEFFICIENTS, pcm16
    x=np.sin(np.arange(1600)*.31)*.2
    expected=np.zeros(len(x)*6);expected[::6]=x
    expected=lfilter(COEFFICIENTS*6,[1.],expected)
    converter=Convert()
    actual=np.concatenate([converter.up(x[i:i+80]) for i in range(0,len(x),80)])
    np.testing.assert_allclose(actual,expected,atol=1e-15)
    down=Convert();partitioned=np.concatenate([down.down(actual[i:i+480]) for i in range(0,len(actual),480)])
    np.testing.assert_allclose(partitioned,Convert().down(actual),atol=1e-15)
    values,clips=pcm16([1,-1,0,0.5/32768,1.5/32768])
    assert values.tolist()==[32767,-32768,0,0,2] and clips==1


def test_peer_free_archive_pins_and_dependencies():
    from single_impl.sources import pins
    import re
    from pathlib import Path
    for pin in pins().values():
        assert re.fullmatch('[0-9a-f]{40}',pin['commit'])
        assert pin['commit'] in pin['archive_url']
        for key in ('archive_sha256','inventory_sha256'):assert re.fullmatch('[0-9a-f]{64}',pin[key])
    lock=(Path(__file__).parents[1]/'freedata/requirements.lock').read_text()
    assert '--hash=sha256:' in lock and '==' in lock
    assert not any(x in lock for x in ('git+','--index-url','--extra-index-url'))


def test_peer_free_mercury_pins_release_1_9_28():
    from pathlib import Path
    from single_impl.contracts import KITS
    from single_impl.sources import pins
    pin=pins()['mercury'];commit='c336566a9d367fb87ff051dea560c0def6ec5dbe'
    assert pin['release']=='v1.9.28' and pin['commit']==commit
    assert KITS['mercury']['protocol']=='mercury/1.9.28-rev0' and commit in KITS['mercury']['implementation']
    docs=Path(__file__).parents[1]/'docs'
    for name in ('KITS.md','SINGLE-IMPLEMENTATION.md'):assert f'v1.9.28 `{commit}`' in (docs/name).read_text()


def test_peer_free_sweep_fails_preflight_before_structural_na(monkeypatch):
    from sweep_backends import resolve
    from single_impl.contracts import KITS
    from single_impl import sources
    def missing(*a,**k):raise RuntimeError('missing-fidelity')
    monkeypatch.setattr(sources,'validate',missing)
    with pytest.raises(RuntimeError,match='missing-fidelity'):
        resolve(KITS['mercury']['protocol'],'mercury','adapter-default')


def test_peer_free_opt_in_characterization_keeps_original_selection():
    from throughput_plan import PLANS, plan_counts, condition_schedule
    assert 'characterize-single/1' in PLANS
    assert len(condition_schedule('characterize-hf/1'))==4
    counts=plan_counts('characterize-single/1',3)
    assert counts['sessions']==3*4*sum(n for _,n in condition_schedule('characterize-single/1'))


def test_peer_free_missing_native_host_replies_cannot_qualify():
    # Both sides dropping host replies is a fidelity failure, not equality.
    from single_impl.fidelity import host_equal
    assert not host_equal([dict(native=[],adapter=[])])
    assert not host_equal([dict(native=[{'native_tnc':'WRONG'}],adapter=[])])
    assert host_equal([dict(native=[{'native_tnc':'WRONG'}],adapter=[{'native_tnc':'WRONG'}])])


def test_peer_free_raw_message_cannot_separate_caller_from_sender():
    from single_impl.contracts import scenarios
    for row in scenarios('freedata'):
        if row['caller']!=row['direction'].split('->')[0]:
            assert row['status']=='not-applicable'
            assert row['reason_code'] in ('message-session-caller-is-sender','message-session-operation-unsupported')


def test_peer_free_native_shutdown_retains_group_until_clean_exit(tmp_path):
    import sys
    from single_impl.ipc import Process
    worker=Process([sys.executable,'-c',
        'import sys,time; sys.stdin.buffer.read(); time.sleep(.8)'],tmp_path/'worker.log')
    result=worker.close()
    assert result==dict(error=None,live_processes=0,returncode=0)
    assert worker.close()==result


def test_peer_free_raw_connection_requires_native_session_evidence():
    from single_impl.pair import Endpoint
    endpoint=Endpoint.__new__(Endpoint)
    endpoint.events=[];endpoint.got=bytearray();endpoint.connected=False;endpoint.ever_connected=False
    endpoint.handle([{'native_event':{'type':'arq','arq-transfer-outbound':{'state':'NEW'}}}],0)
    assert not endpoint.ever_connected  # Local submission alone is not connection.
    endpoint.handle([{'native_event':{'type':'arq','arq-transfer-outbound':{'state':'INFO_SENT'}}}],480)
    assert endpoint.ever_connected
    endpoint.ever_connected=False
    endpoint.handle([{'native_event':{'type':'arq','arq-transfer-inbound':{'state':'NEW'}}}],960)
    assert endpoint.ever_connected  # The native receiver accepted a real open frame.


def test_mercury_runtime_binds_dsp_packages_and_bundled_libraries(tmp_path, monkeypatch):
    from importlib import metadata
    from single_impl.build import package_runtime
    paths={}
    for name in ('numpy','scipy'):
        files=[f'{name}/__init__.py',f'{name}/dsp.so',f'{name}.libs/blas.so',f'{name}.dist-info/METADATA']
        for item in files:
            p=tmp_path/item;p.parent.mkdir(exist_ok=True);p.write_text(item)
        paths[name]=files
    class Distribution:
        def __init__(self,name):self.files=paths[name]
        def locate_file(self,path):return tmp_path/path
    monkeypatch.setattr(metadata,'distribution',Distribution)
    before=package_runtime(('numpy','scipy'))
    assert len(before)==8
    (tmp_path/'scipy.libs/blas.so').write_text('changed numerical runtime')
    assert before!=package_runtime(('numpy','scipy'))


def test_freedata_receive_requires_exact_independent_outcomes():
    from single_impl.fidelity import receive_equal
    native=[dict(mode='datac4',case='burst',frames=['aabb']),
            dict(mode='datac4',case='silence',frames=[])]
    assert receive_equal(native,native)
    assert not receive_equal([dict(r,frames=[]) for r in native],native)
    assert not receive_equal([dict(r,frames=['cc']) for r in native],native)
    assert not receive_equal(native[:1],native)
    assert not receive_equal([],[])


def test_scenarios_require_native_event_witnesses():
    from single_impl.pair import scenario_witnesses
    from types import SimpleNamespace
    def endpoint(events=(),flows=()):return SimpleNamespace(events=list(events),flows=list(flows))
    endpoints={'A':endpoint(),'B':endpoint()}
    assert not scenario_witnesses('backpressure',endpoints)['pass']
    assert not scenario_witnesses('idle-close-reconnect',endpoints)['pass']
    endpoints['A'].events=[dict(host_offer=dict(host_ack=True,native_admitted=None))]
    assert not scenario_witnesses('backpressure',endpoints)['pass']
    endpoints['A'].events.append(dict(host_offer=dict(native_admitted=False,reason_code='native-host-offer-failed')))
    assert not scenario_witnesses('backpressure',endpoints)['pass']
    endpoints['A'].events.append(dict(host_offer=dict(native_admitted=False,reason_code='message-session-busy')))
    assert scenario_witnesses('backpressure',endpoints)['pass']
    for ep in endpoints.values():
        ep.events=[dict(native_tnc='CONNECTED W9BBB'),dict(native_tnc='CONNECTED W9BBB')]
    assert not scenario_witnesses('idle-close-reconnect',endpoints)['pass']
    for ep in endpoints.values():
        ep.events.insert(1,dict(native_tnc='DISCONNECTED'))
    assert scenario_witnesses('idle-close-reconnect',endpoints)['pass']


def test_flow_summary_preserves_admission_units_and_unknowns():
    from single_impl.pair import flow_summary
    events=[dict(host_offer=dict(offered_bytes=256,host_ack=True,native_admitted=None)),
            dict(host_offer=dict(offered_bytes=256,host_ack=False,native_admitted=False))]
    flows=[dict(host_pending=12,native_inflight=20,host_free=100),
           dict(host_pending=8,native_inflight=40,host_free=104)]
    summary=flow_summary('mercury',flows,events)
    assert summary['host_ack_bytes']==256 and summary['rejected_bytes']==256
    assert summary['native_admitted_bytes']==0 and summary['native_admission_unknown_bytes']==256
    assert summary['observed_pending_peak_bytes']==48 and summary['host_free_min_bytes']==100
    assert not summary['complete_storage_bound']
    raw=flow_summary('freedata',[dict(command_bytes=10,arq_object_bytes=10,host_free=None,host_free_objects=0)],events)
    assert raw['host_free_min_bytes'] is None and raw['host_free_min_objects']==0
    assert raw['observed_pending_peak_bytes']==20  # references may overlap; not stream credit


def test_spectrum_records_bandwidth_and_absolute_levels():
    import numpy as np
    from single_impl.fidelity import measure_pcm
    samples=.5*np.sin(2*np.pi*1000*np.arange(8000)/8000)
    row=measure_pcm(samples,8000)
    assert row['low_hz']==pytest.approx(1000) and row['high_hz']==pytest.approx(1000)
    assert row['rms_dbfs']==pytest.approx(-9.0309,abs=.001)
    assert row['peak_dbfs']==pytest.approx(-6.0206,abs=.001)
    assert row['clipped_samples']==0
    assert measure_pcm(np.zeros(800),8000)['occupied_bandwidth_hz'] is None


@pytest.mark.parametrize('scenario,expected',[('bulk','pass'),('backpressure','fail'),('idle-close-reconnect','fail')])
def test_pair_payload_equality_does_not_replace_scenario_witnesses(tmp_path,monkeypatch,scenario,expected):
    import numpy as np
    from types import SimpleNamespace
    from single_impl import pair
    payload=bytes((i*73+29)%256 for i in range(8))
    class FakeEndpoint:
        def __init__(self,record,label,directory,bandwidth):
            self.label=label;self.events=[];self.flows=[];self.connected=True;self.ever_connected=True;self.active=1
            self.got=bytearray(payload if label=='B' else payload[::-1] if scenario=='idle-close-reconnect' else b'')
            self.process=SimpleNamespace(close=lambda:None,cleanup_result=dict(error=None,live_processes=0,returncode=0),
                                         request=lambda *a:(dict(host_ack=True),b''))
        def command(self,*args):pass
        def step(self,*args):return np.zeros(480)
        def flow(self,*args):return dict(host_free=65536)
        def evidence(self):return {}
    monkeypatch.setattr(pair,'Endpoint',FakeEndpoint)
    monkeypatch.setattr(pair,'validate',lambda *a,**k:dict(binding='fixture'))
    result=pair.run('mercury',500,tmp_path/'run',scenario=scenario,seconds=1,payload_bytes=8)
    assert result['status']==expected
    if expected=='fail':assert not result['scenario_witnesses']['pass']


def test_changed_dsp_runtime_invalidates_receipt_before_fidelity(tmp_path,monkeypatch):
    import json
    from single_impl import sources
    from interop_kit import rig, sha256
    runtime=tmp_path/'numpy-core.so';runtime.write_bytes(b'original')
    root=tmp_path/'mercury';root.mkdir()
    record=dict(platform='fixture',rig=rig('mercury'),adapter={},sources={},artifacts={},trees={},runtime_files={str(runtime):sha256(runtime)})
    record['binding']=sources.digest(record)
    (root/'candidate.json').write_text(json.dumps(record))
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(sources,'adapter_identity',lambda kit:{})
    monkeypatch.setattr(sources.platform,'system',lambda:'Linux')
    monkeypatch.setattr(sources.platform,'platform',lambda:'fixture')
    assert sources.validate('mercury',enabled=False)==record
    runtime.write_bytes(b'changed DSP implementation')
    with pytest.raises(RuntimeError,match='runtime artifact differs'):
        sources.validate('mercury',enabled=False)
