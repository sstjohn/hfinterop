# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Focused red/green contracts; no native imports in peer-free tests."""
import io
from pathlib import Path
from types import SimpleNamespace as NS
import pytest


def test_peer_free_setting_identity_is_a_comparable_axis():
    from shrike.contracts import setting
    from throughput_report import contract_mismatches
    assert setting('pactor3')['identity'] == 'p3-fixed-work-v1'
    assert setting('pactor3')['speed_levels'] == list(range(1,7))
    assert setting('pactor1')['level'] == 1
    assert contract_mismatches(dict(setting_identity='p1-staged-v1'), dict(setting_identity='p3-fixed-work-v1')) == []
    with pytest.raises(ValueError): setting('pactor2')


def test_peer_free_release_pin_fails_closed(monkeypatch, tmp_path):
    import subprocess
    from shrike import paths
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    monkeypatch.setattr(paths, 'ROOT', tmp_path)
    monkeypatch.delenv('HFMODEM_COMMIT', raising=False)
    with pytest.raises(RuntimeError, match=f'lacks tag {paths.PIN}'): paths.verify_checkout()


@pytest.mark.parametrize('unexpected', [
    'packages/hfmodem/hfmodem/core/extra.py',
    'packages/hfmodem/hfmodem/core/extra.so.txt',
    'packages/hfmodem/extra.so',
    'packages/hfmodem/native/extra.rs',
    'packages/hfmodem/native/deeper/crate/target/extra',
    'packages/hfmodem/native/crate/target.txt',
    'packages/hfhost/extra.so',
    'packages/creance/extra.py',
    'crates/dsp/target/extra',
    'Cargo.toml',
])
def test_peer_free_checkout_ignores_only_untracked_build_products(monkeypatch, tmp_path, unexpected):
    import subprocess
    import interop_kit
    from shrike import paths
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    git = paths.git
    release = 'a' * 40
    monkeypatch.delenv('HFMODEM_COMMIT', raising=False)
    for module in (paths, interop_kit):
        monkeypatch.setattr(module, 'ROOT', tmp_path)
        monkeypatch.setattr(module, 'git', lambda root, *args:
                            release if args[:1] == ('rev-parse',) else git(root, *args))
    assert paths.verify_checkout() == release
    products = [
        'packages/hfmodem/hfmodem/core/_dsp.cpython-313-aarch64-linux-gnu.so',
        'packages/hfmodem/hfmodem/core/_dsp.pyd',
        'packages/hfmodem/native/target/release/build/output',
        'packages/hfmodem/native/dsp/target/release/build/output',
    ]
    for name in products:
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('build output')
    assert paths.verify_checkout() == release
    extra = tmp_path / unexpected
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text('unexpected input')
    with pytest.raises(RuntimeError, match='sources are dirty'):
        paths.verify_checkout()
    extra.unlink()
    for name in products:
        subprocess.run(['git', '-C', str(tmp_path), 'add', '--', name], check=True)
        with pytest.raises(RuntimeError, match='sources are dirty'):
            paths.verify_checkout()
        subprocess.run(['git', '-C', str(tmp_path), 'rm', '--cached', '--', name],
                       check=True, capture_output=True)


def test_peer_free_shrike_registered_only_for_own_protocol(monkeypatch):
    from interop_kit import rig
    import sweep_backends
    monkeypatch.setattr(sweep_backends, 'load_kit', lambda name: NS(descriptor=lambda p,s,r: dict(protocol=p, kit=name)))
    assert sweep_backends.resolve('pactor3', 'shrike', 'core-session') == dict(protocol='pactor3', kit='shrike', rig=rig('shrike'))
    with pytest.raises(ValueError): sweep_backends.resolve('pactor3', 'kestrel', 'core-session')


def test_peer_free_transparent_frontier_owns_split_escape():
    from shrike.flow import original_prefix
    spans = [NS(remaining=3,original=b'abc',atomic=False), NS(remaining=2,original=b'\x1e',atomic=True),
             NS(remaining=2,original=b'de',atomic=False)]
    assert [original_prefix(spans, n) for n in range(8)] == [0,1,2,3,4,4,5,6]
    with pytest.raises(ValueError): original_prefix(spans, 8)


