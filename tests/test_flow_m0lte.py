# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from test_flow_xaranext import check_capability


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
