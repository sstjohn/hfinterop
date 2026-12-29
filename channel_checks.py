# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free channel contract and independent analytic reference checks."""
import json
import os
import platform
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from channel_rng import philox, key_for, normal
from channel_validation import SOUNDED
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
    # Written differential delay (ms) and 2σ spread (Hz); every delay is a whole number of samples.
    written = [(.5, .1), (1, .5), (2, 1), (2, 1.5), (.5, 10), (.5, .5), (6, 10), (7, 1), (3, 10), (7, 30),
               (2, .5), (2, 5), (5, 1), (5, 5)]
    assert all((ms*48).is_integer() for ms, _ in written)
    assert [(v['delay_samples'], v['spread_hz']) for v in PRESETS.values()] == [(ms*48, hz) for ms, hz in written]
    # Fading fields run at 32 × spread; a whole bus stride keeps the realized spread exact.
    assert all((48000/(32*v['spread_hz'])).is_integer() for v in PRESETS.values())
    assert filter_receipt()['group_delay_samples'] <= 2400


def test_peer_free_shipped_band_integrals_are_the_generated_ones(monkeypatch):
    import channel_filters
    from channel_filters_generate import channel_integrals, winlink_integrals
    from scipy import signal
    import winlink.channel as w
    with monkeypatch.context() as m:
        m.setattr(signal, 'freqz', None)
        assert channel_filters.filter_receipt()['reference_integrals_hz'] == channel_filters.REFERENCE_INTEGRALS_HZ
        assert w.filter_receipt()['passband_integral_hz'] == w.PASSBAND_INTEGRAL_HZ
    shipped = [*channel_filters.REFERENCE_INTEGRALS_HZ.values(), channel_filters.NOISE_ENBW_HZ,
               w.PASSBAND_INTEGRAL_HZ, w.NOISE_ENBW_HZ]
    a, b = channel_integrals(channel_filters.coefficients()), winlink_integrals(w.coefficients())
    computed = [*a['reference_integrals_hz'].values(), a['noise_enbw_hz'], b['passband_integral_hz'], b['noise_enbw_hz']]
    # Generated on macOS arm64; freqz and libm round the last bits differently elsewhere.
    if sys.platform == 'darwin' and platform.machine() == 'arm64':
        assert computed == shipped
    assert np.allclose(computed, shipped, rtol=1e-12, atol=0)


def test_peer_free_echo_ratio_is_correctly_rounded():
    from decimal import Decimal, localcontext
    from propagation import power_ratio
    with localcontext(prec=60):
        for db in (-60., -52.52, -10.38, -10., -3.84, 0., 1.32, 16.65, 20.):
            exact = Decimal(10)**Decimal(db/10)
            r = power_ratio(db)
            assert all(abs(Decimal(r)-exact) <= abs(Decimal(n)-exact) for n in (np.nextafter(r, 0), np.nextafter(r, 1e9)))
    # The caller's decimal context must not leak into planned values.
    import decimal
    from verdict_stats import log
    values = power_ratio(-10.38), log(2.64), filter_receipt()['snr3000_minus_snr2500_db']
    with localcontext(prec=5, rounding=decimal.ROUND_DOWN, traps=[decimal.Inexact]):
        assert (power_ratio(-10.38), log(2.64), filter_receipt()['snr3000_minus_snr2500_db']) == values


def test_peer_free_level_energy_is_correctly_rounded_and_blas_free():
    import math
    from interop_channel import LevelStats
    x = normal(key_for(root_seed_hex=ROOT, realization_group='test/1', replicate=0, direction='A->B',
                       component='levels', quadrature='I'), 0, 480)
    stats = LevelStats()
    stats.add(x)
    assert stats.energy == math.fsum(x*x)


def test_peer_free_receipts_record_the_numeric_environment():
    from numpy._core._multiarray_umath import __cpu_features__
    env = Channel(spec()).receipt()['environment']
    assert env['platform'] == platform.platform() and env['machine'] == platform.machine()
    assert (env['numpy'], env['scipy']) == (np.__version__, __import__('scipy').__version__)
    assert env['simd'] == sorted(k for k, on in __cpu_features__.items() if on) and env['simd']
    assert env['blas']['name'] == np.show_config(mode='dicts')['Build Dependencies']['blas']['name']


