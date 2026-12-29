# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Shared queue limits and native round demand are harness obligations."""
import copy

import pytest


def test_shared_limits_and_first_host_stage_fill():
    from throughput_workload import CHUNK, HIGH, LOW, Feeder, Payload
    from throughput_plan import profile
    assert (CHUNK, HIGH, LOW) == (256, 16384, 8192), 'shared queue limits differ'
    for name in ('full', 'characterize', 'smoke'):
        p = profile(name)
        assert (p['chunk_bytes'], p['high_watermark'], p['low_watermark_reference']) == (CHUNK, HIGH, LOW)
    class Endpoint:
        pending = 0
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending, native_arq=0,
                        native_free=HIGH-self.pending, admitted=self.pending)
        def offer(self, blob, offset, at):
            self.pending += len(blob)
            return dict(accepted=len(blob), host_ack_sample=at, admission_sample=at)
    endpoint = Endpoint()
    feeder = Feeder(Payload('A', 1048576), endpoint, lambda e: None, native_bound=65536)
    feeder.stage(0, deadline=48000)
    assert endpoint.pending == HIGH  # Increasing the bound alone leaves half empty.
    assert feeder.receipt()['high_watermark'] == HIGH
    assert feeder.receipt()['low_watermark_reference'] == LOW


@pytest.mark.parametrize('gap', [1, 256, 4884, 7936])
def test_every_host_stage_tops_up_above_historical_low(gap):
    from throughput_workload import HIGH, LOW, Feeder, Payload
    class Endpoint:
        pending = 0
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending, native_arq=0,
                        native_free=HIGH-self.pending, admitted=HIGH)
        def offer(self, blob, offset, at):
            self.pending += len(blob)
            return dict(accepted=len(blob), host_ack_sample=at, admission_sample=at)
    endpoint = Endpoint()
    feeder = Feeder(Payload('A', 1048576), endpoint, lambda e: None, native_bound=65536)
    feeder.stage(0, deadline=48000)
    residual = HIGH-gap
    endpoint.pending = residual
    offered = feeder.offered
    feeder.stage(480, deadline=48000)
    assert feeder.offered == offered + HIGH-residual, 'HOST stage did not top up'
    assert endpoint.pending == HIGH


@pytest.mark.parametrize('maximum', [0, -1, True, 1.5, None])
def test_invalid_native_demand_stays_unknown(maximum):
    from throughput_demand import facts
    receipt = dict(feeder=dict(native_round_demand=dict(maximum_bytes=maximum)))
    assert facts([receipt, receipt])['endpoint_native_round_demand_bytes'] == [None, None]


def test_demand_limit_is_generic_and_never_a_protocol_failure(monkeypatch, tmp_path):
    import throughput_runner as runner
    from throughput_plan import build_plans
    import sweep_backends
    descriptor = dict(status='ready', reason=None, surface='native-host-parser', bandwidths_hz=[500],
                      source_receipt={}, calibration={}, worker=dict(kind='synthetic', clock_contract='staged-sample/1'))
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *a, **k: copy.deepcopy(descriptor))
    plans = build_plans('characterize-hf/1', [dict(protocol=p, stations=['fixture'],
                        pairs=[['fixture', 'fixture']], bandwidths_hz=[500]) for p in ('vara', 'ardop1')],
                        disk_budget=70000000000, root_seed='0'*32, smoke=True, smoke_cells=1)
    cell = plans['plans'][0]['cells'][0]
    cell['resolved']['throughput_admissions'] = [dict(feeder=dict(native_round_demand=dict(maximum_bytes=16385)))]*2
    monkeypatch.setattr(runner, 'endpoint_class', lambda d: pytest.fail('must reject before launching native code'))
    row = runner.observe(cell, tmp_path, 'fixture')
    assert row['infrastructure_status'] == 'harness-defect'
    assert row['reason_code'] == 'host-queue-demand-exceeded'
    assert not row['valid_protocol_observation']
    assert row['native_round_demand']['endpoint_native_round_demand_bytes'] == [16385, 16385]


