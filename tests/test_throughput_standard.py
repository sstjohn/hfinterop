# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Acceptance-standard measures from synthetic signals of known SNR and bandwidth."""
import json
import math

import numpy as np
import pytest

import interop_sweep as sweep
import throughput_plan as planning
from throughput_standard import noise_band, received_snr, transmit_bandwidth, transmit_bandwidths


@pytest.fixture
def synthetic(monkeypatch):
    import sweep_backends
    monkeypatch.setattr(sweep, 'harness_identity', lambda: {'fixture': 'fixed provenance'})
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, station, surface, receipt=None:
        dict(status='ready', reason=None, surface='native-host-parser', bandwidths_hz=[500, 2400],
             source_receipt={'fixture': station}, calibration=None,
             worker={'clock_contract': 'staged-sample/1', 'kind': 'synthetic'}))


def band_noise(lo, hi, seconds=6, seed=1):
    rng = np.random.default_rng(seed)
    n = 48000*seconds
    spectrum = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1/48000)
    spectrum[(f < lo) | (f > hi)] = 0
    x = np.fft.irfft(spectrum, n)
    return .1*x/np.sqrt(np.mean(x*x))


def write(path, *parts):
    np.concatenate(parts).astype('<f8').tofile(path)
    return path


@pytest.mark.parametrize('lo,hi,within', [(300, 2700, True), (300, 3000, False), (1000, 3200, True)])
def test_transmit_bandwidth_cuts_half_a_percent_from_each_side_of_a_flat_band(tmp_path, lo, hi, within):
    silence = np.zeros(48000)
    result = transmit_bandwidth(write(tmp_path/'tx-a.f64le', silence, band_noise(lo, hi), silence))
    assert result['status'] == 'measured' and result['bursts'] == 1
    widest = result['widest']
    assert widest['width_hz'] == pytest.approx(.99*(hi-lo), abs=15)
    assert lo <= widest['lower_hz'] < widest['upper_hz'] <= hi+1
    assert result['within_ceiling'] is within and result['ceiling_hz'] == 2400


def test_transmit_bandwidth_takes_the_widest_burst_and_flags_unmeasurable_audio(tmp_path):
    gap = np.zeros(4800)
    result = transmit_bandwidth(write(tmp_path/'two.f64le', band_noise(500, 1000, 3), gap, band_noise(300, 3000, 3, 2)))
    assert result['bursts'] == 2 and result['widest']['width_hz'] == pytest.approx(.99*2700, abs=15)
    silent = transmit_bandwidth(write(tmp_path/'silent.f64le', np.zeros(100000)))
    assert silent['status'] == 'silent' and silent['within_ceiling'] is None
    assert transmit_bandwidth(tmp_path/'absent.f64le')['status'] == 'missing-audio'
    assert transmit_bandwidth(write(tmp_path/'bad.f64le', gap, [np.nan]))['status'] == 'nonfinite-audio'
    (tmp_path/'partial.f64le').write_bytes(b'\0'*7)
    assert transmit_bandwidth(tmp_path/'partial.f64le')['status'] == 'missing-audio'


def test_transmit_bandwidths_read_each_sender(tmp_path):
    write(tmp_path/'tx-a.f64le', band_noise(500, 1000))
    write(tmp_path/'tx-b.f64le', band_noise(300, 3100))
    result = transmit_bandwidths(tmp_path)
    assert result['A']['within_ceiling'] is True and result['B']['within_ceiling'] is False


def test_runner_streams_feed_the_bandwidth_record(monkeypatch, tmp_path):
    from throughput_checks import test_peer_free_runner_observation_deadline as observe
    observe(monkeypatch, tmp_path, 'immediate', 'orderly', 'A->B', 'A')
    assert {side: v['status'] for side, v in transmit_bandwidths(tmp_path).items()} == {'A': 'silent', 'B': 'silent'}