BASE = '45fe18e'  # the last commit with only the first five presets
DIGESTS = f'ROOT = {ROOT!r}' + '''
import hashlib, json, os, sys
sys.path.insert(0, os.getcwd())
import numpy as np
from channel_rng import canonical
from interop_channel import Channel, ChannelSpec
t = np.arange(3*48000)
x = .12*np.sqrt(2/3)*sum(np.cos(2*np.pi*f*t/48000+f) for f in (700, 1500, 2300))*(t % 48000 < 36000)
digests = {}
for model in sys.argv[1:]:
    for direction in ('A->B', 'B->A'):
        c = Channel(ChannelSpec(model=model, root_seed_hex=ROOT, realization_group='identity/1',
                                direction=direction, snr_db=10))
        y = np.concatenate([c.process(x[i:i+480]) for i in range(0, len(x), 480)])
        receipt = {k: v for k, v in c.receipt().items() if k != 'environment'}
        digests[model+' '+direction] = [hashlib.sha256(y.astype('<f8').tobytes()).hexdigest(),
                                        hashlib.sha256(canonical(receipt)).hexdigest(), c.checkpoint()['sha256']]
import interop_channel
print(json.dumps(dict(source=interop_channel.__file__, digests=digests)))
'''


def test_peer_free_first_five_presets_keep_their_samples_and_receipts(tmp_path):
    # BASE recomputed its coefficients and band integrals and summed energy with np.dot, all of which round
    # by platform. With today's filter data and sum, its samples, receipts and checkpoints match on any host.
    here = Path(__file__).parent
    try:
        for name in ('interop_channel.py', 'channel_rng.py'):
            (tmp_path/name).write_bytes(subprocess.run(['git', '-C', str(here), 'show', f'{BASE}:{name}'],
                                                       check=True, capture_output=True).stdout)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip(f'no git history with {BASE}')
    for name in ('channel_filters.py', 'channel_filters.hex'):
        (tmp_path/name).write_bytes((here/name).read_bytes())
    old = (tmp_path/'interop_channel.py').read_text()
    assert old.count('float(np.dot(good, good))') == 1
    (tmp_path/'interop_channel.py').write_text(old.replace('float(np.dot(good, good))', 'math.fsum(good*good)'))
    models = ['awgn/1', 'watterson-good/1', 'watterson-moderate/1', 'watterson-poor-midlat/1',
              'watterson-poor-f520/1', 'watterson-flutter/1']
    def digests(where):
        return json.loads(subprocess.run([sys.executable, '-c', DIGESTS, *models], cwd=where, check=True,
                                         capture_output=True, text=True).stdout)
    then, now = digests(tmp_path), digests(here)
    assert Path(then['source']).resolve().parent == tmp_path.resolve()
    assert Path(now['source']).resolve().parent == here.resolve()
    assert len(now['digests']) == 12 and now['digests'] == then['digests']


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


@pytest.mark.parametrize('model', SOUNDED)
def test_peer_free_doppler_sounding_matches_the_written_spread(model):
    from channel_validation import sound_doppler
    report = sound_doppler(model)
    assert report['passed'], report


@pytest.mark.parametrize('mutation', ['spread', 'correlated-taps', 'weak-path'])
def test_peer_free_doppler_sounding_rejects_mutations(monkeypatch, mutation):
    from channel_validation import sound_doppler
    original = Channel.__init__
    def changed(self, parameters):
        original(self, parameters)
        if mutation == 'spread':
            for tap in self.taps: tap.stride //= 2
        elif mutation == 'weak-path':
            gains = self.taps[1].samples
            self.taps[1].samples = lambda start, n: .3*gains(start, n)
        else:
            self.taps[1] = self.taps[0]
    monkeypatch.setattr(Channel, '__init__', changed)
    report = sound_doppler('watterson-highlat-disturbed/1')
    assert not report['passed']
    if mutation == 'spread':
        assert all(r['fitted_2sigma_hz'] > 50 for r in report['spectra'])
    elif mutation == 'weak-path':
        assert [r['passed'] for r in report['spectra']] == [True, False]
        assert report['spectra'][1]['power_error_db'] == pytest.approx(20*np.log10(.3), abs=.5)
    else:
        assert report['tap_correlation'] > .99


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


