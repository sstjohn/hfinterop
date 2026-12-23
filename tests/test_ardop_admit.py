# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Feasibility measurements cannot silently normalize or omit the FIR tail."""
import numpy as np
import pytest

from ardop.audio import Convert, COEFFICIENTS
from ardop_admit import bus
from interop_kit import sha256
from throughput_admission import burst_measurement
from throughput_fixtures import level_errors, retain


@pytest.mark.parametrize('length', [1, 119, 120, 121, 24000])
def test_bus_matches_worker_pull_blocks_and_retains_tail(length):
    native = np.random.default_rng(0).uniform(-.2, .2, length)
    gain = .7
    actual = bus(native, gain)
    converter = Convert()
    padded = np.pad(native, (0, (len(COEFFICIENTS)-1+3)//4))
    expected = np.concatenate([converter.up(padded[i:i+120]*gain)
                               for i in range(0, len(padded), 120)])
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-16)
    assert np.any(actual[4*length:] != 0)
    assert burst_measurement(actual)['level_db'] == pytest.approx(
        burst_measurement(expected)['level_db'], abs=1e-12)


def test_failed_level_is_retained_without_normalization(tmp_path):
    samples = np.full(1024, .12*10**(-1.2/20))
    row = retain(tmp_path, '0x23', 0, 0, samples, native_complete_burst=True)
    assert level_errors([row], [dict(id='0x23', kind='data')])
    assert row['level_db'] == pytest.approx(-1.2)
    assert row['sha256'] == sha256(row['path'])
    assert row['bytes'] == 8*len(samples)
    np.testing.assert_array_equal(np.fromfile(row['path'], '<f8'), samples)
    with pytest.raises(FileExistsError):
        retain(tmp_path, '0x23', 0, 0, samples, native_complete_burst=True)


@pytest.mark.parametrize('samples', [[], [0.], [float('nan')], [1.], [-1.]])
def test_invalid_burst_is_not_retained(tmp_path, samples):
    with pytest.raises(ValueError):
        retain(tmp_path, '0x23', 0, 0, samples, native_complete_burst=True)
    assert not list(tmp_path.iterdir())


def test_unmarked_burst_is_not_retained(tmp_path):
    with pytest.raises(ValueError, match='native-marked'):
        retain(tmp_path, '0x23', 0, 0, [.12], native_complete_burst=False)
    assert not list(tmp_path.iterdir())


def test_probe_classification_comes_from_inventory_not_amplitude(tmp_path):
    row = retain(tmp_path, '0x23', 0, 0, np.full(1024, .10), native_complete_burst=True)
    assert level_errors([row], [dict(id='0x23', kind='control')])
    assert level_errors([row], [dict(id='0x23', kind='data')])
    with pytest.raises(ValueError, match='outside native inventory'):
        level_errors([row], [dict(id='0x48', kind='data')])


def test_calibration_uses_one_ceiling_scalar(tmp_path):
    from throughput_admission import PEAK_TARGET, setting_level_errors
    from throughput_fixtures import setting_calibration
    modes = [dict(id='data', kind='data'), dict(id='control', kind='control')]
    calibration = setting_calibration(tmp_path, 200,
        [('data', 0, np.full(1024, .8)), ('control', 0, np.full(1024, 1.2))], modes)
    assert calibration['gain'] == pytest.approx(PEAK_TARGET/1.2)
    bursts = [dict(mode=m['id'], fixture_seed=0, gain=calibration['gain']) for m in modes]
    assert setting_level_errors(calibration, modes, bursts, 200) == []
    assert 1.2*calibration['gain'] == pytest.approx(PEAK_TARGET)
    assert 20*np.log10(.8*calibration['gain']/PEAK_TARGET) < -.10


@pytest.mark.parametrize('kind', ['data', 'control'])
def test_quieter_frames_are_recorded_without_a_level_gate(tmp_path, kind):
    quiet = retain(tmp_path, 'quiet', 0, 0, np.full(1024, .001), native_complete_burst=True)
    loud = retain(tmp_path, 'loud', 0, 0, np.full(1024, .5), native_complete_burst=True)
    assert not level_errors([quiet, loud], [dict(id='quiet', kind=kind), dict(id='loud', kind='control')])
    assert quiet['peak_shortfall_db'] == pytest.approx(20*np.log10(500))
    assert quiet['level_db'] == pytest.approx(20*np.log10(.001/.12))


def test_calibration_rejects_unknown_native_type(tmp_path):
    from throughput_fixtures import setting_calibration
    with pytest.raises(ValueError, match='native frame classification'):
        setting_calibration(tmp_path, 200, [('unknown', 0, [.5])], [dict(id='data', kind='data')])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('samples', [[], [0.], [float('nan')], [float('inf')]])
def test_invalid_calibration_is_not_retained(tmp_path, samples):
    from throughput_fixtures import setting_calibration
    with pytest.raises(ValueError):
        setting_calibration(tmp_path, 200, [('data', 0, samples)], [dict(id='data', kind='data')])
    assert not list(tmp_path.iterdir())


def test_bridge_payload_bound_follows_native_catalog(tmp_path):
    from ardop.ardopcf_limits import payload_limit
    root = tmp_path/'src/common'
    root.mkdir(parents=True)
    sizes = [0]*256
    sizes[0x74] = sizes[0x75] = 1024
    (root/'ARDOPC.c').write_text('const short FrameSize[256] = {'+','.join(map(str, sizes))+'};')
    (root/'txframe.c').write_text('unsigned char data[1024];')
    assert payload_limit(tmp_path) == 1024
    sizes[0x76] = 2048
    (root/'ARDOPC.c').write_text('const short FrameSize[256] = {'+','.join(map(str, sizes))+'};')
    with pytest.raises(ValueError, match='native TXFRAME payload bound'):
        payload_limit(tmp_path)
    (root/'txframe.c').write_text('unsigned char data[2048];')
    assert payload_limit(tmp_path) == 2048


def test_candidate_probe_rejects_old_demand(tmp_path):
    from ardop_admit.ardopcf import render
    with pytest.raises(ValueError, match='no demand receipts'):
        render(tmp_path/'probe', ['old-demand.json'], candidate_setting=2000)
    assert not (tmp_path/'probe').exists()
