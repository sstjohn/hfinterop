# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Audio-path MER against synthetic paths of known impairment."""
import json
import math

import numpy as np
import pytest
from scipy.io import wavfile
from scipy.signal import hilbert, resample_poly

import audio_mer
from audio_mer import BAUD, RATE, SNR_REFERENCE_HZ, main, measure, rig_path, waveform

X = waveform()


def test_peer_free_signal_is_pinned():
    assert audio_mer.describe()['pcm_sha256'] == '014c850cd0800fe675824eeff04d74f293a08e1662db82aa5a3191ac4fb13391'


def test_peer_free_clean_wav_loopback(tmp_path):
    wav, out = tmp_path / 'signal.wav', tmp_path / 'receipt.json'
    assert main(['--write', str(wav)]) == 0
    assert main([str(wav), '--out', str(out)]) == 0
    receipt = json.loads(out.read_text())
    assert receipt['schema'] == 'hfinterop.audio-mer/1' and receipt['source']['rate'] == RATE
    assert receipt['mer_db'] > 60 and receipt['evm_rms_percent'] < .1
    assert not receipt['compression']['detected']
    assert abs(receipt['recovery']['clock_ppm']) < 1 and abs(receipt['recovery']['carrier_offset_hz']) < .01


def quiet(r):
    """Error correlated with the transmitted point is absent or far below the total.

    Left in, each point's share of the noise would put it near MER + 24 dB."""
    return r['correlated_mer_db'] is None or r['correlated_mer_db'] > r['mer_db']+30


@pytest.mark.parametrize('snr_db', [5, 10, 20, 30])
def test_peer_free_awgn_is_calibrated(snr_db):
    r = measure(rig_path(X, snr_db=snr_db))
    assert r['mer_db'] == pytest.approx(snr_db+10*math.log10(SNR_REFERENCE_HZ/BAUD), abs=.25)
    assert r['uncorrelated_snr_db'] == pytest.approx(snr_db, abs=.25)
    assert r['evm_rms_percent'] == pytest.approx(100*10**(-r['mer_db']/20))
    assert quiet(r) and not r['compression']['detected']


def test_peer_free_clipping_reads_as_compression_not_noise():
    clipped = measure(np.clip(X, -.2, .2))
    assert clipped['compression']['detected'] and clipped['compression']['outer_vs_inner_db'] < -.4
    assert clipped['correlated_mer_db'] < clipped['mer_db']+5
    assert clipped['uncorrelated_mer_db'] > clipped['mer_db']+1
    # The same MER from noise alone carries no correlated error and no compression.
    snr = clipped['mer_db']-10*math.log10(SNR_REFERENCE_HZ/BAUD)
    noisy = measure(rig_path(X, snr_db=snr))
    assert noisy['mer_db'] == pytest.approx(clipped['mer_db'], abs=.3)
    assert quiet(noisy) and not noisy['compression']['detected']


def test_peer_free_noise_over_clipping_shows_both():
    r = measure(np.clip(rig_path(X, snr_db=10), -.2, .2))
    assert r['compression']['detected']
    assert r['uncorrelated_mer_db'] < r['correlated_mer_db']-10
    assert r['mer_db'] == pytest.approx(r['uncorrelated_mer_db'], abs=.5)


@pytest.mark.parametrize(('profile', 'mer_db'), [('ideal/1', 62.8), ('data-wide/1', 24.3), ('ssb-narrow/1', 23.4)])
def test_peer_free_front_end_figure_is_stable(profile, mer_db):
    whole = measure(rig_path(X, profile, profile))
    assert whole['mer_db'] == pytest.approx(mer_db, abs=.1)
    tx, rx = (audio_mer.front_end.Station(audio_mer.front_end.resolve(profile)) for _ in 'ab')
    cuts = np.cumsum([1, 479, 4801, 37, 96000])
    pieces = [rx.rx(tx.tx(piece)) for piece in np.split(X, cuts)]
    assert measure(np.concatenate(pieces)) == whole


def shifted(x, hz=0., radians=0.):
    return np.real(hilbert(x)*np.exp(1j*(2*np.pi*hz*np.arange(len(x))/RATE+radians)))


def drifting(x, hz):
    """A carrier offset that moves by hz from the first sample of x to the last."""
    t = np.arange(len(x))/RATE
    return np.real(hilbert(x)*np.exp(1j*np.pi*hz*t**2/t[-1]))