CLASS_A = dict(model='middleton-class-a/1', A=.3, gamma=.05, emission_ms=1.)
CW = dict(kind='cw/1', sir_db=12., offset_hz=-400.)
SWEEP = dict(kind='sweep/1', sir_db=15., offset_hz=200., span_hz=-900., period_s=.3)
SOURCE = np.sin(np.arange(7001)*.21)*np.cos(np.arange(7001)*.003)


def keyed(**kw):
    from interop_channel import source_sha256
    return dict(kind='keyed-audio/1', sir_db=9., offset_hz=150., period_s=.25, duty=.3,
                source_sha256=source_sha256(SOURCE)) | kw


@pytest.mark.parametrize('model', ['awgn/1', 'watterson-moderate/1'])
@pytest.mark.parametrize('schema', ['hfinterop.channel/1', 'hfinterop.channel/2'])
def test_peer_free_interference_is_chunk_invariant_across_checkpoints(model, schema):
    from propagation import ChannelSpec2
    kind = ChannelSpec2 if schema == 'hfinterop.channel/2' else ChannelSpec
    make = lambda: Channel(kind(model=model, root_seed_hex=ROOT, realization_group='test/1', impulsive=CLASS_A,
                                interferers=(CW, SWEEP, keyed())), [SOURCE])
    x = .05*np.sin(np.arange(30011)*.19)
    expected = make().process(x)
    for lengths in ([1]*131 + [120, 480, 13, 4097], [480], [9000]):
        other, out, at, i = make(), [], 0, 0
        while at < len(x):
            n = lengths[i % len(lengths)]
            out.append(other.process(x[at:at+n]))
            at, i = at+n, i+1
            if i == 10:
                other = Channel.restore(json.loads(json.dumps(other.checkpoint())), [SOURCE])
        assert np.array_equal(expected, np.concatenate(out))
    assert make().receipt()['parameters']['interferers'][2]['source_sha256'] == keyed()['source_sha256']


def test_peer_free_interference_off_leaves_records_and_path_untouched(monkeypatch):
    import interop_channel
    from dataclasses import asdict
    from interop_channel import OPTIONAL, spec_dict
    for cls in ('ClassA', 'Interferer'):
        monkeypatch.setattr(interop_channel, cls, lambda *a: pytest.fail('off axes must not build generators'))
    for model in ('identity/1', 'awgn/1', 'watterson-poor-f520/1'):
        s = spec(model, noise_enabled=model != 'identity/1')
        assert spec_dict(s) == {k: v for k, v in asdict(s).items() if k not in OPTIONAL}
        c = Channel(s)
        y = c.process(.1*np.ones(5000))
        assert np.array_equal(y, Channel(spec(model, noise_enabled=model != 'identity/1', interferers=[])).process(.1*np.ones(5000)))
        assert not OPTIONAL.keys() & (c.receipt().keys() | c.receipt()['parameters'].keys() | c.checkpoint()['state']['spec'].keys())
        assert 'interference' not in c.receipt()['levels']


def test_peer_free_interference_records_and_keys():
    c = Channel(spec(impulsive=CLASS_A, interferers=(CW, keyed())), [SOURCE])
    c.process(np.zeros(4800))
    r = c.receipt()
    assert r['parameters']['impulsive'] == CLASS_A and r['impulsive']['emission_samples'] == 48
    assert r['impulsive']['arrivals_per_second'] == pytest.approx(300)
    assert [i['kind'] for i in r['interferers']] == ['cw/1', 'keyed-audio/1']
    assert 0 < r['interferers'][1]['start_sample'] < len(SOURCE)
    assert r['interferers'][1]['start_sample'] != Channel(spec(interferers=(CW, keyed()), replicate=1), [SOURCE]).receipt()['interferers'][1]['start_sample']
    assert r['levels']['interference']['count'] == 4800
    keys = {r['impulsive']['keys']['arrivals'], r['impulsive']['keys']['noise'], r['keys']['noise'],
            *(i['key'] for i in r['interferers'])}
    assert len(keys) == 5
    reverse = Channel(spec(impulsive=CLASS_A, interferers=(CW,), direction='B->A'))
    assert reverse.receipt()['interferers'][0]['key'] != r['interferers'][0]['key']
    with pytest.raises(ValueError, match='not supplied'):
        Channel(spec(interferers=(keyed(),)))


