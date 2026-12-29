# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Synthetic spectrum facts, grouping and SNR2500/SNR3000 capacity regressions."""
import copy
import csv
import json
import math

import pytest

import synthetic_demand
from throughput_admission import binding, validate_admission


@pytest.fixture
def evidence(tmp_path):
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
                               native_round_demand=synthetic_demand.evidence(tmp_path),
                               tests=dict.fromkeys(('fastest_no_idle', 'partial_io', 'delayed_admission',
                                                    'stopped_retirement'), True)),
                   controls_mapping={'compression': 'OFF'})
    with synthetic_demand.registered():
        yield descriptor, receipt


def test_out_of_nominal_class_is_a_fact_not_an_exclusion(evidence):
    descriptor, receipt = evidence
    assert validate_admission(receipt, descriptor, 500, 'vara') == []
    receipt['bursts'][0]['rms'] = .24
    assert validate_admission(receipt, descriptor, 500, 'vara') == ['achieved active level outside admission']


@pytest.fixture
def peak_evidence(evidence, tmp_path):
    import numpy as np
    from throughput_admission import SCHEMA, produce
    from throughput_fixtures import retain, setting_calibration
    descriptor, legacy = evidence
    modes = legacy['modes'] + [dict(id='ack', kind='control', maximum_payload=0, rate_ceiling_bps=100)]
    calibration_dir = tmp_path/'calibration'
    calibration_dir.mkdir()
    tone = np.sin(2*np.pi*1500*np.arange(4800)/48000)
    data, control = .5*tone, np.repeat([.5, .1], 2400)*tone
    descriptor['calibration'] = setting_calibration(calibration_dir, 500,
        [('data', seed, data/2) for seed in range(4)] + [('ack', 0, control/2)], modes)
    gain = descriptor['calibration']['gain']
    fixtures = [retain(tmp_path, 'data', seed, 256, data,
                       native_complete_burst=True, gain=gain) for seed in range(4)]
    fixtures += [retain(tmp_path, 'ack', 0, 0, control, native_complete_burst=True, gain=gain)]
    manifest = dict(schema=SCHEMA, modes=modes, fixtures=fixtures, feeder=legacy['feeder'],
                    controls_mapping=legacy['controls_mapping'])
    return descriptor, produce(manifest, descriptor, 500)


def test_v2_records_rms_difference_without_gating_it(peak_evidence):
    from throughput_admission import LEGACY_SCHEMA
    descriptor, receipt = peak_evidence
    assert validate_admission(receipt, descriptor, 500) == []
    for burst in receipt['bursts']:
        assert abs(burst['level_db']) > .10
        assert burst['level_db'] == pytest.approx(20*math.log10(burst['rms']/.12))
        assert burst['peak_db'] == pytest.approx(0)
    legacy = copy.deepcopy(receipt)
    legacy['schema'] = LEGACY_SCHEMA
    legacy['binding'] = binding(descriptor, 500, legacy['modes'])
    assert validate_admission(legacy, descriptor, 500) == ['achieved active level outside admission']


@pytest.mark.parametrize('index', [0, -1])
@pytest.mark.parametrize('offset,passes', [(-40, True), (-.101, True), (-.099, True), (.099, True), (.101, False)])
def test_v2_only_setting_maximum_is_level_gated(peak_evidence, index, offset, passes):
    descriptor, receipt = peak_evidence
    receipt['bursts'][index].update(peak=.5*10**(offset/20), peak_db=offset, peak_shortfall_db=max(0, -offset))
    assert (validate_admission(receipt, descriptor, 500) == []) == passes


@pytest.mark.parametrize('offset,passes', [(-.101, False), (-.099, True), (.099, True), (.101, False)])
def test_v2_loudest_frame_must_reach_target(peak_evidence, offset, passes):
    descriptor, receipt = peak_evidence
    for burst in receipt['bursts']:
        burst.update(peak=.5*10**(offset/20), peak_db=offset, peak_shortfall_db=max(0, -offset))
    assert ('achieved PEP ceiling outside admission' not in validate_admission(receipt, descriptor, 500)) == passes


@pytest.mark.parametrize('field,value', [('peak', 1), ('clipping_count', 1), ('rms', 0),
                                        ('rms', float('nan')), ('width_hz', 0)])
def test_v2_controls_keep_capture_integrity_gates(peak_evidence, field, value):
    descriptor, receipt = peak_evidence
    receipt['bursts'][-1][field] = value
    assert validate_admission(receipt, descriptor, 500)


def test_v2_requires_recorded_control_offset(peak_evidence):
    descriptor, receipt = peak_evidence
    receipt['bursts'][-1]['level_db'] = 0
    assert 'missing or inconsistent recorded level offset' in validate_admission(receipt, descriptor, 500)