def test_named_plan_reference_marks_only_stochastic_conditions(synthetic):
    selections = [dict(protocol=p, stations=[k], pairs=[[k, k]], bandwidths_hz=[500]) for p, k in [('vara', 'v'), ('ardop1', 'a')]]
    plain, wide = (planning.build_plans('characterize-hf/1', selections, disk_budget=10**15, root_seed='0'*32,
                                        smoke=True, snr_reference_hz=r) for r in (2500, 3000))
    assert sweep.canonical(plain) == sweep.canonical(planning.build_plans(
        'characterize-hf/1', selections, disk_budget=10**15, root_seed='0'*32, smoke=True))
    cells = [c for p in wide['plans'] for c in p['cells']]
    assert {c['channel']['snr_reference_hz'] for c in cells if c['channel']['noise_enabled']} == {3000}
    assert {c['channel']['snr_reference_hz'] for c in cells if not c['channel']['noise_enabled']} == {2500}
    for reference in (2000, 3000., True):
        with pytest.raises(ValueError):
            planning.build_plans('characterize-hf/1', selections, disk_budget=10**15, root_seed='0'*32, smoke=True,
                                 snr_reference_hz=reference)


def run_channel(rms=.12, snr=10., reference=3000, noise=True, tone=True):
    from interop_channel import Channel, ChannelSpec
    spec = ChannelSpec(model='awgn/1', root_seed_hex='0'*32, realization_group='standard', snr_db=snr,
                       snr_reference_hz=reference, noise_enabled=noise, horizon_samples=48000*8)
    channel = Channel(spec)
    t = np.arange(48000*8)/48000
    x = rms*np.sqrt(2)*np.sin(2*np.pi*1500*t) if tone else np.zeros(len(t))
    x[(t % 3) >= 2] = 0
    noise_record = []
    for start in range(0, len(x), 480):
        channel.process(x[start:start+480])
        noise_record.append(channel.last_noise)
    return channel.receipt(), np.concatenate(noise_record)


def test_received_snr_matches_the_set_point_and_excludes_low_band_noise():
    receipt, noise = run_channel()
    r = received_snr(receipt)
    assert r['status'] == 'measured' and r['within_tolerance']
    assert r['set_snr_db'] == 10 and r['set_band_snr_db'] == pytest.approx(10, abs=.01)
    assert abs(r['difference_db']) < .15
    spectrum = abs(np.fft.rfft(noise))**2*2/len(noise)**2
    f = np.fft.rfftfreq(len(noise), 1/48000)
    assert r['noise_power'] == pytest.approx(spectrum[(f >= 300) & (f <= 3300)].sum(), rel=.03)
    levels = receipt['levels']
    full = 10*math.log10(r['signal_power']/(levels['noise']['energy']/levels['noise']['count']))
    assert r['measured_snr_db']-full == pytest.approx(-10*math.log10(noise_band()[1]), abs=1e-9)
    assert -10*math.log10(noise_band()[1]) > .4
    # A sine's peak-to-average ratio is 3.01 dB, so its peak reference equals its mean.
    assert r['transmit_papr_db'] == pytest.approx(10*math.log10(2), abs=1e-4)
    assert r['peak_referenced_snr_db'] == pytest.approx(r['measured_snr_db'], abs=1e-4)


def test_received_snr_converts_the_reference_and_flags_the_level():
    r = received_snr(run_channel(reference=2500)[0])
    assert r['set_band_snr_db'] == pytest.approx(10-.792, abs=.01)
    assert r['measured_snr_db'] == pytest.approx(r['set_band_snr_db'], abs=.15) and r['within_tolerance']
    low = received_snr(run_channel(rms=.06)[0])
    assert low['difference_db'] == pytest.approx(-6.02, abs=.15) and low['within_tolerance'] is False


def test_received_snr_statuses():
    clean = received_snr(run_channel(noise=False)[0])
    assert clean['status'] == 'noise-free' and clean['measured_snr_db'] is None and clean['within_tolerance'] is None
    silent = received_snr(run_channel(tone=False)[0])
    assert silent['status'] == 'no-signal' and silent['set_snr_db'] == 10 and silent['measured_snr_db'] is None
    json.dumps(silent, allow_nan=False)