def test_peer_free_native_flow_retry_never_returns_arq_to_host():
    from shrike.flow import NativeFlow
    import numpy as np
    ledger = NS(spans=[NS(remaining=100,original=b'x'*100,atomic=False)],
                accepted=100, confirmed=0, discarded=0, pending=100, wire_pending=100)
    arq = NS(payload_ledger=ledger, _outbuf=bytearray(80))
    f = NS(queued_wire=80,inflight_wire=20,host_pending_original=0,accepted_original=100,confirmed_original=0)
    r = NS(ptc=NS(settings={'MODE':'0'},arq=arq),flow=lambda:f, native_capacity=65536,
           sample=137, _buffer=np.zeros(0), _host_queue=[], _pending=None, _held=None)
    flow = NativeFlow()
    assert flow.snapshot(r, [])['host_pending'] == 80
    f.queued_wire=100; f.inflight_wire=0
    assert flow.snapshot(r, [])['native_arq'] == 20
    assert flow.snapshot(r, [])['host_pending'] == 80
    assert flow.snapshot(r, [])['sample'] == 137
    before = flow.snapshot(r, [])['encoded_storage']
    r._p4_cache = {('body', b'payload'): np.zeros(480)}
    assert flow.snapshot(r, [])['encoded_storage'] == before + 480*8 + len(b'payload')


def test_peer_free_calibration_uses_active_samples_and_is_immutable():
    import numpy as np
    from shrike.staged import sweep_pcm
    x = np.array([0., .1, -.1, 0.])
    result = sweep_pcm(x)
    np.testing.assert_allclose(result, [0,.12,-.12,0])
    assert not result.flags.writeable
    np.testing.assert_array_equal(x, [0,.1,-.1,0])
    with pytest.raises(ValueError): sweep_pcm(np.zeros(10))


def test_peer_free_same_sample_rounds_preserve_stage_order():
    import numpy as np
    from sweep_runner import SampleClock
    log=[]
    class E:
        descriptor={'worker':{'host_stage':True,'same_sample_rounds':True}}
        def __init__(self, side): self.side=side;self.next_event=None;self.round=0
        def stage(self, stage, at, samples=None): log.append((self.side,stage,at,0 if samples is None else len(samples)))
        def command(self, c, at): log.append((self.side,c,at,0))
        def barrier(self, at):
            self.round+=1;self.next_event=at if self.round==1 else at+137
            log.append((self.side,'BARRIER',at,0))
    clock=SampleClock(dict(A=E('A'),B=E('B')),NS(ab=NS()))
    clock.command('A','CONNECT',0);clock.finish()
    assert clock.finished and clock.now==0
    assert sum(e[1]=='CONNECT' for e in log)==1
    for side in ('A','B'):
        stages=[e[1] for e in log if e[0]==side and e[1]!='CONNECT']
        assert stages==['COMPLETE','TX-COMPLETE','RX','HOST','TIMERS','BARRIER']*2


def test_peer_free_native_family_rejects_unknown_waveforms():
    from shrike.fidelity import family
    assert family('SL6 LONG pkt 1276B status=0x23') == 'p3-long-6'
    assert family('P1 pkt#31 200Bd 20B QRT') == 'p1-data-200-qrt'
    assert family('P3 BREAK-IN 3B -> SL4') == 'p3-changeover'
    with pytest.raises(ValueError): family('unknown')


@pytest.mark.parametrize('initiated,mycall,dxcall,valid', [
    (False, 'N1CALL', '', True),
    (False, 'N1CALL', 'N0CALL', True),
    (False, 'N1CALL', 'OTHER', False),
    (False, 'N0CALL', 'N1CALL', False),
    (False, '', '', False),
    (True, 'N1CALL', 'N0CALL', True),
    (True, 'N1CALL', '', False),
    (True, 'N1CALL', 'OTHER', False),
])
def test_peer_free_native_connection_identity(initiated, mycall, dxcall, valid):
    from shrike.staged import PipeOwner
    arq = NS(state=NS(name='CONNECTED'), mycall=mycall, dxcall=dxcall,
             goodbye_acked=False, goodbye_unplaceable=False)
    runtime = NS(ptc=NS(settings={'MODE': '0', 'MYLEVEL': '1'},
                        arq=arq, protocol=NS(value='PACTOR-1')))
    owner = PipeOwner('pactor1', 500, 'N1CALL', 'N0CALL', runtime=runtime)
    owner.initiated = initiated
    owner.flow.snapshot = lambda *args: {}
    ack = NS(transmissions=(), observations=(), delivery=b'')
    if not valid:
        with pytest.raises(ValueError, match='native connection calls'):
            owner.collect(ack)
        assert not owner.connected
        return
    events = owner.collect(ack)
    caller, callee = ('N1CALL', 'N0CALL') if initiated else ('N0CALL', 'N1CALL')
    assert f'CONNECTED {caller} {callee} 500' in events
    assert not any(e.startswith('CONNECTED ') for e in owner.collect(ack))
    assert arq.dxcall == dxcall  # Never inject fixture identities into native ARQ.


