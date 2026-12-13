# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pure queue contract tests; these do not qualify the native modem."""
import pytest
from freedata.flow import ObjectQueue


def test_ordered_objects_and_distinct_reservation_admission_arq():
    q = ObjectQueue(object_size=512)
    assert q.offer(b'a' * 256) == 256
    assert q.next_object() is None
    assert q.offer(b'b' * 256) == 256
    token, data = q.next_object()
    assert data == b'a' * 256 + b'b' * 256
    assert q.snapshot()['host_reserved'] == 512
    assert q.snapshot()['admitted'] == 0
    q.admit(token)
    assert q.snapshot()['host_reserved'] == 0
    assert q.snapshot()['host_pending'] == 512
    q.frame(token)
    assert q.snapshot()['host_pending'] == 0
    assert q.snapshot()['native_arq'] == 512
    q.release(token)
    assert q.snapshot()['native_arq'] == 0
    assert q.snapshot()['admitted'] == 512


def test_host_limit_and_native_storage_bound():
    q = ObjectQueue(object_size=4096, storage_bound=8192)
    for _ in range(32):
        assert q.offer(b'x' * 256) == 256
    assert q.offer(b'x') == 0
    first, _ = q.next_object()
    q.admit(first)
    q.frame(first)
    assert q.snapshot()['host_pending'] == 4096
    # ARQ opens host credit but still consumes the separate storage bound.
    assert q.offer(b'x') == 0
    q.release(first)
    assert q.offer(b'x' * 256) == 256


def test_busy_object_can_be_retried_without_copying_or_losing_suffix():
    q = ObjectQueue(object_size=512, max_objects=1)
    q.offer(b'a' * 256)
    token, data = q.next_object(flush=True)
    assert q.next_object(flush=True) == (token, data)
    assert q.offer(b'b' * 256) == 0
    with pytest.raises(ValueError):
        q.release(token)
    q.admit(token)
    with pytest.raises(ValueError):
        q.admit(token)
    q.frame(token)
    q.release(token)
    assert q.offer(b'b' * 256) == 256
    assert q.next_object(flush=True)[1] == b'b' * 256


def test_validation_and_no_remote_credit_api():
    q = ObjectQueue()
    with pytest.raises(ValueError):
        q.offer(b'x' * 257)
    with pytest.raises(ValueError):
        q.frame(123)
    assert not hasattr(q, 'delivered')
    for kwargs in ({'object_size': 0}, {'max_objects': 0}, {'storage_bound': 255}):
        with pytest.raises(ValueError):
            ObjectQueue(**kwargs)


def test_small_offers_split_without_reordering_or_exceeding_object_bound():
    q = ObjectQueue(object_size=256, max_objects=2)
    assert q.offer(b'a' * 255) == 255
    assert q.offer(b'bc') == 2
    assert q.snapshot()['objects'] == 2
    first, data = q.next_object()
    assert data == b'a' * 255 + b'b'
    second, data = q.next_object(flush=True)
    assert second == first  # oldest reservation remains stable
    q.admit(first)
    second, data = q.next_object()
    assert data == b'c'
    with pytest.raises(ValueError):
        q.admit(first)
    q.admit(second)
    assert q.snapshot()['storage_bytes'] == 257
    assert q.offer(b'd') == 0


def test_refill_after_framing_above_historical_low_reference():
    q = ObjectQueue(object_size=256, max_objects=128)
    for _ in range(64):
        assert q.offer(b'x' * 256) == 256
    assert q.offer(b'x') == 0
    token, _ = q.next_object()
    q.admit(token)
    q.frame(token)
    assert q.snapshot()['host_pending'] == 16128
    assert q.offer(b'x' * 256) == 256
    assert q.snapshot()['host_pending'] == 16384


def test_common_feeder_keeps_delayed_reservations_until_native_admission():
    from throughput_workload import Feeder, Payload, NativeCredit, HIGH
    class Endpoint:
        def __init__(self):
            self.q=ObjectQueue(object_size=HIGH);self.credit=NativeCredit();self.admissions=[]
        def snapshot(self,at):
            s=self.q.snapshot()
            return self.credit.observe(s|dict(sample=at,native_free=HIGH-s['host_pending']))
        def offer(self,blob,offset,at):
            n=self.q.offer(blob)
            return dict(accepted=0,reserved=bool(n),host_ack_sample=at,admission_sample=None)
        def drain_admissions(self,at):
            rows,self.admissions=self.admissions,[];return rows
    e=Endpoint();events=[];f=Feeder(Payload('A',4*HIGH),e,events.append,native_bound=65536)
    f.stage(0,deadline=999999);f.settle(0)
    assert f.offered==0 and f.reserved_bytes==HIGH and f.first_admission is None
    f.stage(480,deadline=999999);f.settle(480)
    assert f.reserved_bytes==HIGH
    token,data=e.q.next_object();e.q.admit(token);e.q.frame(token)
    e.admissions.append(dict(sample=960,bytes=len(data)));f.settle(960)
    assert f.offered==HIGH and f.first_admission==960 and f.reserved_bytes==0
    f.stage(960,deadline=999999)
    assert f.reserved_bytes==HIGH and e.snapshot(960)['native_arq']==HIGH
    assert sum(x['bytes'] for x in events if x['event']=='NATIVE-ADMISSION')==HIGH
    assert {x['sample'] for x in events if x['event']=='NATIVE-ADMISSION'}=={960}


def test_common_feeder_rejects_retrospective_asynchronous_admission():
    from throughput_workload import Feeder, Payload
    class Endpoint:
        def drain_admissions(self,at):return [dict(sample=9,bytes=1)]
    f=Feeder(Payload('A',256),Endpoint(),lambda e:None,native_bound=65536)
    f.reserved=[[10,0,0,1]];f.reserved_bytes=1
    with pytest.raises(ValueError,match='predates reservation'):f.settle(20)