def test_peer_free_sir_and_snr_are_separate_axes():
    quiet, loud = (Channel(spec(snr_db=snr, impulsive=CLASS_A, interferers=(CW,))) for snr in (30, 5))
    for c in (quiet, loud):
        c.process(np.zeros(9600))
    assert np.array_equal(quiet.last_interference, loud.last_interference)
    stronger = Channel(spec(interferers=(dict(CW, sir_db=2.),)))
    stronger.process(np.zeros(9600))
    np.testing.assert_allclose(stronger.last_interference, quiet.last_interference*10**.5, rtol=1e-12, atol=1e-15)


def test_peer_free_interference_refusals():
    for kw in [dict(impulsive=dict(CLASS_A, A=0)), dict(impulsive=dict(CLASS_A, model='class-b/1')),
               dict(impulsive=dict(CLASS_A, gamma=float('nan'))), dict(impulsive=CLASS_A, noise_enabled=False),
               dict(impulsive={k: v for k, v in CLASS_A.items() if k != 'gamma'}),
               dict(interferers=(dict(CW, offset_hz=1700.),)), dict(interferers=(dict(SWEEP, span_hz=-1700.),)),
               dict(interferers=(dict(CW, sir_db=-3.),)), dict(interferers=(dict(CW, period_s=1.),)),
               dict(interferers=(keyed(duty=0),)), dict(interferers=(keyed(source_sha256='x'),)),
               dict(interferers=(dict(kind='noise/1', sir_db=0, offset_hz=0),)),
               dict(model='identity/1', noise_enabled=False, interferers=(CW,))]:
        with pytest.raises(ValueError):
            Channel(ChannelSpec(**(dict(root_seed_hex=ROOT, realization_group='test') | kw)), [SOURCE])


def test_peer_free_impulsive_and_interferer_validation():
    from channel_validation import validate_impulsive, validate_interferers
    for check in (validate_impulsive, validate_interferers):
        report = check()
        assert report['passed'], report


def test_peer_free_poisson_inversion_known_counts():
    from channel_rng import poisson
    from scipy import stats
    # Poisson(1) CDF: e^-1 = 0.36787944117144233, then 0.7357588823428847, 0.9196986029286058.
    u = np.array([.3, .367879441171442, .367879441171443, .735758882342884, .735758882342886,
                  .9196986029286, .95, .99, .999, .99999])
    assert poisson(u, 1.).tolist() == [0, 0, 1, 1, 2, 2, 3, 4, 5, 8]
    assert poisson(np.array([.9, .99, .999]), .01).tolist() == [0, 0, 1]
    grid = (np.arange(4096)+.5)/4096
    for mean in (.001, .2, .5, .8533, 1.):
        assert np.array_equal(poisson(grid, mean), stats.poisson.ppf(grid, mean).astype(np.int64))
    with pytest.raises(ValueError):
        poisson(grid, 1.5)


def test_peer_free_keyed_audio_scales_by_filtered_power():
    from interop_channel import source_sha256
    t = np.arange(48000)/48000
    inside = np.cos(2*np.pi*1000*t)
    wide = inside+np.cos(2*np.pi*5000*t)
    powers = []
    for pcm in (inside, wide):
        c = Channel(spec(noise_enabled=False, interferers=(dict(keyed(source_sha256=source_sha256(pcm)), duty=1.),)), [pcm])
        powers.append(np.mean(c.process(np.zeros(4*48000))[48000:-48000]**2))
        assert c.receipt()['interferers'][0]['passband_fraction'] == pytest.approx(1 if pcm is inside else .5, abs=.01)
    assert 10*np.log10(powers[1]/powers[0]) == pytest.approx(0, abs=.05)
    beyond = np.cos(2*np.pi*8000*t)
    with pytest.raises(ValueError, match='passband'):
        Channel(spec(interferers=(keyed(source_sha256=source_sha256(beyond)),)), [beyond])


