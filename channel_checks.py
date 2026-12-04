# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free channel contract and independent analytic reference checks."""
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from channel_rng import philox, key_for, normal
from interop_channel import Channel, ChannelSpec, Duplex, PRESETS, filter_receipt

ROOT = '00000000000000000000000020261203'


def spec(model='awgn/1', **kw):
    return ChannelSpec(model=model, root_seed_hex=ROOT, realization_group='test/1', **kw)


def test_peer_free_philox_published_known_answers():
    # Random123 tests/kat_vectors, Philox4x32-10 (integers, not float hashes).
    cases = [([0]*4, [0]*2, [0x6627e8d5, 0xe169c58d, 0xbc57ac4c, 0x9b00dbd8]),
             ([0xffffffff]*4, [0xffffffff]*2,
              [0x408f276d, 0x41c83b0e, 0xa20bc7c6, 0x6d5451fd]),
             ([0x243f6a88, 0x85a308d3, 0x13198a2e, 0x03707344],
              [0xa4093822, 0x299f31d0], [0xd16cfe09, 0x94fdcceb, 0x5001e420, 0x24126ea1])]
    for counter, key, expected in cases:
        assert list(philox(np.array(counter, dtype=np.uint64), key)) == expected


def test_peer_free_keys_and_random_prefix():
    args = dict(root_seed_hex=ROOT, realization_group='test/1', replicate=0,
                direction='A->B', component='tap0', quadrature='I')
    key = key_for(**args)
    assert key == key_for(**dict(reversed(list(args.items()))))
    assert key != key_for(**dict(args, direction='B->A'))
    assert key != key_for(**dict(args, quadrature='Q'))
    assert np.array_equal(normal(key, -19, 100), normal(key, -19, 101)[:100])
    assert np.array_equal(normal(key, 11, 40), normal(key, 0, 80)[11:51])


@pytest.mark.parametrize('model', ['identity/1', 'awgn/1', *PRESETS])
def test_peer_free_chunks_checkpoint_horizon(model):
    x = .05 * np.sin(np.arange(11003) * .19)
    c = Channel(spec(model, noise_enabled=model != 'identity/1'))
    expected = c.process(x)
    for lengths in ([1]*131 + [120, 480, 13, 971], [480], [120]):
        other, out, at, i = Channel(spec(model, noise_enabled=model != 'identity/1')), [], 0, 0
        while at < len(x):
            n = lengths[i % len(lengths)]
            out.append(other.process(x[at:at+n]))
            at += n
            i += 1
            if i == 10:
                other = Channel.restore(json.loads(json.dumps(other.checkpoint())))
        assert np.array_equal(expected, np.concatenate(out))
    longer = Channel(spec(model, horizon_samples=960000, noise_enabled=model != 'identity/1'))
    assert np.array_equal(expected, longer.process(x))


def test_peer_free_identity_delay_and_duplex_causality():
    x = np.arange(6000, dtype=float) / 10000
    y = Channel(spec('identity/1', noise_enabled=False)).process(x)
    assert np.array_equal(y, np.r_[np.zeros(2400), x[:-2400]])
    pair = Duplex(spec('identity/1', noise_enabled=False))
    for i in range(12):
        heard_a, heard_b = pair.receive()
        assert not heard_a.any()
        assert np.all(heard_b == (i - 4 if i >= 5 else 0))
        pair.transmit(np.full(480, i + 1.), np.zeros(480))


def test_peer_free_filtered_duplex_delay_and_tap_excess():
    pair = Duplex(spec(noise_enabled=False))
    out = []
    for i in range(20):
        a, b = pair.receive()
        out.append(b)
        assert not a.any()
        pair.transmit(np.r_[.1, np.zeros(479)] if i == 0 else np.zeros(480), np.zeros(480))
    assert np.argmax(abs(np.concatenate(out))) == 2400
    for model, preset in PRESETS.items():
        channel = Channel(spec(model, noise_enabled=False))
        # Isolate each tap with deterministic unit gains; test the path-delay
        # machinery independently of the statistical Gaussian-gain checks.
        channel.taps[0].samples = lambda start, n: np.zeros(n, complex)
        channel.taps[1].samples = lambda start, n: np.ones(n, complex)
        y = channel.process(np.r_[.1, np.zeros(7999)])
        assert np.argmax(abs(y)) == 2400+preset['delay_samples']


def test_peer_free_noise_is_same_field_across_snr_and_signal_schedule():
    high, low = Channel(spec(snr_db=20)), Channel(spec(snr_db=0))
    x = high.process(np.zeros(20000))
    y = low.process(np.zeros(20000))
    assert np.allclose(y, 10*x, atol=2e-16, rtol=1e-15)
    fading = Channel(spec('watterson-good/1'))
    first = fading.taps[0].native(0, 5000)
    assert not np.array_equal(first[:904], first[4096:])
    fading.process(np.zeros(17001))
    fresh = Channel(spec('watterson-good/1'))
    assert np.array_equal(fading.taps[0].samples(17001, 123), fresh.taps[0].samples(17001, 123))


def test_peer_free_reference_filter_and_presets():
    from channel_validation import validate_filters
    report = validate_filters()
    assert report['passed'], report
    assert [(v['delay_samples'], v['spread_hz']) for v in PRESETS.values()] == [
        (24, .1), (48, .5), (96, 1.), (96, 1.5), (24, 10.)]
    assert filter_receipt()['group_delay_samples'] <= 2400