@pytest.mark.parametrize('hz', [.01, .1, .3])
def test_peer_free_phase_track_follows_carrier_drift(hz):
    # Drift is read across the first and last phase blocks; the wander is a
    # parabola's RMS departure from its best line over that span.
    span = (audio_mer.DATA//audio_mer.BLOCK-1)*audio_mer.BLOCK/BAUD
    rate = np.pi*hz/(len(X)/RATE)
    r = measure(drifting(X, hz))
    assert r['mer_db'] > 60 and r['uncorrelated_mer_db'] > 60
    assert r['recovery']['carrier_drift_hz'] == pytest.approx(hz*span/(len(X)/RATE), rel=.02)
    assert r['recovery']['phase_wander_rms_deg'] == pytest.approx(math.degrees(rate*span**2/(6*math.sqrt(5))), rel=.1)
    clipped = measure(drifting(np.clip(X, -.2, .2), hz))
    assert clipped['compression']['detected']
    noisy = measure(drifting(rig_path(X, snr_db=10), hz))
    assert noisy['uncorrelated_snr_db'] == pytest.approx(10, abs=.25)
    assert quiet(noisy) and not noisy['compression']['detected']


@pytest.mark.parametrize('snr_db', [-2, 5, 20])
def test_peer_free_phase_wander_excludes_noise(snr_db):
    assert measure(rig_path(X, snr_db=snr_db))['recovery']['phase_wander_rms_deg'] < .5


@pytest.mark.parametrize(('profile', 'mer_db'), [('data-wide/1', 60.3), ('ssb-narrow/1', 55.2)])
def test_peer_free_static_filter_isi_is_equalized_not_tracked(profile, mer_db):
    """Both stations' IF filters alone: MER no lower than with a fixed carrier phase."""
    p = audio_mer.front_end.PROFILES[profile]['filter']
    y = audio_mer.front_end.Filter(p).process(audio_mer.front_end.Filter(p).process(X))
    assert measure(y)['mer_db'] > mer_db-.5


def test_peer_free_recovery_undoes_carrier_offset_across_the_search():
    floor = measure(X)['mer_db']-1
    for hz in np.arange(-48, 48.25, .5):
        r = measure(shifted(X, hz))
        assert r['mer_db'] > floor, hz
        assert r['recovery']['carrier_offset_hz'] == pytest.approx(hz, abs=.01)
        assert abs(r['recovery']['clock_ppm']) < 1, hz


@pytest.mark.parametrize(('name', 'path', 'ppm', 'hz'), [
    ('gain, delay and inversion', lambda x: -.01*np.r_[np.zeros(12345), x, np.zeros(999)], 0, 0),
    ('carrier phase', lambda x: shifted(x, radians=2.), 0, 0),
    ('clock +1000 ppm', lambda x: resample_poly(x, 1001, 1000), 1000, -1.5),
    ('clock -1000 ppm', lambda x: resample_poly(x, 999, 1000), -1000, 1.5),
    ('clock -250 ppm', lambda x: resample_poly(x, 4000, 4001), -250, .375),
    ('clock +1000 ppm, carrier +48 Hz', lambda x: shifted(resample_poly(x, 1001, 1000), 48), 1000, 46.5),
    ('clock -1000 ppm, carrier -48 Hz', lambda x: shifted(resample_poly(x, 999, 1000), -48), -1000, -46.5),
])
def test_peer_free_recovery_undoes_path_offsets(name, path, ppm, hz):
    r = measure(path(X))
    assert r['mer_db'] > 58, name
    assert r['recovery']['clock_ppm'] == pytest.approx(ppm, abs=1)
    assert r['recovery']['carrier_offset_hz'] == pytest.approx(hz, abs=.01)


def test_peer_free_capture_at_another_rate_is_resampled(tmp_path):
    wav, y = tmp_path / 'capture.wav', resample_poly(X, 147, 160)
    wavfile.write(wav, 44100, np.c_[y, np.zeros_like(y)].astype(np.float32))
    out = tmp_path / 'receipt.json'
    assert main([str(wav), '--out', str(out)]) == 0
    receipt = json.loads(out.read_text())
    assert receipt['source']['rate'] == 44100 and receipt['mer_db'] > 55


def test_peer_free_absent_signal_is_refused(tmp_path, capsys):
    for x in (.1*np.random.default_rng(3).standard_normal(len(X)), np.zeros(len(X)), X[:100]):
        with pytest.raises(ValueError, match='no test signal'):
            measure(x)
    wav = tmp_path / 'short.wav'
    wavfile.write(wav, RATE, X[:len(X)//2].astype(np.float32))
    assert main([str(wav)]) == 2
    assert 'closing marker' in capsys.readouterr().err