def test_demand_evidence_is_required_and_capture_is_checked(tmp_path):
    from interop_kit import sha256
    from throughput_demand import validate, defect
    path = tmp_path/'rounds.jsonl'
    path.write_text('{"consumed":11500}\n')
    receipt = dict(feeder=dict(native_round_demand=dict(maximum_bytes=11500,
        coverage='all-enabled-native-rounds/1', capture=dict(path=str(path), sha256=sha256(path)))))
    # A hashed capture with the right coverage string proves nothing without a kit's validator.
    assert validate(receipt) == ['no native round demand validator for this endpoint']
    assert defect([receipt, receipt])[0] == 'native-round-demand-unverified'
    assert defect([None, None])[0] == 'native-round-demand-unverified'
    path.write_text('changed\n')
    assert 'native round demand capture hash differs' in validate(receipt)
    path.unlink()
    assert 'missing native round demand capture' in validate(receipt)


def test_deferred_batch_fills_shared_limit_without_early_admission():
    from throughput_workload import HIGH, Feeder, Payload
    class Endpoint:
        pending = reserved = admitted = retained = 0
        offsets = []
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending+self.reserved,
                        host_reserved=self.reserved, native_arq=self.retained,
                        native_free=65536-self.pending-self.reserved-self.retained,
                        admitted=self.admitted)
        def offer(self, blob, offset, at):
            self.offsets.append((offset, blob))
            self.reserved += len(blob)
            return dict(accepted=0, queued=True, host_ack_sample=at, admission_sample=None)
        def settle_offer(self, at):
            count = self.reserved
            self.admitted += count; self.pending += count; self.reserved = 0
            return dict(accepted=count, admission_sample=at)
    endpoint = Endpoint(); events = []; payload = Payload('A', 1048576)
    feeder = Feeder(payload, endpoint, events.append, native_bound=65536)
    feeder.stage(0, deadline=48000)
    assert endpoint.reserved == HIGH, 'combined HOST did not top up'
    assert feeder.offered == 0
    assert not any(e['event'] == 'NATIVE-ADMISSION' for e in events)
    with pytest.raises(ValueError, match='not settled'):
        feeder.stage(480, deadline=48000)
    feeder.settle(0)
    endpoint.pending -= 7936; endpoint.retained += 7936
    feeder.stage(480, deadline=48000)
    assert endpoint.pending+endpoint.reserved == HIGH
    assert feeder.offered == HIGH  # Second HOST batch is still unadmitted.
    feeder.settle(480)
    assert feeder.offered == HIGH+7936
    assert b''.join(blob for _, blob in endpoint.offsets) == payload.read(0, feeder.offered)
    assert [offset for offset, _ in endpoint.offsets] == list(range(0, feeder.offered, 256))
    assert sum(e['bytes'] for e in events if e['event'] == 'NATIVE-ADMISSION') == feeder.offered


@pytest.mark.parametrize('count, stamp', [(255, 0), (256, 480)])
def test_partial_or_late_deferred_settlement_never_receives_credit(count, stamp):
    from throughput_workload import Feeder, Payload
    class Endpoint:
        reserved = 0
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.reserved, host_reserved=self.reserved,
                        native_arq=0, native_free=65536-self.reserved, admitted=0)
        def offer(self, blob, offset, at):
            self.reserved += len(blob)
            return dict(accepted=0, queued=True, host_ack_sample=at, admission_sample=None)
        def settle_offer(self, at):
            return dict(accepted=count, admission_sample=stamp)
    events = []
    feeder = Feeder(Payload('A', 256), Endpoint(), events.append, native_bound=65536)
    feeder.stage(0, deadline=48000)
    with pytest.raises(ValueError, match='differs from queued offers'):
        feeder.settle(0)
    assert feeder.offered == 0 and feeder.queued_bytes == 256
    assert not any(e['event'] == 'NATIVE-ADMISSION' for e in events)
