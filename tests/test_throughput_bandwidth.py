# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Synthetic spectrum facts, grouping and SNR2500 capacity regressions."""
import copy
import csv
import json
import math

import pytest

from throughput_admission import binding, validate_admission


@pytest.fixture
def evidence(tmp_path):
    from interop_kit import sha256
    capture = tmp_path/'synthetic-round.json'
    capture.write_text('{"synthetic_round_bytes":256}\n')
    descriptor = dict(status='ready', reason=None, surface='native-host-parser',
                      bandwidths_hz=[500], source_receipt={}, calibration={},
                      worker={'kind': 'synthetic', 'clock_contract': 'staged-sample/1'})
    modes = [dict(id='data', kind='data', maximum_payload=256, rate_ceiling_bps=100)]
    burst = dict(mode='data', payload_bytes=256, estimator='tx-admission/1',
                 guard_samples=480, window='rectangular', detrend=False,
                 fft_length=65536, samples=4800, width_hz=1498., lower_hz=751.,
                 upper_hz=2249., active_samples=4800, peak=.2, clipping_count=0,
                 rms=.12, fixture_sha256='a'*64)
    receipt = dict(schema='hfinterop.tx-admission/1', binding=binding(descriptor, 500, modes),
                   modes=modes, bursts=[burst | dict(fixture_seed=i) for i in range(4)],
                   feeder=dict(policy='saturation-feeder/2', semantics='aggregate-host-pending-excludes-arq/1',
                               host_capacity=16384, native_storage_bound=65536, encoded_storage_bound=8192,
                               fixed_copy_bound=4, rate_ceiling_bps=100, largest_burst_bytes=256,
                               native_round_demand=dict(maximum_bytes=256, coverage='all-enabled-native-rounds/1',
                                                        capture=dict(path=str(capture), sha256=sha256(capture))),
                               tests=dict.fromkeys(('fastest_no_idle', 'partial_io', 'delayed_admission',
                                                    'stopped_retirement'), True)),
                   controls_mapping={'compression': 'OFF'})
    return descriptor, receipt


def test_out_of_nominal_class_is_a_fact_not_an_exclusion(evidence):
    descriptor, receipt = evidence
    assert validate_admission(receipt, descriptor, 500, 'vara') == []
    receipt['bursts'][0]['rms'] = .24
    assert validate_admission(receipt, descriptor, 500, 'vara') == ['achieved active level outside admission']


def test_every_host_refill_uses_high_reserve(evidence):
    descriptor, receipt = evidence
    receipt['feeder']['native_round_demand']['maximum_bytes'] = 11500
    assert validate_admission(receipt, descriptor, 500) == []
    receipt['feeder']['native_round_demand']['maximum_bytes'] = 16384
    assert validate_admission(receipt, descriptor, 500) == []
    receipt['feeder']['native_round_demand']['maximum_bytes'] = 16385
    assert validate_admission(receipt, descriptor, 500) == [
        'host high limit does not cover maximum native round', 'host-queue-demand-exceeded']


@pytest.mark.parametrize('width', [float('nan'), float('inf'), -1, 0])
def test_invalid_spectrum_remains_blocked(evidence, width):
    descriptor, receipt = evidence
    receipt['bursts'][0]['width_hz'] = width
    assert 'invalid occupied bandwidth measurement' in validate_admission(receipt, descriptor, 500, 'vara')


def test_measurement_maximum_preserves_sound_groups_and_has_no_top_class(evidence):
    from throughput_admission import occupied_bandwidth, occupied_class
    _, receipt = evidence
    facts = occupied_bandwidth([receipt, receipt])
    assert facts['occupied_bandwidth_hz'] == 1498
    assert facts['occupied_bandwidth_with_margin_hz'] == 1500
    assert facts['endpoint_occupied_bandwidth_hz'] == [1498, 1498]
    assert occupied_class('vara', 500, facts) == 3000
    assert occupied_class('vara', 2750, facts) == 3000
    narrow = facts | dict(occupied_bandwidth_with_margin_hz=400)
    assert occupied_class('vara', 500, narrow) == 500
    assert occupied_class('vara', 2750, narrow) == 3000
    assert occupied_class('new-protocol/1', 500, narrow) == 500
    assert occupied_class('vara', 500, facts | dict(occupied_bandwidth_with_margin_hz=4002)) == 4002
    receipt['bursts'][0]['width_hz'] = 700
    assert occupied_bandwidth([receipt, receipt])['occupied_bandwidth_hz'] == 1498
    assert occupied_bandwidth([receipt, None])['occupied_bandwidth_hz'] is None


def test_shannon_uses_measured_width_and_fixed_reference():
    from throughput_metrics import shannon_capacity
    assert shannon_capacity(500, 0) == pytest.approx(500*math.log2(6))
    assert shannon_capacity(2500, 10) == pytest.approx(2500*math.log2(11))
    assert shannon_capacity(500, 10) == pytest.approx(500*math.log2(51))
    assert shannon_capacity(500, None) is None
    assert shannon_capacity(None, 10) is None
    for bad in (0, -1, float('inf'), float('nan')):
        with pytest.raises(ValueError): shannon_capacity(bad, 10)