@pytest.mark.parametrize('mutation', ['frame_gain', 'unknown_reference', 'wrong_setting', 'changed_capture', 'missing_kind', 'peak_target', 'old_policy', 'symmetric_policy', 'missing_reference', 'duplicate_reference'])
def test_v2_rejects_unproved_setting_gain_or_classification(peak_evidence, mutation):
    from pathlib import Path
    from throughput_admission import SCHEMA
    descriptor, receipt = peak_evidence
    calibration = descriptor['calibration']
    if mutation == 'frame_gain':
        receipt['bursts'][-1]['gain'] = .6
    elif mutation == 'unknown_reference':
        calibration['references'][0]['mode'] = 'unknown'
    elif mutation == 'wrong_setting':
        calibration['setting_hz'] = 2000
    elif mutation == 'changed_capture':
        Path(calibration['references'][0]['capture']['path']).write_bytes(b'changed')
    elif mutation == 'peak_target':
        calibration['peak_target'] = .9
    elif mutation == 'old_policy':
        calibration['policy'] = 'fixed-setting-data-rms-012/1'
    elif mutation == 'symmetric_policy':
        calibration['policy'] = 'fixed-setting-peak-050/1'
    elif mutation == 'missing_reference':
        calibration['references'].pop()
    elif mutation == 'duplicate_reference':
        calibration['references'].append(calibration['references'][0])
    else:
        del receipt['modes'][-1]['kind']
    receipt['binding'] = binding(descriptor, 500, receipt['modes'], SCHEMA)
    assert validate_admission(receipt, descriptor, 500)


def test_legacy_receipt_and_hash_are_unchanged(evidence, tmp_path):
    import platform
    from channel_filters import filter_receipt
    from interop_kit import sha256
    from interop_sweep import digest
    descriptor, receipt = evidence
    receipt['binding'] = dict(endpoint_sha256=digest(descriptor), setting_hz=500, setting_identity='500',
                            source_build_sha256=digest(descriptor['source_receipt']),
                            adapter_sha256=digest(descriptor['worker']), platform=platform.platform(),
                            python=platform.python_version(), host_surface=descriptor['surface'],
                            enabled_modes_sha256=digest(receipt['modes']), gain_policy=descriptor['calibration'],
                            filter_policy=filter_receipt(), estimator='tx-admission/1')
    before = copy.deepcopy(receipt)
    path = tmp_path/'admitted-v1.json'
    path.write_text(json.dumps(receipt, sort_keys=True))
    file_hash, receipt_hash = sha256(path), digest(receipt)
    assert validate_admission(receipt, descriptor, 500) == []
    assert receipt == before
    assert digest(receipt) == receipt_hash
    assert sha256(path) == file_hash
    assert 'admission_contract' not in receipt['binding']


def test_schema_upgrade_cannot_reuse_legacy_binding(evidence):
    from throughput_admission import SCHEMA
    descriptor, receipt = evidence
    receipt['schema'] = SCHEMA
    assert 'stale admission binding' in validate_admission(receipt, descriptor, 500)


def test_every_host_refill_uses_high_reserve(evidence, tmp_path):
    descriptor, receipt = evidence
    receipt['feeder']['native_round_demand'] = synthetic_demand.evidence(tmp_path, 11500)
    assert validate_admission(receipt, descriptor, 500) == []
    receipt['feeder']['native_round_demand'] = synthetic_demand.evidence(tmp_path, 16384)
    assert validate_admission(receipt, descriptor, 500) == []
    receipt['feeder']['native_round_demand'] = synthetic_demand.evidence(tmp_path, 16385)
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
    assert shannon_capacity(500, 10, 3000) == pytest.approx(500*math.log2(61))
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
    facts = spectrum_reference(cell)
    assert facts['shannon_status'] == 'awgn-reference' and facts['snr_reference_hz'] == 3000
    assert facts['shannon_capacity_bps'] == pytest.approx(1498*math.log2(1+3000/1498*10))
    cell['reverse_channel']['snr_reference_hz'] = 2000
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
                resolved=dict(directions=['A->B'], endpoints=[descriptor, descriptor], native_controls=dict(compression='OFF'),
                              throughput_admissions=[receipt, receipt]))
    assert comparison_group(cell)[1] == ['raw signal-band guard does not cover measured occupied band']
    cell['reverse_channel']['signal_band_hz'] = measured_signal_guard(cell['reverse_channel'], [receipt, receipt])
    assert comparison_group(cell)[1] == []
    receipt['bursts'].pop()
    assert 'incomplete mode coverage: data' in comparison_group(cell)[1]
    receipt['binding']['setting_hz'] = 2300
    assert 'stale admission binding' in comparison_group(cell)[1]


