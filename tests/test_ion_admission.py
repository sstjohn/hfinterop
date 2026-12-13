# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from pathlib import Path
import json
import pytest


def test_ion_complete_keydown_receipts_exist():
    assert (Path(__file__).resolve().parents[1]/'ion/tx.py').is_file(), 'Ion complete-keydown receipts missing'


def test_common_runner_selects_ion_sample_endpoint():
    from throughput_runner import endpoint_class
    assert endpoint_class(dict(worker=dict(kind='ion-sample-ipc'))).__module__=='ion.endpoint', 'Ion common sample endpoint missing'


@pytest.fixture
def native_source():
    from ion.build import source,pin
    from single_impl.sources import cache
    if not (cache()/'sources/ion').exists() and not (cache()/'archives'/pin()['archive']).exists():
        pytest.skip('offline pinned Ion fixture absent on this host')
    return source()/'crates/ion/src'


def test_ion_native_inventory_and_default_policy(native_source):
    config=(native_source/'link/station/config.rs').read_text()
    assert 'compress: false' in config and 'max_burst_s: 8.0' in config and 'max_burst_long_s: 32.0' in config
    assert 'pub const LADDER: [Level; 17]' in (native_source/'level.rs').read_text()
    stream=(native_source/'link/stream.rs').read_text()
    assert 'pub const OPTS: [Opt; 11]' in stream and 'pub const BLOCK_MAX: usize = 16384' in stream
    audio=(native_source/'link/audio.rs').read_text()
    assert 'pub const WIDE: bool = false' in audio
    assert 'if ease && let Some(td) = opt.td_clip.as_mut()' in audio
    assert 'if !phy::td_clip_on()' in audio
    station=(native_source/'link/station.rs').read_text()
    for part in ('self.out.len()', 'self.inflight.values().map(Vec::len)', 'self.unsent.iter().map(Vec::len)',
                 'self.stream_tx.as_ref()', 'self.stream_prev.as_ref()'):
        assert part in station


def test_ion_native_node_and_timing_seams(native_source):
    source=(native_source/'link/node.rs').read_text()
    assert source.count('let b = self.station.poll_tx(now)?;')==1
    for text in ('if self.busy()', 'self.watch_tones(samples, now)', 'self.rx.process(samples, &mut self.bursts)',
                 'self.station.on_tx_done(now)', 'self.rx.stream_tx_end(None)', 'self.rx.skip(samples.len())'):
        assert text in source
    bridge=(Path(__file__).resolve().parents[1]/'ion/bridge.rs').read_text()
    assert 'at % 480 == 0 || o.completed' in bridge
    assert 'o.node.tx_done(now)' in bridge and 'assert_eq!(o.offset, o.tx.len())' in bridge
    assert 'o.node.push_gap(n)' in bridge


def test_ion_common_endpoint_refuses_overcredit():
    from ion.endpoint import Endpoint
    class Pipe:
        def __init__(self):self.calls=[]
        def request(self,request):
            self.calls.append(request)
            return dict(accepted=len(bytes.fromhex(request['hex'])),host_ack_sample=40,admission_sample=40),b''
    e=Endpoint.__new__(Endpoint);e.now=40;e.pipe=Pipe()
    e.snapshot=lambda at:dict(native_free=7)
    assert e.offer(b'x'*8,0,40)['accepted']==0 and not e.pipe.calls
    assert e.offer(b'x'*7,0,40)==dict(accepted=7,host_ack_sample=40,admission_sample=40)
    with pytest.raises(ValueError,match='stale'):e.offer(b'x',7,39)
    with pytest.raises(ValueError,match='size'):e.offer(b'x'*257,7,40)


def test_ion_shape_guard_rejects_unknown_geometry():
    from ion.tx import covered
    shape=dict(wave='ONormal',code=10,cue=False,ease=False,slot=0,option=0,frames=3,spans=[[0,1296]]*3)
    inventory=[shape|dict(maximum_frames=3,maximum_bits=3888,spans=[[0,1296]])]
    assert covered(shape,inventory)
    assert not covered(shape|dict(code=18),inventory)
    assert not covered(shape|dict(frames=4),inventory)
    assert not covered(shape|dict(spans=[[99,1296]]),inventory)
    assert not covered(shape|dict(slot=2),inventory)