def test_peer_free_channel_refusals():
    for kw in [dict(model='poor'), dict(model='identity/1', noise_enabled=True),
               dict(offset_hz=200, signal_band_hz=(60, 3150)), dict(snr_db=float('nan')),
               dict(root_seed_hex='1'), dict(receive_gain=0), dict(snr_db=-10),
               dict(drift_hz_per_s=5, horizon_samples=48000000)]:
        with pytest.raises(ValueError):
            Channel(ChannelSpec(**(dict(root_seed_hex=ROOT, realization_group='test') | kw)))


def test_peer_free_silence_noise_blackout_and_signs():
    a = Channel(spec(snr_db=20))
    b = Channel(spec(snr_db=20, blackouts=((0, 48000),)))
    x = .1 * np.cos(2*np.pi*1200*np.arange(48000)/48000)
    y = a.process(np.zeros(len(x)))
    assert np.array_equal(y, b.process(x))
    assert np.std(y) > 0
    pair = Duplex(spec(offset_hz=50, drift_hz_per_s=.01))
    assert pair.ab.spec.offset_hz == -pair.ba.spec.offset_hz == 50
    assert pair.ab.spec.drift_hz_per_s == -pair.ba.spec.drift_hz_per_s == .01
    assert pair.ab.receipt()['keys'] != pair.ba.receipt()['keys']


def test_peer_free_awgn_and_analytic_controls():
    from channel_validation import validate_awgn, validate_translation, validate_bpsk, validate_fading_output
    for check in (validate_awgn, validate_translation, validate_bpsk, validate_fading_output):
        report = check()
        assert report['passed'], report


def test_peer_free_no_modem_import():
    # Script-local modules live in the installed package, not the current cwd.
    code = "import sys; sys.path.insert(0, " + repr(str(Path(__file__).parent)) + "); import interop_channel, channel_validation; assert not any(k.startswith('hfmodem') for k in sys.modules)"
    subprocess.run([sys.executable, '-c', code], check=True)


def test_peer_free_package_channel_import(tmp_path):
    import importlib.util
    init = Path(__file__).with_name('__init__.py')
    spec = importlib.util.spec_from_file_location('channel_contract_package', init,
                                                submodule_search_locations=[str(init.parent)])
    package = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = package
    try:
        spec.loader.exec_module(package)
        from channel_contract_package.interop_channel import Channel, ChannelSpec
        c = Channel(ChannelSpec(root_seed_hex=ROOT, realization_group='package', noise_enabled=False))
        assert len(c.process(np.zeros(480))) == 480
    finally:
        for key in list(sys.modules):
            if key.startswith('channel_contract_package'):
                del sys.modules[key]


@pytest.mark.skipif(os.environ.get('HFINTEROP_EXTENDED_CHANNEL') != '1', reason='explicit extended statistics')
def test_peer_free_extended_published_fading_statistics():
    from channel_validation import validate_fading
    report = validate_fading()
    assert report['passed'], report
    assert all({'centroid_simultaneous_99_interval', 'spread_simultaneous_99_interval',
                'acf_simultaneous_99_intervals'} <= row.keys() for row in report['rows'] if 'stream' in row)


@pytest.mark.parametrize('mutation', ['noise-level', 'spread', 'delay', 'correlated-taps'])
def test_peer_free_output_validation_rejects_mutations(monkeypatch, mutation):
    import channel_validation as validation
    original = Channel.__init__
    def changed(self, parameters):
        original(self, parameters)
        if mutation == 'noise-level': self.noise_variance *= 2
        if self.taps:
            if mutation == 'spread':
                for tap in self.taps: tap.stride //= 2
            elif mutation == 'delay':
                from channel_filters import Delay
                self.excess = Delay(len(self.excess.history)+17, complex)
            elif mutation == 'correlated-taps': self.taps[1] = self.taps[0]
    monkeypatch.setattr(Channel, '__init__', changed)
    report = validation.validate_awgn() if mutation == 'noise-level' else validation.validate_fading_output()
    assert not report['passed'], report
    if mutation == 'noise-level':
        assert max(abs(r['error_db']) for r in report['calibration']) > 2.9
    elif mutation == 'spread':
        assert all(r['fitted_2sigma_hz'] > 18 for r in report['spectra'])
    elif mutation == 'delay':
        assert any(not r['passed'] for r in report['delays'])
    else:
        assert report['maximum_tap_correlation'] > .99


@pytest.mark.parametrize('model', ['identity/1', 'awgn/1', 'watterson-flutter/1'])
def test_peer_free_staged_channel_split_preserves_latency_and_samples(model):
    from dataclasses import replace
    parameters = spec(model, noise_enabled=False)
    x = np.r_[.1, np.zeros(7999)]
    expected = Channel(parameters).process(x)
    pair = Duplex(parameters, staged=True)
    received, at = [], 0
    for count in [137, 1, 121, 17]+[480]*17:
        if at == len(x): break
        count = min(count, len(x)-at)
        a, b = pair.advance(x[at:at+count], np.zeros(count))
        assert not a.any()
        received.append(b)
        at += count
    assert np.array_equal(np.concatenate(received), expected)
    if model != 'watterson-flutter/1': assert np.argmax(abs(expected)) == 2400