@pytest.mark.parametrize('model', ['watterson-good/1', 'watterson-moderate/1', 'watterson-poor-midlat/1', 'watterson-poor-f520/1'])
def test_peer_free_sounding_common_channel_conforms_and_replays(model):
    from channel_sounding import common, published, record, replay, summarize
    fresh = record(common, model, 0)
    summary = summarize(model, [fresh])
    assert summary['within_tolerance'], {k: c for k, c in summary['checks'].items() if not c['within_tolerance']}
    frozen = published('hfinterop-channel/1', model)
    assert frozen['within_tolerance'] and replay(fresh, frozen['records'][0])['replays']


@pytest.mark.parametrize('model', ['watterson-good/1', 'watterson-moderate/1', 'watterson-poor-midlat/1'])
def test_peer_free_sounding_ionos_port_replays_where_built(model):
    from channel_sounding import IONOS_GAIN_DB, ionos, ionos_unavailable, published, record, replay, summarize
    reason = ionos_unavailable()
    if reason:
        pytest.skip(f'IONOS port not built: {reason}')
    fresh = record(ionos, model, 0)
    frozen = published('ionos-port', model)
    assert replay(fresh, frozen['records'][0])['replays']
    summary = summarize(model, [fresh], IONOS_GAIN_DB)
    assert {k: c['within_tolerance'] for k, c in summary['checks'].items()} == \
        {k: c['within_tolerance'] for k, c in frozen['checks'].items()}