def test_reference_tracks_bulk_direction_and_unknown_evidence(evidence):
    from throughput_metrics import spectrum_reference
    _, receipt = evidence
    cell = dict(channel=dict(snr_db=0, noise_enabled=True, snr_reference_hz=2500),
                reverse_channel=dict(snr_db=10, noise_enabled=True, snr_reference_hz=2500),
                resolved=dict(directions=['B->A'], throughput_admissions=[receipt, receipt]))
    facts = spectrum_reference(cell)
    assert facts['shannon_snr_db'] == 10
    assert facts['shannon_capacity_bps'] == pytest.approx(1498*math.log2(1+2500/1498*10))
    cell['reverse_channel']['snr_reference_hz'] = 3000
    assert spectrum_reference(cell)['shannon_status'] == 'unsupported-snr-reference'
    assert spectrum_reference(cell)['shannon_capacity_bps'] is None
    cell['reverse_channel']['snr_reference_hz'] = 2500
    cell['resolved']['throughput_admissions'][0] = None
    assert spectrum_reference(cell)['shannon_status'] == 'missing-bandwidth-evidence'
    assert spectrum_reference(cell)['shannon_capacity_bps'] is None


def test_receipt_coverage_binding_and_guard_checks_remain(evidence):
    from throughput_admission import comparison_group, measured_signal_guard
    descriptor, receipt = evidence
    cell = dict(protocol='vara', bandwidth_hz=500, caller='A', self_control=True,
                channel=dict(signal_band_hz=[750, 2250]),
                reverse_channel=dict(signal_band_hz=[1250, 1750]),
                resolved=dict(directions=['A->B'], endpoints=[descriptor, descriptor],
                              throughput_admissions=[receipt, receipt]))
    assert comparison_group(cell)[1] == ['raw signal-band guard does not cover measured occupied band']
    cell['reverse_channel']['signal_band_hz'] = measured_signal_guard(cell['reverse_channel'], [receipt, receipt])
    assert comparison_group(cell)[1] == []
    receipt['bursts'].pop()
    assert 'incomplete mode coverage: data' in comparison_group(cell)[1]
    receipt['binding']['setting_hz'] = 2300
    assert 'stale admission binding' in comparison_group(cell)[1]


def make_plan(monkeypatch, evidence):
    import sweep_backends
    from throughput_plan import build_plans
    descriptor, receipt = evidence
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *a, **k: copy.deepcopy(descriptor))
    selection = [dict(protocol=p, stations=[p], pairs=[[p, p]], bandwidths_hz=[500])
                 for p in ('vara', 'ardop1')]
    return build_plans('characterize-hf/1', selection, disk_budget=70000000000,
                      root_seed='0'*32, smoke=True, smoke_cells=6,
                      admissions={f'{p}:{p}:500': receipt for p in ('vara', 'ardop1')})


def test_plan_expands_signal_guard_from_evidence_without_class_exclusion(monkeypatch, evidence):
    from interop_sweep import verify_plan
    plans = make_plan(monkeypatch, evidence)
    assert plans['blocked_reasons'] == []
    for plan in plans['plans']:
        verify_plan(plan)
        for cell in plan['cells']:
            assert cell['bandwidth_hz'] == 500
            assert cell['channel']['signal_band_hz'] == [750., 2250.]
            assert cell['resolved']['comparison']['group']['occupied_class_hz'] == 3000
            assert cell['resolved']['spectrum']['occupied_bandwidth_hz'] == 1498


def test_report_exports_bandwidth_and_capacity_beside_goodput(monkeypatch, evidence, tmp_path):
    from throughput_report import export
    rows = []
    for plan in make_plan(monkeypatch, evidence)['plans']:
        for cell in plan['cells']:
            rows.append(dict(condition=cell, valid_protocol_observation=True, coverage='exercised',
                             connected=True, connection_attempted=True, cleanup_status='ok',
                             infrastructure_status='ok', termination='administrative-deadline',
                             protocol_outcome='administrative-deadline', observation_samples=5760000,
                             useful_bits=1200, transfers=[]))
    report = export(tmp_path, rows)
    for row in report['table']:
        assert row['occupied_bandwidth_hz'] == 1498
        assert row['occupied_class_hz'] == 3000
        assert row['budget_goodput_bps'] == 10
        assert row['endpoint_native_round_demand_bytes'] == [256, 256]
        assert row['shared_host_high_watermark'] == 16384
        assert row['snr_reference_hz'] == 2500
        if row['snr_db'] is None:
            assert row['shannon_capacity_bps'] is None
            assert row['shannon_status'] == 'noise-free-unbounded'
        else:
            assert row['shannon_capacity_bps'] == pytest.approx(1498*math.log2(1+2500/1498*10))
            assert row['shannon_status'] == 'awgn-reference'
    saved = json.loads((tmp_path/'throughput.json').read_text())
    assert saved == json.loads(json.dumps(report))
    csv_rows = list(csv.DictReader((tmp_path/'throughput.csv').open()))
    assert all(float(r['occupied_bandwidth_hz']) == 1498 for r in csv_rows)
    assert 'Shannon' in (tmp_path/'summary.txt').read_text()
    assert all(json.loads(line)['spectrum']['occupied_bandwidth_hz'] == 1498
               for line in (tmp_path/'observations.jsonl').read_text().splitlines())
