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


@pytest.mark.parametrize('model,noise', [('identity/1',False),('awgn/1',False),
                                        ('awgn/1',True),*[(m,True) for m in PRESETS]])
@pytest.mark.parametrize('direction',['A->B','B->A'])
def test_peer_free_fixed_headroom_paired_replay(model,noise,direction):
    from dataclasses import replace
    t=np.arange(48000)
    x=sum(np.cos(2*np.pi*f*t/48000) for f in range(800,2400,100))
    x*=.12/np.sqrt(np.mean(x[x!=0]**2))
    base=spec(model,noise_enabled=noise,snr_db=10,direction=direction,horizon_samples=len(x))
    nominal=Channel(base)
    quarter=Channel(replace(base,headroom_profile='fixed-rx-quarter/1',receive_gain=.25))
    for at in range(0,len(x),480):
        before=nominal.process(x[at:at+480]);after=quarter.process(x[at:at+480])
        np.testing.assert_array_equal(after,before*.25)
        np.testing.assert_array_equal(quarter.last_signal,nominal.last_signal*.25)
        np.testing.assert_array_equal(quarter.last_noise,nominal.last_noise*.25)
    a,b=nominal.receipt(),quarter.receipt()
    for stage in ('tx','signal','noise'):assert a['levels'][stage]==b['levels'][stage]
    for field in ('keys','key_derivation','noise_prefilter_variance','filter','expanded_preset',
                  'reference_signal_power_before_gain'):
        assert a[field]==b[field]
    assert a['levels']['tx']['active_rms']==pytest.approx(.12)
    assert 5<abs(x).max()/.12<6
    for field in ('reference_signal_power_after_gain','reference_noise_power_after_gain'):
        assert b[field]==a[field]/16
    if noise:
        assert b['reference_signal_power_after_gain']/b['reference_noise_power_after_gain']==pytest.approx(10)
    assert b['linear_valid']


@pytest.mark.parametrize('value',[float('nan'),float('inf'),-float('inf')])
def test_peer_free_fixed_headroom_rejects_nonfinite(value):
    c=Channel(spec('identity/1',noise_enabled=False,headroom_profile='fixed-rx-quarter/1',receive_gain=.25))
    with pytest.raises(ValueError,match='nonfinite TX'):c.process([value])
    assert c.receipt()['levels']['tx']['nonfinite_count']==1
    assert not c.receipt()['linear_valid']


def test_peer_free_fixed_headroom_retains_overrange_gate():
    tx=Channel(spec('identity/1',noise_enabled=False,headroom_profile='fixed-rx-quarter/1',receive_gain=.25))
    output=tx.process(np.ones(6000))
    assert output.max()==.25
    assert tx.receipt()['levels']['tx']['clipping_count']==6000
    assert not tx.receipt()['linear_valid']
    rx=Channel(spec(snr_db=-40,headroom_profile='fixed-rx-quarter/1',receive_gain=.25))
    output=rx.process(np.zeros(6000))
    assert abs(output).max()>1
    receipt=rx.receipt()
    assert not receipt['linear_valid']
    assert receipt['levels']['tx']['clipping_count']==0
    assert receipt['levels']['output']['clipping_count']==receipt['levels']['rx']['clipping_count']>0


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


def test_peer_free_script_fades_and_loses_whole_keyings():
    from interop_channel import Script
    burst = lambda n: np.full(n, .1)
    x = np.concatenate([burst(1000), np.zeros(600), burst(500), np.zeros(100), burst(300),
                        np.zeros(700), burst(800), np.zeros(1000), burst(400)])
    script = Script(gap=480)
    head = script.process(x[:900])
    assert np.array_equal(head, x[:900])
    script.fade(900, -20); script.lose(1500, 2)
    rest = np.concatenate([script.process(x[i:i+250]) for i in range(900, len(x), 250)])
    y = np.concatenate([head, rest])
    keyings = [(k['start'], k['end'], k['lost']) for k in script.keyings]
    assert keyings == [(0, 999, False), (1600, 2499, False), (3200, 3999, True), (5000, 5399, False)]
    assert np.allclose(y[900:1000], .01) and np.allclose(y[1600:2100], .01) and np.allclose(y[2200:2500], .01)
    assert not y[3200:4000].any() and np.allclose(y[5000:5400], .01)
    assert script.receipt()['lost'] == [dict(start=3200, end=3999)]
    with pytest.raises(ValueError): script.fade(10, -3)
    with pytest.raises(ValueError): script.lose(len(x), 0)


