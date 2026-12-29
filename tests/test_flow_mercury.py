# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Round reservation evidence is distinct from a throughput qualification."""
from pathlib import Path

import pytest


def test_mercury_has_native_round_demand_probe():
    root = Path(__file__).resolve().parents[1]
    assert (root/'mercury/round_demand.c').is_file(), 'Mercury native round-demand probe missing'


INVENTORY = dict(levels=7, pieces=[23, 24], floors={'500': [103], '2300': [100, 103], '2750': [100, 103]})


def rows():
    from mercury.round_demand import cases
    return [dict(bandwidth=bw, floor=floor, piece=piece, level=level, mode=floor if level == 0 else level,
                 loss_percent=loss, available=available, requested_frames=9, frames=9,
                 consumed=min(available, 11500), retained=min(available, 11500),
                 reads=(min(available, 11500)+2299)//2300, largest_read=2300)
            for bw, floor, piece, level, loss, available in sorted(cases(INVENTORY))]


def assess(data):
    from mercury import round_demand
    return round_demand.assess(dict(inventory=INVENTORY), data)


def test_lower_consumption_alone_does_not_prove_shortened_round():
    evidence = assess(rows())
    assert evidence['status'] == 'high-limit-covers-native-rounds'
    assert evidence['throughput_qualified'] is False


def test_below_high_diagnostic_does_not_gate_every_host_refill():
    data = rows()
    row = next(r for r in data if r['bandwidth'] == 2300 and r['level'] == 6
               and r['piece'] == 24 and r['loss_percent'] == 0 and r['available'] == 8448)
    row.update(frames=8, consumed=8448, retained=8448, reads=4, largest_read=2300)
    result = assess(data)
    assert result['status'] == 'high-limit-covers-native-rounds'
    assert result['reason_code'] is None
    assert len(result['shortened_rounds']) == 1
    assert result['throughput_qualified'] is False


def test_demand_evidence_must_be_complete_unique_and_consistent():
    data = rows()
    for invalid in (data[:-1], data + [data[0]], data[1:] + [data[1]]):
        with pytest.raises(ValueError, match='inventory'):
            assess(invalid)
    data[0]['consumed'] = data[0]['available'] + 1
    with pytest.raises(ValueError, match='accounting'):
        assess(data)


def test_requested_round_must_be_identical_across_host_bounds():
    data = rows()
    data[0]['requested_frames'] = 10
    with pytest.raises(ValueError, match='requested round'):
        assess(data)


def test_sample_owner_counts_native_bus_and_carousel():
    from mercury.sample_owner import Owner
    assert 'flow' in Owner.__dict__, 'Mercury sample flow observer missing'
    from mercury.flow import Accounting
    a = Accounting()
    def observation(ring, retained, submitted, admitted, framed, reserved=0):
        return a.observe([ring, 65536-ring, retained, submitted, admitted, framed,
                          0, 65536, 100000, 32768, 256], sample=480, reserved=reserved)
    # A bus acceptance is still a host reservation, not a native ring admission.
    first = observation(0, 0, 256, 0, 0, 256)
    assert first['host_pending'] == first['host_reserved'] == 512
    assert first['admitted'] == first['retired'] == 0
    landed = observation(256, 0, 256, 256, 0)
    assert landed['host_pending'] == 256 and landed['host_reserved'] == 0
    framed = observation(0, 256, 256, 256, 256)
    assert framed['host_pending'] == 0 and framed['native_arq'] == 256
    # Stopped/retried blocks remain in car_tx_inflight until native retirement.
    assert observation(0, 256, 256, 256, 256) == framed
    retired = observation(0, 0, 256, 256, 256)
    assert retired['retired'] == 256
    with pytest.raises(ValueError, match='backwards'):
        observation(0, 256, 256, 256, 256)


def test_sample_flow_rejects_overflow_and_native_write_failure():
    from mercury.flow import Accounting
    a = Accounting()
    values = [16000, 49536, 0, 16000, 16000, 0, 0, 65536, 100000, 32768, 256]
    with pytest.raises(ValueError, match='shared limit'):
        a.observe(values, sample=0, reserved=385)
    values[6] = 1
    with pytest.raises(ValueError, match='write failed'):
        a.observe(values, sample=0)


def test_round_shortening_at_high_remains_a_harness_defect():
    from throughput_workload import HIGH
    data = rows()
    next(r for r in data if r['available'] == HIGH)['frames'] = 8
    result = assess(data)
    assert result['status'] == 'harness-defect'
    assert result['reason_code'] == 'host-queue-round-shortened'
