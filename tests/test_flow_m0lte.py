# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from test_flow_xaranext import check_capability
import pytest


def test_m0lte_throughput_capability():
    check_capability('m0lte', kind='ardop-pipe', protocol='ardop1')


def test_combined_feeder_settles_native_admission_at_same_sample():
    from throughput_workload import Feeder, Payload
    class Endpoint:
        admitted = 0
        pending = 0
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending, native_arq=self.admitted,
                        host_reserved=self.pending,
                        native_free=65536-self.pending-self.admitted, admitted=self.admitted)
        def offer(self, blob, offset, at):
            self.pending += len(blob)
            return dict(accepted=0, queued=True, host_ack_sample=at, admission_sample=None)
        def settle_offer(self, at):
            n = self.pending
            self.pending = 0
            self.admitted += n
            return dict(accepted=n, admission_sample=at)
    ep = Endpoint(); events = []
    feeder = Feeder(Payload('A', 1024), ep, events.append, native_bound=65536)
    feeder.stage(0, deadline=48000)
    assert feeder.offered == 0
    assert feeder.queued_bytes == ep.pending == 1024
    assert not any(e['event'] == 'NATIVE-ADMISSION' for e in events)
    feeder.settle(0)
    assert feeder.offered == 1024 and feeder.unaccepted == b''
    assert feeder.queued_bytes == 0
    assert feeder.first_admission == 0
    assert events[-1]['event'] == 'NATIVE-ADMISSION'


def test_native_queue_pending_retirement_and_frozen_observation(tmp_path):
    import os
    import pytest
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('requires prepared M0LTE candidate')
    from test_staged_m0lte import native_trace
    native_trace(tmp_path/'native-flow', flow=True)


@pytest.mark.parametrize('chunk', [1, 17, 256])
def test_full_existing_capacity_batch_fits_request_line(chunk):
    import json
    import numpy as np
    from ardop.native import M0LTE

    class Process:
        def request(self, request, pcm=b''):
            line = json.dumps(request, separators=(',', ':')).encode()
            assert 131072 < len(line) <= M0LTE.request_limit
            count = sum(len(h['hex'])//2 for h in request['host'] if h['kind'] == 'data')
            return dict(flow=dict(host_pending=count, native_arq=0, native_free=65536-count,
                                  admitted=count, encoded_storage=0), events=[]), b''

    station = M0LTE.__new__(M0LTE)
    station.process, station.previous, station.samples = Process(), 0, np.array([])
    station.hosts, station.lines, station.staged_bytes = [], [], 0
    station.native_flow = dict(host_pending=0, native_arq=0, native_free=65536, admitted=0, encoded_storage=0)
    for offset in range(0, M0LTE.capacity, chunk):
        station.data(bytes(min(chunk, M0LTE.capacity-offset)), 0)
    assert station.flow()['host_pending'] == 65536
    station.timer(480)
    assert station.flow()['host_pending'] == station.flow()['admitted'] == 65536
    assert station.flow()['native_free'] == station.flow()['native_arq'] == 0


def test_m0lte_managed_bounds():
    import json
    import os
    import struct
    import subprocess
    from ardop.m0lte_capacity import CAPACITY
    from ardop.sources import validate
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('requires fresh compiled M0LTE adapter')
    record = validate('m0lte')
    artifact = next(p for p in record['artifacts'] if p.endswith('/hfinterop-ardop.dll'))
    argv = [record['toolchain']['path'], artifact]
    def run(requests):
        wire = b''.join(json.dumps(r, separators=(',', ':')).encode()+b'\n' for r in requests)
        return subprocess.run(argv, input=wire, capture_output=True, timeout=30)
    full = dict(op='barrier', at=0, n=0, host=[dict(kind='data', hex=bytes(CAPACITY).hex())])
    accepted = run([full, dict(op='stop')])
    assert accepted.returncode == 0, accepted.stderr.decode()
    count = struct.unpack('<I', accepted.stdout[:4])[0]
    flow = json.loads(accepted.stdout[4:4+count])['flow']
    assert flow['admitted'] == flow['host_pending'] == CAPACITY
    assert flow['native_free'] == 0
    overflow = run([full, dict(op='barrier', at=0, n=0, host=[dict(kind='data', hex='01')])])
    assert overflow.returncode != 0 and b'native ARQ capacity exceeded' in overflow.stderr
    events = run([dict(op='barrier', at=0, n=0, host=[dict(kind='data', hex='00')]*CAPACITY)])
    assert events.returncode != 0 and b'oversized station response' in events.stderr
    for n in (-4, 0, 2, 484, 2147483647):
        rejected = run([dict(op='pull', n=n)])
        assert rejected.returncode != 0 and b'invalid pull' in rejected.stderr
        assert not rejected.stdout
    limits = run([dict(op='limits'), dict(op='stop')])
    count = struct.unpack('<I', limits.stdout[:4])[0]
    assert json.loads(limits.stdout[4:4+count])['events'] == [f'CAPACITY {CAPACITY}']