def test_peer_free_script_before_a_channel_keeps_its_noise():
    from interop_channel import Script
    spec = ChannelSpec(root_seed_hex='0'*32, realization_group='script', snr_db=10, horizon_samples=48000)
    x = np.sin(np.arange(24000)*2*np.pi*1500/48000)*.17
    script = Script(); script.lose(0, 1)
    quiet, plain = Channel(spec), Channel(spec)
    assert np.array_equal(quiet.process(script.process(x)), plain.process(np.zeros_like(x)))


def test_peer_free_script_cuts_a_keying_mid_frame():
    from interop_channel import Script
    x = np.concatenate([np.full(1000, .1), np.zeros(600), np.full(2000, .1), np.zeros(600), np.full(300, .1)])
    script = Script(); script.cut(500, 1, 700); script.cut(500, 2, 700)
    y = np.concatenate([script.process(x[i:i+480]) for i in range(0, len(x), 480)])
    assert np.array_equal(y[:1600], x[:1600]) and np.allclose(y[1600:2300], .1) and not y[2300:3600].any()
    assert np.array_equal(y[4200:], x[4200:])
    assert script.receipt()['cut'] == [dict(start=1600, end=3599, kept=700)]
    with pytest.raises(ValueError): script.cut(len(x), 1, 0)


def tone(n, f=1500., amplitude=.2):
    return amplitude*np.sin(2*np.pi*f*np.arange(n)/48000)


def test_peer_free_clock_difference_without_ppm_is_a_delay():
    from interop_channel import ClockDifference
    x = np.concatenate([np.zeros(3000), tone(9000), np.zeros(4000), tone(2000)])
    clock = ClockDifference(0, lookahead=64)
    y = np.concatenate([clock.process(x[i:i+480]) for i in range(0, len(x), 480)])
    assert np.allclose(y[64:], x[:-64], atol=1e-12) and not y[:64].any()


def test_peer_free_clock_difference_stretches_each_keying_from_its_start():
    from interop_channel import ClockDifference
    ppm, s1, s2, n = 200., 3000, 3000+96000+4000, 96000
    x = np.zeros(s2+n+5000); x[s1:s1+n] = tone(n); x[s2:s2+n] = tone(n, 2400.)
    whole = ClockDifference(ppm).process(x)
    clock = ClockDifference(ppm)
    y = np.concatenate([clock.process(x[i:i+480]) for i in range(0, len(x), 480)])
    assert np.array_equal(y, whole)
    r, d = 1+ppm*1e-6, 1024
    for start, f in ((s1, 1500.), (s2, 2400.)):
        k = np.arange(start+d+100, start+d+n-1000)
        expected = .2*np.sin(2*np.pi*f*(k-d-start)*r/48000)
        assert np.max(abs(y[k]-expected)) < 1e-3
        assert np.max(abs(y[k]-x[k-d])) > .01
    assert not y[:s1+d].any() and not y[s1+d+n:s2+d].any()


def test_peer_free_clock_difference_refuses_a_keying_longer_than_its_lookahead():
    from interop_channel import ClockDifference
    clock = ClockDifference(200, lookahead=40)
    with pytest.raises(ValueError, match='lookahead'):
        for i in range(0, 200000, 480): clock.process(tone(480))
    slow = ClockDifference(-200, lookahead=40)
    for i in range(0, 200000, 480): slow.process(tone(480))
    assert len(slow.buffer) < 2000


def test_peer_free_keyed_covers_a_transmission_and_its_hang():
    from interop_channel import Keyed
    x = np.concatenate([np.zeros(100), np.full(300, .1), np.zeros(50), np.full(10, .1), np.zeros(1000)])
    keyed = Keyed(hang=480)
    mask = np.concatenate([keyed.mask(x[i:i+128]) for i in range(0, len(x), 128)])
    assert not mask[:100].any() and mask[100:460+480].all() and not mask[460+480:].any()