def test_peer_free_adapter_logs_cause_before_cleanup_failure(monkeypatch, tmp_path):
    from shrike import paths, staged
    monkeypatch.setattr(paths, 'imports', lambda: None)
    monkeypatch.setattr(staged.faulthandler, 'enable', lambda: None)
    class Owner:
        def __init__(self, **kwargs): pass
        def request(self, *args): raise ValueError('original request failure')
        def close(self): raise RuntimeError('cleanup failure')
    monkeypatch.setattr(staged, 'PipeOwner', Owner)
    monkeypatch.setattr(staged.sys, 'stdin', NS(buffer=io.BytesIO(b'BARRIER 0\n')))
    monkeypatch.setattr(staged.sys, 'stdout', NS(buffer=io.BytesIO()))
    with (tmp_path / 'adapter.log').open('w') as log:
        monkeypatch.setattr(staged.sys, 'stderr', log)
        with pytest.raises(RuntimeError, match='cleanup failure'):
            staged.main(['pactor1', '500', 'N0CALL', 'N1CALL', 'true', 'OFF'])
        # Flushed before shutdown, including when cancellation masks the cause.
        content = (tmp_path / 'adapter.log').read_text()
        assert 'shrike staged adapter starting' in content
        assert "BARRIER 0" in content and 'ValueError: original request failure' in content


def test_peer_free_adapter_eof_names_failed_side_and_log(monkeypatch, tmp_path):
    from shrike.endpoint import Endpoint
    from sweep_runner import ProcessEndpoint
    def ended(*args, **kwargs): raise EOFError('adapter ended inside response')
    monkeypatch.setattr(ProcessEndpoint, 'request', ended)
    endpoint = Endpoint.__new__(Endpoint)
    endpoint.side, endpoint.config = 'B', tmp_path / 'B'
    with pytest.raises(EOFError, match='PACTOR endpoint B') as failure:
        endpoint.request('STAGE 52800 RX 480')
    assert 'STAGE 52800 RX 480' in str(failure.value)
    assert str(tmp_path / 'B' / 'adapter.log') in str(failure.value)


def test_peer_free_queued_and_inline_admissions_keep_native_stamps():
    from shrike.endpoint import Endpoint
    e=Endpoint.__new__(Endpoint)
    e.host_sequence=2;e.pending_admissions=[]
    def command(c,at): e.host_sequence+=1
    e.command=command
    e.read_admissions=lambda at: [dict(sequence=1,sample=at,bytes=256), dict(sequence=2,sample=at,bytes=128)]
    assert e.offer(b'x'*128,0,137)['accepted']==128
    assert e.pending_admissions==[dict(sequence=1,sample=137,bytes=256)]


def native():
    import os
    if os.environ.get('HFINTEROP_TEST_NATIVE_FLOW') != '1': pytest.skip('explicit prepared native run required')
    from shrike.paths import imports
    imports()


def test_native_sample_137_no_early_completion_and_readonly_flow():
    native()
    from shrike.staged import PipeOwner
    owner=PipeOwner('pactor1',500,'N0CALL','N1CALL')
    try:
        for stage in ('COMPLETE','TX-COMPLETE','RX','HOST','TIMERS'):
            owner.request(f'STAGE 0 {stage} 0', io.BytesIO())
        owner.request('BARRIER 0',io.BytesIO())
        owner.request('TX 0 137',io.BytesIO())
        for stage in ('COMPLETE','TX-COMPLETE'):
            owner.request(f'STAGE 137 {stage} 0',io.BytesIO())
        owner.request('STAGE 137 RX 137',io.BytesIO(bytes(137*8)))
        owner.request('HOST 137 0 CONNECT',io.BytesIO())
        assert owner.runtime.sample==137 and owner.runtime.tx.tx_end is None
        tx=owner.transmissions[0]
        from shrike.contracts import RIG
        assert tx.key_sample==137 and tx.start_sample==137+RIG["settle_samples"]
        a=owner.request('FLOWJSON 137',io.BytesIO())
        assert a==owner.request('FLOWJSON 137',io.BytesIO())
        assert owner.runtime.tx.tx_end is None
        with pytest.raises(ValueError): owner.runtime.complete_tx(tx.token,137)
    finally: owner.close()


