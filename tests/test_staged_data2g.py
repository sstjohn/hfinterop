# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free sample-owner regressions; no native build is imported."""
import numpy as np
import pytest
from data2g.owner import Owner,calibrated_burst


class Fake:
    def __init__(self):self.lib=self;self.ptr=None;self.pending=self.arq=self.admitted=self.steps=0
    def flow(self):return dict(host_pending=self.pending,native_arq=self.arq,admitted=self.admitted)
    def check(self,status):assert status==0
    def d2_offer(self,ptr,blob,n):self.pending+=n;self.admitted+=n;return 0
    def d2_command(self,*args):return 0
    def events(self):return []
    def step(self,heard):
        self.steps+=1;n=min(100,self.pending);self.pending-=n;self.arq+=n
        return np.arange(80,dtype=float)/10000,None


def stages(owner,at,x=()):
    for stage in ('COMPLETE','TX-COMPLETE','RX','HOST','TIMERS'):
        owner.stage(stage,at,np.asarray(x) if stage=='RX' else np.empty(0))


def drive(parts):
    native=Fake();owner=Owner(native,calibrated=False);stages(owner,0)
    output=[];at=0
    for n in parts:
        output.extend(owner.pull(n,at));at+=n;stages(owner,at,np.zeros(n))
    return np.asarray(output),owner.flow(),native.steps


def test_data2g_owner_partition_invariance():
    a=drive([480]*4);b=drive([7,89,384,1,479,400,80,240,240])
    assert np.array_equal(a[0],b[0]) and a[1:]==b[1:]
    assert a[2]==4


def test_data2g_owner_backpressure_and_inline_admission():
    native=Fake();owner=Owner(native,calibrated=False)
    for s in ('COMPLETE','TX-COMPLETE','RX'):owner.stage(s,0,np.empty(0))
    for _ in range(64):assert owner.offer(b'x'*256,0)['accepted']==256
    assert owner.offer(b'x',0)==dict(accepted=0,host_ack_sample=0,admission_sample=None)
    assert owner.flow()['host_pending']==16384 and owner.flow()['admitted']==16384
    native.pending-=7;native.arq+=7
    assert owner.offer(b'x'*7,0)==dict(accepted=7,host_ack_sample=0,admission_sample=0)
    assert owner.flow()['native_arq']==7 and owner.flow()['host_pending']==16384


def test_data2g_owner_rejects_stale_and_reordered_work():
    owner=Owner(Fake());stages(owner,0)
    with pytest.raises(ValueError,match='reordered'):owner.stage('TIMERS',0,np.empty(0))
    with pytest.raises(ValueError,match='HOST'):owner.offer(b'x',0)
    with pytest.raises(ValueError,match='interval'):owner.pull(481,0)
    with pytest.raises(ValueError,match='nonmonotone'):owner.stage('COMPLETE',481,np.empty(0))
    owner.pull(480,0)
    with pytest.raises(ValueError,match='incomplete'):
        stages(owner,480,np.zeros(479))


def test_data2g_calibration_keeps_complete_conversion_tail():
    from single_impl.audio import Convert,COEFFICIENTS
    from throughput_admission import burst_measurement
    x=np.sin(np.arange(801)*2*np.pi*1500/8000)*.4
    actual,gain=calibrated_burst(x)
    full=Convert().up(np.r_[x,np.zeros((len(COEFFICIENTS)+5)//6)])
    assert np.array_equal(actual,full*gain) and len(actual)>6*len(x)
    assert abs(burst_measurement(actual)['level_db'])<.000001


def test_data2g_common_endpoint_refuses_overcredit():
    from data2g.endpoint import Endpoint
    class Pipe:
        def __init__(self):self.calls=[]
        def request(self,r):self.calls.append(r);return dict(accepted=len(bytes.fromhex(r['hex'])),host_ack_sample=40,admission_sample=40),b''
    e=Endpoint.__new__(Endpoint);e.now=40;e.pipe=Pipe();e.snapshot=lambda at:dict(native_free=7)
    assert e.offer(b'x'*8,0,40)['accepted']==0 and not e.pipe.calls
    assert e.offer(b'x'*7,0,40)['accepted']==7
    with pytest.raises(ValueError,match='stale'):e.offer(b'x',7,39)
    with pytest.raises(ValueError,match='size'):e.offer(b'x'*257,7,40)


def test_data2g_flow_and_playback_never_dispatch_native_work():
    native=Fake();owner=Owner(native,calibrated=False);stages(owner,0)
    before=owner.flow()
    for _ in range(4):assert owner.flow()==before
    assert np.array_equal(owner.pull(480,0),np.zeros(480)) and native.steps==0
    stages(owner,480,np.zeros(480))
    assert native.steps==1 and owner.flow()['next_sample']==960


def test_shared_finish_drains_both_synchronous_engines_before_protocol_end():
    from types import SimpleNamespace
    from sweep_runner import SampleClock,ProtocolEnd
    seen=[];failure=[False]
    class Endpoint:
        descriptor=dict(worker=dict(host_stage=True))
        next_event=None
        def __init__(self,side):self.side=side
        def stage(self,stage,at,samples=None):
            seen.append((self.side,stage))
            if self.side=='A' and stage=='TIMERS':failure[0]=True
        def barrier(self,at):seen.append((self.side,'barrier'))
    def check():
        if failure[0]:raise ProtocolEnd('arq-timeout',0,'connect')
    clock=SampleClock({s:Endpoint(s) for s in ('A','B')},SimpleNamespace(ab=object()),check=check)
    with pytest.raises(ProtocolEnd):clock.finish()
    assert seen[-4:]==[('A','TIMERS'),('B','TIMERS'),('A','barrier'),('B','barrier')]
    assert clock.finished
    before=seen.copy();clock.finish();assert seen==before


def test_data2g_reframing_keeps_native_ownership_and_host_refill_credit():
    native=Fake();owner=Owner(native,calibrated=False)
    for stage in ('COMPLETE','TX-COMPLETE','RX'):owner.stage(stage,0,np.empty(0))
    for _ in range(64):owner.offer(b'x'*256,0)
    native.pending=0;native.arq=16384
    assert owner.flow()['native_arq']==16384
    native.pending=16384;native.arq=0
    assert owner.flow()['host_pending']==0 and owner.flow()['native_arq']==16384
    for _ in range(64):assert owner.offer(b'y'*256,0)['accepted']==256
    assert owner.flow()['host_pending']==16384 and owner.flow()['native_arq']==16384