def jakes(spread, rate):
    """Unit-energy taps shaping white noise to a Jakes spectrum of RMS width spread/2."""
    n = 1 << 14
    f = np.fft.fftfreq(n, 1/rate)
    edge = np.sqrt(2)*spread/2
    response = np.where(abs(f) < edge, np.maximum(1-(f/edge)**2, 1e-4)**-.25, 0)
    h = np.fft.fftshift(np.fft.ifft(response).real)[n//2-1024:n//2+1025]*np.kaiser(2049, 6)
    return h/np.sqrt(np.sum(h*h))


@pytest.mark.parametrize('mutation, model, records, outside', [
    ('spread', 'watterson-poor-f520/1', 1, {'path0_spread_2sigma_hz', 'path1_spread_2sigma_hz'}),
    ('delay', 'watterson-poor-f520/1', 1, {'excess_delay_ms'}),
    ('correlated-taps', 'watterson-poor-f520/1', 1, {'path_correlation'}),
    ('unequal-power', 'watterson-poor-f520/1', 1, {'path_power_ratio_db'}),
    ('constant-envelope', 'watterson-poor-f520/1', 1, {'path0_mean_over_rms', 'path0_log_fourth_moment'}),
    ('centroid', 'watterson-moderate/1', 1, {'path0_centroid_hz'}),
    ('jakes', 'watterson-poor-f520/1', 8, {'path0_acf_025', 'path1_acf_025'})])
def test_peer_free_sounding_rejects_mutations(monkeypatch, mutation, model, records, outside):
    from channel_filters import Delay
    from channel_sounding import common, record, summarize
    from interop_channel import IndexedFIR
    original = Channel.__init__
    def changed(self, parameters):
        original(self, parameters)
        if not self.taps:
            return
        if mutation == 'spread':
            for tap in self.taps:
                tap.stride //= 2
        elif mutation == 'delay':
            self.excess = Delay(len(self.excess.history)+17, complex)
        elif mutation == 'correlated-taps':
            self.taps[1] = self.taps[0]
        elif mutation == 'jakes':
            for tap in self.taps:
                h = jakes(tap.spread, tap.rate)
                tap.i, tap.q = IndexedFIR(tap.keys['I'], h), IndexedFIR(tap.keys['Q'], h)
        else:
            index, tap = (1, self.taps[1]) if mutation == 'unequal-power' else (0, self.taps[0])
            def samples(start, n, tap=tap):
                z = tap.samples(start, n)
                if mutation == 'unequal-power':
                    return z/2
                if mutation == 'centroid':
                    return z*np.exp(2j*np.pi*.3*np.arange(start, start+n)/48000)
                return np.exp(1j*np.angle(z))
            self.taps[index] = type('Changed', (), dict(samples=staticmethod(samples)))()
    monkeypatch.setattr(Channel, '__init__', changed)
    summary = summarize(model, [record(common, model, r) for r in range(records)])
    assert outside <= {k for k, c in summary['checks'].items() if not c['within_tolerance']}


def test_peer_free_sounding_deviations_match_the_estimators():
    """The derived deviations against 400 records drawn from the preset's model at the frame rate."""
    from channel_sounding import null_records, summarize
    rows = [summarize('watterson-poor-f520/1', [r])['checks'] for r in null_records('watterson-poor-f520/1', 400)]
    for name, first in rows[0].items():
        if 'sd' not in first:
            continue
        values = np.array([row[name]['value'] for row in rows])
        assert abs(np.std(values)/first['sd']-1) < .2, (name, np.std(values), first['sd'])
        assert abs(np.mean(values)-first['expected']) < .25*first['sd'], (name, np.mean(values), first['expected'])


def test_peer_free_sounding_false_alarm_rate_holds_on_null_records():
    """Null records not used to set Z: the per-preset exceedance rate stays within its 1%-per-run share."""
    from scipy import stats
    from channel_sounding import ALPHA, PRESET_RUN, Z, null_maxima
    count, share = 3000, 1-(1-ALPHA)**(1/PRESET_RUN)
    exceeded = int(np.sum(null_maxima('watterson-poor-f520/1', count, first=1_000_000) > Z))
    assert exceeded <= stats.binom.ppf(.999, count, share), (exceeded, count*share)


def test_peer_free_keyed_audio_sir_holds_over_the_active_source():
    from interop_channel import source_sha256
    n = np.arange(48000)
    pcm = np.where(n % 12000 < 5280, np.sin(n*.2)*np.cos(n*.003), 0.)
    value = dict(kind='keyed-audio/1', sir_db=6., offset_hz=150., period_s=60., duty=1., source_sha256=source_sha256(pcm))
    c = Channel(spec(interferers=(value,)), [pcm])
    i = c.interferers[0]
    r = c.receipt()['interferers'][0]
    assert r['active_fraction'] == .44 and r['active_threshold_db'] == 20. and r['active_frame_samples'] == 480
    assert r['start_sample'] % 12000 < 5280
    y = i.samples(0, 2*len(pcm))
    phase = (r['start_sample']+np.arange(len(y))) % 12000
    inner = (phase >= 480) & (phase < 5280-480)
    assert 10*np.log10(np.mean(y[inner]**2)/(.12**2*10**(-.6))) == pytest.approx(0, abs=.1)
    assert np.mean(y[(phase >= 5280+480) & (phase < 12000-480)]**2) < 1e-8
    sparse = np.concatenate([pcm[:480], np.zeros(48000)])
    with pytest.raises(ValueError, match='active for under 1%'):
        Channel(spec(interferers=(dict(value, source_sha256=source_sha256(sparse)),)), [sparse])


def test_peer_free_front_end_validation():
    from channel_validation import validate_front_end
    report = validate_front_end()
    assert report['passed'], report
    assert {(r['check'], r.get('profile')) for r in report['rows']} >= {
        (check, profile) for check in ('filter', 'alc', 'agc', 'key-up and turnaround') for profile in ('data-wide/1', 'ssb-narrow/1')}


@pytest.mark.parametrize('mutation', ['filter', 'attack', 'hold', 'lead'])
def test_peer_free_front_end_validation_rejects_mutations(monkeypatch, mutation):
    import front_end
    from channel_validation import validate_front_end
    if mutation == 'filter':
        design = front_end.sos.__wrapped__
        monkeypatch.setattr(front_end, 'sos', lambda d, order, ripple, lo, hi: design(d, order, ripple*1.1, lo, hi))
    elif mutation == 'attack':
        original = front_end.Follower.__init__
        monkeypatch.setattr(front_end.Follower, '__init__', lambda self, curve, attack_ms, *a: original(self, curve, attack_ms*1.05, *a))
    elif mutation == 'hold':
        monkeypatch.setattr(front_end, 'WINDOW', 480)
    else:
        original = front_end.Station.__init__
        def longer(self, p):
            original(self, p)
            self.lead += 1
        monkeypatch.setattr(front_end.Station, '__init__', longer)
    checks = {'filter': {'filter'}, 'attack': {'alc', 'agc'}, 'hold': {'alc', 'agc'}, 'lead': {'key-up and turnaround'}}[mutation]
    failed = {r['check'] for r in validate_front_end()['rows'] if not r['passed']}
    assert failed == checks


def test_peer_free_front_end_keying_matches_keyed_and_peaks_trail():
    from interop_channel import Keyed
    from front_end import Keying, trailing_max
    rng = np.random.default_rng(7)
    x = np.where(rng.random(20000) < .002, 1., 0.)
    x = np.convolve(x, np.ones(300))[:20000]
    keying, keyed = Keying(), Keyed(hang=480)
    added = np.concatenate([keying.add(x[at:at+333]) for at in range(0, len(x), 333)])
    mask = np.concatenate([keyed.mask(x[at:at+333]) for at in range(0, len(x), 333)])
    assert np.array_equal(added, mask) and np.array_equal(keying.receiving_muted(np.arange(len(x)), 0), mask)
    a = rng.random(1000)
    for h in (1, 2, 7, 240):
        assert np.array_equal(trailing_max(a, h), [a[i-h+1:i+1].max() for i in range(h-1, len(a))])


@pytest.mark.parametrize('profile', ['ideal/1', 'data-wide/1', 'ssb-narrow/1'])
def test_peer_free_front_end_tx_is_zero_after_keying_and_tails_flush(profile):
    from front_end import PTT_HANG, Station, resolve
    rig = Station(resolve(dict(profile=profile, turnaround_ms=0)))
    tone = .1*np.cos(2*np.pi*1000*np.arange(4800)/48000+.3)
    tx = np.r_[tone, np.zeros(48000*3)]
    rx = np.r_[tone, np.zeros(48000*3)]
    y = np.concatenate([rig.tx(tx[a:a+480]) for a in range(0, len(tx), 480)])
    heard = np.concatenate([rig.rx(rx[a:a+480]) for a in range(0, len(rx), 480)])
    assert not y[4800+PTT_HANG:].any() and y[4800:4800+PTT_HANG].any() == (profile != 'ideal/1')
    tiny = np.finfo(float).tiny
    for z in (y, heard):
        assert not (abs(z[z != 0]) < tiny).any()
    if rig.filters:
        assert not any(f.state.any() for f in rig.filters)
        assert not rig.alc.follower.state.any() and not rig.agc.follower.state.any()
        assert not heard[-48000:].any()


def test_peer_free_front_end_turnaround_declared_is_half_duplex():
    from front_end import Station, declare, resolve
    assert declare(dict(A=dict(profile='ideal/1', turnaround_ms=0))) == dict(A=dict(profile='ideal/1', turnaround_ms=0.))
    assert declare(dict(A=dict(profile='ideal/1'))) is None
    muted = {}
    for name, entry in (('undeclared', dict(profile='ideal/1', key_up_ms=1)), ('zero', dict(profile='ideal/1', turnaround_ms=0)),
                        ('ten', dict(profile='ideal/1', turnaround_ms=10))):
        rig = Station(resolve(entry))
        tx = np.r_[np.ones(4800), np.zeros(4800)]
        rig.tx(tx)
        heard = rig.rx(np.ones(9600))
        muted[name] = np.flatnonzero(heard == 0).tolist()
    assert muted['undeclared'] == []
    assert muted['zero'] == list(range(4800+480))
    assert muted['ten'] == list(range(4800+480+480))


@pytest.mark.parametrize('gap', [479, 480, 481])
def test_peer_free_front_end_keyings_are_keyed_runs(gap):
    from interop_channel import Keyed
    from front_end import Keying, Station, resolve
    x = np.zeros(3000)
    x[100:200] = 1
    x[200+gap:300+gap] = 1
    keying = Keying()
    mask = np.concatenate([keying.add(x[a:a+128]) for a in range(0, len(x), 128)])
    expected = Keyed(hang=480).mask(x)
    assert np.array_equal(mask, expected)
    starts = np.flatnonzero(np.diff(np.r_[False, expected].astype(int)) == 1).tolist()
    assert keying.starts == starts == ([100] if gap <= 480 else [100, 200+gap])
    rig = Station(resolve(dict(profile='ideal/1', key_up_ms=5)))
    y = rig.tx(x)
    assert rig.lead_muted == 240*len(starts) and np.array_equal(y != 0, (x != 0) & ~np.isin(np.arange(3000), [
        i for s in starts for i in range(s, s+240)]))