def test_native_feeder_delayed_admission_and_stopped_retirement():
    native()
    from shrike.staged import PipeOwner
    from hfmodem.shrike.arq import State
    owner=PipeOwner('pactor1',500,'N0CALL','N1CALL')
    try:
        r=owner.runtime
        # Component fixture: a connected sender with an outstanding immutable
        # emission. This is flow evidence, never a negotiated session receipt.
        r.ptc.arq.state=State.CONNECTED
        r.ptc.arq.mycall, r.ptc.arq.dxcall = 'N0CALL', 'N1CALL'
        r.complete(0);r.receive(0,[])
        ack=r.host(0,0,'data',b'x'*256);owner.collect(ack)
        r.tx.send_p1_packet(b'pending',100,0)
        owner.collect(r._ack('HOST'))
        for seq in range(1,64): owner.collect(r.host(0,seq,'data',b'z'*256))
        state=owner.flow.snapshot(r,owner.transmissions)
        assert state['host_reserved']==16128 and state['host_pending']==16384 and state['admitted']==256
        assert state==owner.flow.snapshot(r,owner.transmissions)
        assert state['host_pending']+state['native_arq']+state['native_free']==65536
        assert len(owner.admissions)==1 and owner.admissions[0]['sample']==0
    finally: owner.close()


def test_feeder_every_host_refill_partial_io_and_stopped_retirement():
    from shrike.contracts import require_shared_feeder
    require_shared_feeder()
    from throughput_workload import Feeder,Payload,HIGH
    class E:
        def __init__(self): self.pending=self.accepted=0;self.block=False
        def snapshot(self,at): return dict(sample=at,host_pending=self.pending,native_arq=0,native_free=65536-self.pending,admitted=self.accepted,encoded_storage=self.pending)
        def offer(self,blob,offset,at):
            n=0 if self.block else min(len(blob),97)
            self.pending+=n;self.accepted+=n
            return dict(accepted=n,host_ack_sample=at,admission_sample=at if n else None)
    e=E();f=Feeder(Payload('A',100000),e,lambda event:None,native_bound=65536)
    f.stage(0,deadline=100)
    assert e.pending==HIGH
    e.pending-=97
    f.stage(1,deadline=100)
    assert e.pending==HIGH  # refill above the former low watermark
    before=f.offered;e.block=True
    f.stage(2,deadline=100)
    assert f.offered==before and e.pending==HIGH


def test_native_p4_feeder_delayed_admission_and_stopped_retirement():
    native()
    from shrike.p4 import component_runtime
    from shrike.staged import PipeOwner
    from hfmodem.shrike.p4turn import Kind
    r = component_runtime()
    owner = PipeOwner('pactor4', 2400, 'N0CALL', 'N1CALL', runtime=r)
    try:
        r.ptc.arq.mycall, r.ptc.arq.dxcall = 'N0CALL', 'N1CALL'
        r.complete(0); r.receive(0, [])
        owner.collect(r.host(0, 0, 'data', b'x' * 256))
        if r._pending is None:
            r.p4._data(0, kind=Kind.BODY)
            r._p4_drive()
            owner.collect(r._ack('HOST'))
        assert r._pending is not None
        for seq in range(1, 64):
            owner.collect(r.host(0, seq, 'data', b'z' * 256))
        state = owner.flow.snapshot(r, owner.transmissions)
        assert state['host_reserved'] == 16128 and state['admitted'] == 256
        assert state['host_pending'] + state['native_arq'] == 16384
        assert state['host_pending'] + state['native_arq'] + state['native_free'] == 65536
        assert state == owner.flow.snapshot(r, owner.transmissions)
        assert len(owner.admissions) == 1 and owner.admissions[0]['sample'] == 0
    finally:
        owner.close()


def test_native_isolation_no_background_or_device_start(monkeypatch):
    native()
    import socket
    import threading
    from hfmodem.shrike import onair
    from shrike.staged import PipeOwner
    def forbidden(*args,**kwargs): raise AssertionError('background/network/wall sleep forbidden')
    monkeypatch.setattr(socket,'socket',forbidden)
    monkeypatch.setattr(threading.Thread,'start',forbidden)
    monkeypatch.setattr(onair.time,'sleep',forbidden)
    owner=PipeOwner('pactor3',2400,'N0CALL','N1CALL')
    try:
        before=owner.runtime.flow()
        assert owner.runtime.flow()==before and owner.runtime.sample==0
        for stage in ('COMPLETE','TX-COMPLETE','RX','HOST','TIMERS'):
            owner.request(f'STAGE 0 {stage} 0',io.BytesIO())
        owner.request('BARRIER 0',io.BytesIO())
        assert owner.runtime.sample==0
        assert owner.runtime.rx.budget_policy=='p3-fixed-work-v1'
    finally: owner.close()