def test_ion_receipt_requires_executed_tests(tmp_path):
    from ion.qualification import passed
    path=tmp_path/'test.xml'
    for child in ('<skipped/>','<failure/>','<error/>'):
        path.write_text(f'<testsuite><testcase name="required">{child}</testcase></testsuite>')
        with pytest.raises(ValueError,match='executed'):passed(path,['required'])
    path.write_text('<testsuite><testcase name="required"/></testsuite>')
    passed(path,['required'])
    with pytest.raises(ValueError,match='executed'):passed(path,['missing'])


def test_ion_replay_rejects_missing_inventory(tmp_path):
    from ion.qualification import verify_replay
    (tmp_path/'replay-twice.json').write_text('[]')
    with pytest.raises(ValueError,match='inventory'):verify_replay(tmp_path,{})


def test_missing_ion_qualification_keeps_exclusion(tmp_path,monkeypatch):
    from single_impl.contracts import KITS
    from sweep_backends import resolve,saturation_capability
    import single_impl.sources as sources
    import ion.build as build
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    monkeypatch.setattr(build,'validate',lambda:dict(binding='candidate'))
    d=resolve(KITS['ion']['protocol'],'ion','adapter-default')
    assert d['status']=='not-applicable' and d['reason_code']=='native-qualification-required'
    assert saturation_capability(KITS['ion']['protocol'],'ion',d)['status']=='not-applicable'


def test_stale_ion_qualification_fails_instead_of_falling_back(tmp_path,monkeypatch):
    import single_impl.sources as sources
    import ion.qualification as q
    from single_impl.contracts import KITS
    from sweep_backends import resolve
    (tmp_path/'ion').mkdir();(tmp_path/'ion/throughput-qualified.json').write_text('{}')
    monkeypatch.setattr(sources,'cache',lambda:tmp_path)
    def stale():raise ValueError('stale evidence')
    monkeypatch.setattr(q,'validate',stale)
    with pytest.raises(ValueError,match='stale evidence'):resolve(KITS['ion']['protocol'],'ion','adapter-default')


def test_ion_feeder_preserves_framed_frontier_on_stream_fallback():
    from throughput_workload import NativeCredit
    credit=NativeCredit()
    assert credit.observe(dict(admitted=16384,host_pending=16384,native_arq=0))['host_pending']==16384
    assert credit.observe(dict(admitted=16384,host_pending=0,native_arq=16384))['native_arq']==16384
    # Returning an unconfirmed native stream to its queue grants no new HOST credit.
    state=credit.observe(dict(admitted=16384,host_pending=16384,native_arq=0))
    assert (state['host_pending'],state['native_arq'])==(0,16384)
    state=credit.observe(dict(admitted=32768,host_pending=32768,native_arq=0))
    assert (state['host_pending'],state['native_arq'])==(16384,16384)


def test_ion_demand_rejects_duplicates_and_shortened_rounds():
    from ion.probes import parse_demand
    lines=[f'ARQ {level} {long} {cue} 100 100 2 2' for level in range(17)
           for long in range(2) for cue in range(2)]
    lines += [f'STREAM {opt} {clean} 1024 1024' for opt in range(11) for clean in range(2)]
    rows,maximum,failed=parse_demand(('\n'.join(lines)+'\n').encode())
    assert len(rows)==90 and maximum==1024 and not failed
    duplicate=lines.copy();duplicate[-1]=duplicate[-2]
    with pytest.raises(ValueError,match='inventory'):parse_demand(('\n'.join(duplicate)).encode())
    lines[0]='ARQ 0 0 0 100 101 2 3'
    assert parse_demand(('\n'.join(lines)).encode())[2]