def make_plan(monkeypatch, evidence, snr_reference_hz=2500):
    import sweep_backends
    from throughput_plan import build_plans
    descriptor, receipt = evidence
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *a, **k: copy.deepcopy(descriptor))
    selection = [dict(protocol=p, stations=[p], pairs=[[p, p]], bandwidths_hz=[500])
                 for p in ('vara', 'ardop1')]
    return build_plans('characterize-hf/1', selection, disk_budget=70000000000,
                      root_seed='0'*32, smoke=True, smoke_cells=6, snr_reference_hz=snr_reference_hz,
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


@pytest.mark.parametrize('reference', (2500, 3000))
def test_report_exports_bandwidth_and_capacity_beside_goodput(monkeypatch, evidence, tmp_path, reference):
    from throughput_report import export
    rows = []
    for plan in make_plan(monkeypatch, evidence, reference)['plans']:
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
        if row['snr_db'] is None:
            assert row['shannon_capacity_bps'] is None
            assert row['shannon_status'] == 'noise-free-unbounded'
        else:
            assert row['snr_reference_hz'] == reference
            assert row['shannon_capacity_bps'] == pytest.approx(1498*math.log2(1+reference/1498*10))
            assert row['shannon_status'] == 'awgn-reference'
    saved = json.loads((tmp_path/'throughput.json').read_text())
    assert saved == json.loads(json.dumps(report))
    csv_rows = list(csv.DictReader((tmp_path/'throughput.csv').open()))
    assert all(float(r['occupied_bandwidth_hz']) == 1498 for r in csv_rows)
    summary = (tmp_path/'summary.txt').read_text()
    assert 'Shannon' in summary
    assert f'SNR{reference}=10.0' in summary and f'SNR{5500-reference}=10' not in summary
    assert all(json.loads(line)['spectrum']['occupied_bandwidth_hz'] == 1498
               for line in (tmp_path/'observations.jsonl').read_text().splitlines())


def test_peak_report_records_per_frame_rms_differences(monkeypatch, peak_evidence, tmp_path):
    import throughput_report
    from throughput_admission import LEVEL_POLICY
    monkeypatch.setattr(throughput_report, 'plots', lambda *a, **k: None)
    peak_evidence[1]['bursts'][-1].update(peak=.05, peak_db=-20., peak_shortfall_db=20.)
    rows = [dict(condition=cell, valid_protocol_observation=True, cleanup_status='ok',
                 infrastructure_status='ok', useful_bits=1200, transfers=[])
            for plan in make_plan(monkeypatch, peak_evidence)['plans'] for cell in plan['cells']]
    report = throughput_report.export(tmp_path, rows)
    saved = json.loads((tmp_path/'throughput.json').read_text())
    assert saved == json.loads(json.dumps(report))
    for row in saved['table']:
        assert all(p['policy'] == LEVEL_POLICY for p in row['condition']['calibration_policy'])
        for endpoint in row['endpoint_fixture_levels']:
            assert len(endpoint) == 5
            for frame in endpoint:
                assert frame['rms_offset_db'] == pytest.approx(20*math.log10(frame['rms']/.12))
                assert abs(frame['rms_offset_db']) > .10
                assert frame['peak_shortfall_db'] == pytest.approx(20 if frame['mode'] == 'ack' else 0)
    for row in csv.DictReader((tmp_path/'throughput.csv').open()):
        assert all(endpoint[-1]['peak_shortfall_db'] == 20 for endpoint in json.loads(row['endpoint_fixture_levels']))


def test_peak_and_legacy_report_contracts_are_separate(monkeypatch, peak_evidence, evidence):
    from throughput_report import contract, contract_mismatches, level_facts
    legacy = contract(make_plan(monkeypatch, evidence)['plans'][0]['cells'][0])
    peak = contract(make_plan(monkeypatch, peak_evidence)['plans'][0]['cells'][0])
    assert legacy['calibration_policy'] == 'active-rms-0.12-within-0.10dB/1'
    assert any(k.startswith('calibration_policy') for k in contract_mismatches(legacy, peak))
    assert level_facts([evidence[1], evidence[1]]) == {}


def test_peer_free_measured_width_up_to_1200_hz_is_the_1200_class():
    from throughput_admission import occupied_class
    # ARDOP's 1000 Hz setting with a 1098 Hz burst plus the 2 Hz margin.
    assert occupied_class('ardop1', 1000, {'occupied_bandwidth_with_margin_hz': 1100}) == 1200
    assert occupied_class('ardop1', 1000, {'occupied_bandwidth_with_margin_hz': 1201}) == 3000
