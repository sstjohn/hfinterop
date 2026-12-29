# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Voice test harness: script, scoring, channel levels, the endpoint seam and receipts, without peers."""
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tomllib

import numpy as np
import pytest
from scipy import signal
from scipy.io import wavfile

from interop_channel import ChannelSpec
from interop_kit import sha256
from voice import running, score, script, sources

FAKE = '''
import json, shutil, sys
mode = sys.argv[1]
if mode == 'tx':
    shutil.copy(sys.argv[2], sys.argv[3])
    open(sys.argv[3] + '.callsign', 'w').write(sys.argv[4])
else:
    open(sys.argv[3], 'w').write({text!r})
    json.dump(dict(sync=[dict(at_s=0.6, in_sync=False), dict(at_s=0.85, in_sync=True)], text=[dict(at_s=2.55, text='Q9ZZZ'), dict(at_s=3.0, text={call!r})]),
              open(sys.argv[4], 'w'))
'''


def test_peer_free_callsigns_are_q_series_and_fixed():
    calls = script.callsigns(200)
    assert len(set(calls)) == 200 and all(re.fullmatch('Q[0-9][A-Z]{2,3}', c) for c in calls)
    assert script.callsigns(4) == ['Q6YG', 'Q0ZSB', 'Q6DRM', 'Q5DVO']


def test_peer_free_script_is_forty_sentences_in_eight_overs():
    lines = script.sentences()
    assert len(lines) == 40 and [s['over'] for s in lines] == [i // 5 for i in range(40)]
    for s in lines:
        assert isinstance(s['parts'], tuple)
    kinds = {p.kind for s in lines for p in s['parts'] if isinstance(p, script.Field)}
    assert kinds == {'callsign', 'report', 'name', 'place'}
    for over in script.overs():
        spoken = ' '.join(script.text(parts) for parts in over['sentences'])
        assert script.Field('callsign', over['station']).spoken() in spoken
    assert script.describe()['sha256'] == script.describe()['sha256'] and script.sentences(6)[-1]['over'] == 1


@pytest.mark.parametrize('heard', ['59', '5-9', 'fifty-nine', 'Five nine', 'five, nine'])
def test_peer_free_reports_fold_to_digits(heard):
    assert score.normalize(heard) == ['5', '9']


def test_peer_free_callsigns_fold_to_phonetics():
    spoken = script.Field('callsign', 'Q3FBX').spoken()
    assert spoken == 'Quebec, three, Foxtrot, Bravo, X-ray'
    expected = ['quebec', '3', 'foxtrot', 'bravo', 'xray']
    assert score.normalize(spoken) == score.normalize('Q3FBX') == score.normalize('Quebec 3 Foxtrot Bravo X Ray') == expected
    assert score.normalize('Gulf Alpha Juliet, ten meters, seventy-three') == ['golf', 'alfa', 'juliett', '1', '0', 'meters', '7', '3']
    assert score.normalize("You're 5'9\", it's cold") == ['you', 'are', '5', '9', 'it', 'is', 'cold']


def test_peer_free_score_counts_words_and_fields():
    lines = script.sentences(7)[5:7]
    reference = ' '.join(script.text(s['parts']) for s in lines)
    exact = score.score(lines, reference)
    assert exact['wer'] == 0 and exact['fields']['report'] == dict(count=1, errors=0, missed=[])
    assert exact['fields']['callsign']['count'] == 2
    wrong = score.score(lines, reference.replace('five nine', 'five seven').replace('Bravo', 'Bravo Bravo', 1))
    assert wrong['substitutions'] == 1 and wrong['insertions'] == 1 and wrong['errors'] == 2
    assert wrong['fields']['report']['missed'] == ['59'] and wrong['fields']['callsign']['errors'] == 1
    assert score.score(lines, '')['wer'] == 1


def test_peer_free_conditions():
    assert running.condition('clean') == dict(name='clean', model='awgn/1', noise_enabled=False, snr_db=20.)
    assert running.condition('watterson-poor-midlat/1@10')['snr_db'] == 10
    for bad in ('awgn/1', 'rayleigh/1@3', 'awgn@3'):
        with pytest.raises(ValueError):
            running.condition(bad)


def spec(**changes):
    return ChannelSpec(**dict(dict(model='awgn/1', snr_db=10., root_seed_hex='ab'*16, realization_group='voice/test/over0'), **changes))


@pytest.mark.parametrize('scale', [.01, 1.])
def test_peer_free_transmitters_meet_the_channel_at_equal_peak(scale):
    t = np.arange(8000)/8000
    # Tapered so the envelope has no step to ring at.
    x = scale*np.sin(2*np.pi*1000*t)*np.concatenate([signal.windows.tukey(4000, .05), np.zeros(4000)])
    received, levels, receipt = running.channel(x, 8000, spec())
    # A sine's envelope is flat, so half a second of it in a second is 3 dB, not the waveform's 6.
    assert levels['peak'] == running.PEAK and math.isclose(levels['papr_db'], 10*math.log10(2), abs_tol=.2)
    assert receipt['schema'] == 'hfinterop.channel/1' and 'environment' not in receipt
    assert math.isclose(receipt['levels']['tx']['peak'], running.PEAK, rel_tol=.01)
    assert len(received) == 48000 + int((running.LEAD_S + running.TAIL_S)*48000)
    again, _, _ = running.channel(x, 8000, spec())
    other, _, _ = running.channel(x, 8000, spec(replicate=1))
    assert np.array_equal(received, again) and not np.array_equal(received, other)
    quiet, _, clean = running.channel(x, 8000, spec(noise_enabled=False))
    assert clean['levels']['noise']['energy'] == 0
    start = int(running.signal_start_s(spec())*48000)
    assert np.max(np.abs(quiet[:start-200])) < 1e-3 < np.max(np.abs(quiet[start:start+4800]))


def test_peer_free_ssb_transmitter_keeps_the_voice_band_without_clipping(tmp_path):
    rate, t = 16000, np.arange(16000)/16000
    for hz in (100, 4000):
        both = 16000*np.sin(2*np.pi*1000*t) + 16000*np.sin(2*np.pi*hz*t)
        wavfile.write(tmp_path / 'in.wav', rate, np.round(both).astype(np.int16))
        subprocess.run([sys.executable, str(running.HERE / 'ssb.py'), 'tx', str(tmp_path / 'in.wav'), str(tmp_path / 'out.wav')], check=True)
        _, y = wavfile.read(tmp_path / 'out.wav')
        spectrum = np.abs(np.fft.rfft(y[4000:].astype(float)))**2
        kept, outside = (spectrum[round(f*len(y[4000:])/rate)-3:round(f*len(y[4000:])/rate)+4].sum() for f in (1000, hz))
        assert outside < .01*kept
        assert np.max(np.abs(y)) == round(32767*10**(-1/20))


def voiced(seed, rate=16000, seconds=4):
    """Vowel-like syllables: a gliding 120 Hz pulse train through three formants, four syllables a second at levels 0 to 20 dB down."""
    t = np.arange(rate*seconds)/rate
    pulses = np.diff(np.floor(np.cumsum(120 + 20*np.sin(np.pi*t))/rate), prepend=0)
    x = sum(signal.lfilter([1], [1, -2*math.exp(-math.pi*bw/rate)*math.cos(2*math.pi*f/rate), math.exp(-2*math.pi*bw/rate)], pulses)
            for f, bw in ((600, 80), (1400, 120), (2400, 160)))
    levels = 10**(np.random.default_rng(seed).uniform(-20, 0, 4*seconds)/20)
    return x*np.repeat(levels, rate//4)*np.sin(4*np.pi*t)**2


def transmitted(tmp_path, x, rate, *extra):
    wavfile.write(tmp_path / 'in.wav', rate, np.round(x*20000/np.max(np.abs(x))).astype(np.int16))
    subprocess.run([sys.executable, str(running.HERE / 'ssb.py'), 'tx', str(tmp_path / 'in.wav'), str(tmp_path / 'out.wav'), *extra],
                   check=True)
    return wavfile.read(tmp_path / 'out.wav')[1]


@pytest.mark.parametrize('seed', [1, 2, 3])
def test_peer_free_processed_ssb_peaks_without_clipping_or_splatter(tmp_path, seed):
    papr = {}
    for name, extra in (('unprocessed', ()), ('processed', (str(running.HERE / 'ssb-processed.toml'),))):
        y = transmitted(tmp_path, voiced(seed), 16000, *extra)
        assert np.max(np.abs(y)) == round(32767*10**(-1/20)) and running.full_scale(tmp_path / 'out.wav') == 0
        _, levels, _ = running.channel(y/32768, 16000, spec(noise_enabled=False))
        papr[name] = levels['papr_db']
        spectrum = np.abs(np.fft.rfft(y.astype(float)))**2
        assert spectrum[np.fft.rfftfreq(len(y), 1/16000) > 3400].sum() < 1e-3*spectrum.sum()
    assert papr['processed'] < 10 < 15 < papr['unprocessed']


def test_peer_free_compressor_cuts_loud_speech_by_its_ratio_with_its_attack_and_release():
    from voice import ssb
    t = np.arange(16000)/16000
    y = ssb.compress(np.sin(2*np.pi*1000*t)*np.where((t >= .25) & (t < .5), 1., .01), 16000,
                     attack_ms=1, release_ms=50, threshold_db=-30, ratio=4)
    level = lambda a, b: 20*math.log10(np.sqrt(np.mean(y[int(a*16000):int(b*16000)]**2)))
    quiet, loud = level(.2, .25), level(.4, .5)
    # 40 dB in, below threshold to 30 dB over it: 30/4 over it out.
    assert math.isclose(loud - quiet, 40 - 30*(1 - 1/4), abs_tol=1)
    assert abs(level(.255, .26) - loud) < 1
    assert level(.505, .51) < quiet - 15


def test_peer_free_three_clip_passes_take_back_the_overshoot_of_one(tmp_path):
    from voice import ssb
    processing = tomllib.loads((running.HERE / 'ssb-processed.toml').read_text())['tx']['processing']
    envelope_papr = lambda y: 20*math.log10(np.max(np.abs(ssb.analytic(y)))/np.sqrt(np.mean(np.abs(ssb.analytic(y))**2)))
    x = voiced(1)*1000
    once, thrice = (envelope_papr(ssb.transmit(x, 16000, dict(processing, passes=n)).astype(float)) for n in (1, processing['passes']))
    assert processing['passes'] == 3 and thrice < once - .5


def test_peer_free_envelope_does_not_wrap_round_the_over():
    from voice import ssb
    burst = np.zeros(16000)
    burst[:1600] = np.sin(2*np.pi*1000*np.arange(1600)/16000)
    assert np.max(np.abs(ssb.analytic(burst))[-160:]) < 1e-3 < np.max(np.abs(signal.hilbert(burst))[-160:])


def test_peer_free_clip_passes_keep_the_over_aligned_and_whole():
    from voice import ssb
    t = np.arange(16000)/16000
    y = np.abs(ssb.analytic(ssb.clip(np.sin(2*np.pi*1000*t)*(t >= .5), 16000, clip_db=6, passes=3)))
    assert abs(np.argmax(y > y.max()/2)/16000 - .5) < .001
    assert np.sqrt(np.mean(y[-160:]**2)) > .9*np.sqrt(np.mean(y[12000:14000]**2))


def test_peer_free_processing_comes_from_the_endpoint_run(tmp_path, offline):
    from voice import ssb
    gentle = tmp_path / 'gentle.toml'
    gentle.write_text((running.HERE / 'ssb-processed.toml').read_text().replace('"ssb-processed"', '"ssb-gentle"')
                      .replace('clip_db = 15', 'clip_db = 3').replace('passes = 3', 'passes = 1'))
    out = tmp_path / 'run'
    running.run(out, [('ssb-processed', 'ssb'), ('ssb-gentle', 'ssb')], ['clean'], voices=('3922',), limit=5, extra=[gentle])
    speech = wavfile.read(out / 'tx' / 'ssb-gentle' / '3922' / 'speech0.wav')[1].astype(float)
    sent = {name: wavfile.read(out / 'tx' / name / '3922' / 'over0.wav')[1] for name in ('ssb-processed', 'ssb-gentle')}
    applied = ssb.transmit(speech, 16000, tomllib.loads(gentle.read_text())['tx']['processing'])
    assert np.array_equal(sent['ssb-gentle'], applied) and not np.array_equal(sent['ssb-gentle'], sent['ssb-processed'])


def test_peer_free_processed_ssb_clips_the_envelope_not_the_waveform():
    from voice import ssb
    t = np.arange(16000)/16000
    y = ssb.clip(np.sin(2*np.pi*700*t)*np.minimum(1, 4*t), 16000, clip_db=6, passes=1)[8000:]
    spectrum = np.abs(np.fft.rfft(y))**2
    # A waveform clip squares the tone off, putting its third harmonic in band; an envelope clip only lowers it.
    assert spectrum[2100*len(y)//16000] < 1e-4*spectrum[700*len(y)//16000]
    assert np.max(np.abs(y)) < .6


def test_processed_ssb_lands_in_its_peak_to_average_range(tmp_path):
    try:
        sources.prepared('piper')
    except RuntimeError as e:
        pytest.skip(str(e))
    # Over 0 in one voice: the speech's own pauses and onsets, which synthetic syllables lack.
    speech = running.synthesize(tmp_path, ('6544',), script.sentences(5))['6544', 0]
    papr = {}
    for name, extra in (('unprocessed', ()), ('processed', (str(running.HERE / 'ssb-processed.toml'),))):
        y = transmitted(tmp_path, running.read(speech, 16000), 16000, *extra)
        papr[name] = running.channel(y/32768, 16000, spec(noise_enabled=False))[1]['papr_db']
    assert papr['unprocessed'] > 15 and 6 < papr['processed'] < 10


def test_peer_free_ssb_refuses_silence(tmp_path):
    wavfile.write(tmp_path / 'in.wav', 16000, np.zeros(1600, np.int16))
    done = subprocess.run([sys.executable, str(running.HERE / 'ssb.py'), 'tx', str(tmp_path / 'in.wav'), str(tmp_path / 'out.wav')],
                          capture_output=True, text=True)
    assert done.returncode == 1 and 'holds no signal' in done.stderr and not (tmp_path / 'out.wav').exists()


@pytest.mark.parametrize('pcm,count', [(np.array([32767, -32768, 32766, 0], np.int16), 2),
                                       (np.array([1., -1., .999, 0], np.float32), 2)])
def test_peer_free_full_scale_counts_both_rails(tmp_path, pcm, count):
    wavfile.write(tmp_path / 'tx.wav', 8000, pcm)
    assert running.full_scale(tmp_path / 'tx.wav') == count


def test_peer_free_endpoint_declarations(tmp_path):
    shipped = running.endpoints()
    assert set(shipped) == {'freedv', 'ssb', 'ssb-processed'}
    assert shipped['freedv']['setup'] == 'freedv' and shipped['freedv']['rx']['modem_rate'] == 8000
    twice = tmp_path / 'again.toml'
    twice.write_text((running.HERE / 'ssb.toml').read_text())
    with pytest.raises(ValueError, match='declared twice'):
        running.endpoints([twice])
    odd = tmp_path / 'odd.toml'
    odd.write_text((running.HERE / 'ssb.toml').read_text().replace('"ssb"', '"odd"').replace('output = "wav"', 'output = "mp3"'))
    with pytest.raises(ValueError, match='wav or text'):
        running.endpoints([odd])


def test_peer_free_pins_name_hash_and_licence():
    pins = tomllib.loads((running.HERE / 'pins.toml').read_text())
    for name, pin in pins.items():
        assert pin['license'], name
        for key in ('archive_sha256', 'file_sha256', 'config_sha256'):
            if key in pin:
                assert re.fullmatch('[0-9a-f]{64}', pin[key]), (name, key)
    assert len(pins['rade_c']['model_sha256']) == 4
    lock = (running.HERE / pins['piper']['lock']).read_text()
    assert 'piper-tts==1.9.2' in lock and 'onnxruntime==1.32.0' in lock and '--hash=sha256:' in lock


def test_peer_free_download_checks_the_pinned_hash(tmp_path):
    source = tmp_path / 'source.bin'
    source.write_bytes(b'pinned bytes')
    good = sha256(source)
    assert sources.download(source.as_uri(), good, tmp_path / 'a' / 'got.bin').read_bytes() == b'pinned bytes'
    with pytest.raises(RuntimeError, match='differs from the pin'):
        sources.download(source.as_uri(), '0'*64, tmp_path / 'b' / 'got.bin')
    stale = tmp_path / 'c' / 'got.bin'
    stale.parent.mkdir()
    stale.write_bytes(b'something else')
    with pytest.raises(RuntimeError, match='differs from the pin'):
        sources.download(source.as_uri(), good, stale)


@pytest.mark.parametrize('heard', ['Q6YG', 'Q6 YG', 'Q-6-Y-G', 'q 6 y g', 'Quebec 6 Yankee Golf'])
def test_peer_free_callsigns_in_pieces_fold(heard):
    assert score.normalize(f'this is {heard} is standing by') == ['this', 'is', 'quebec', '6', 'yankee', 'golf', 'is', 'standing', 'by']


@pytest.mark.parametrize('heard,expected', [
    ('Q6 is here', ['quebec', '6', 'is', 'here']),  # a short word is not a suffix
    ('Q6 Y ox', ['quebec', '6', 'yankee', 'ox']),  # letters join a suffix only straight after the digit
    ('Q6 YG ox', ['quebec', '6', 'yankee', 'golf', 'ox']),
])
def test_peer_free_callsign_folding_does_not_swallow_words(heard, expected):
    assert score.normalize(heard) == expected


@pytest.mark.parametrize('heard', ['Q6 is', 'Q6 YB is', 'Q 6 Y is', 'Q-6-Y-C is'])
def test_peer_free_callsign_folding_keeps_errors(heard):
    lines = script.sentences(5)[4:5]
    assert score.score(lines, heard + ' standing by.')['fields']['callsign']['errors'] == 1


def test_peer_free_summary_counts_receivers_that_never_sync():
    trials = [dict(pair='x->y', condition='awgn/1@3', voice=v, over=0, replicate=0, sync_after_signal_s=None,
                   score=dict(errors=1, reference_words=4, insertions=0, fields={})) for v in ('3922', '6701')]
    row, = running.summarize(trials)
    assert row['sync'] == dict(overs=2, never=2, median_s=None, min_s=None, max_s=None)
    assert ' 0/2 ' in running.table([row]) and 'n/a' in running.table([row])


def test_peer_free_unprepared_setup_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv('HFINTEROP_VOICE_CACHE', str(tmp_path))
    with pytest.raises(RuntimeError, match='hfinterop voice setup whisper'):
        sources.prepared('whisper')
    (tmp_path / 'whisper').mkdir()
    (tmp_path / 'whisper' / 'setup.json').write_text(json.dumps(dict(
        schema=sources.SCHEMA, pins={'whisper-cpp': sources.pins()['whisper-cpp']}, products={'model.bin': '0'*64})))
    (tmp_path / 'model.bin').write_bytes(b'changed')
    with pytest.raises(RuntimeError, match='changed since'):
        sources.prepared('whisper')


@pytest.fixture
def offline(tmp_path, monkeypatch):
    """The pipeline with a tone for speech, the reference as the recognizer's answer and a fake second endpoint."""
    def synthesize(out, voices, lines):
        t = np.arange(16000)/16000
        found = {}
        for v in voices:
            for o in sorted({s['over'] for s in lines}):
                path = out / 'clean' / v / f'over{o}.wav'
                running.write(path, .5*np.sin(2*np.pi*700*t), 16000)
                found[v, o] = path
        return found

    reference = {}
    for s in script.sentences(6):
        reference.setdefault(s['over'], []).append(script.text(s['parts']))
    def recognize(paths):
        # Over 0 comes back with one substitution, one deletion and one insertion.
        heard = {0: ' '.join(reference[0]).replace('quiet', 'quite').replace('CQ CQ CQ', 'CQ CQ') + ' over', 1: ' '.join(reference[1])}
        return {p: heard[int(Path(p).stem[-1])] for p in paths}

    monkeypatch.setattr(running, 'synthesize', synthesize)
    monkeypatch.setattr(running, 'recognize', recognize)
    monkeypatch.setattr(sources, 'prepared', lambda name: dict(name=name))
    fake = tmp_path / 'fake.py'
    fake.write_text(FAKE.format(text='This is Q6YG listening.', call=script.callsigns(1)[0]))
    declaration = tmp_path / 'fake.toml'
    declaration.write_text(f'''schema = "hfinterop.voice-endpoint/1"
name = "fake"
describes = "a stand-in that sends speech as it is and answers with fixed text"
[tx]
command = ["{{python}}", "{fake}", "tx", "{{speech}}", "{{modem}}", "{{callsign}}"]
speech_rate = 8000
[rx]
command = ["{{python}}", "{fake}", "rx", "{{modem}}", "{{text}}", "{{events}}"]
modem_rate = 12000
output = "text"
sync = true
text_channel = true
''')
    return declaration


def test_peer_free_second_implementation_plugs_in(tmp_path, offline):
    out = tmp_path / 'run'
    result = running.run(out, [('fake', 'fake'), ('fake', 'ssb'), ('ssb-processed', 'ssb')], ['clean', 'awgn/1@3'],
                         voices=('3922',), limit=6, replicates=2, extra=[offline])
    trials = [json.loads(line) for line in (out / 'trials.jsonl').read_text().splitlines()]
    assert result['trials_sha256'] == sha256(out / 'trials.jsonl')
    assert set(result['endpoints']) == {'fake', 'ssb', 'ssb-processed'} and result['endpoints']['fake']['sha256'] == sha256(offline)
    assert result['setup'] == {'piper': dict(name='piper'), 'whisper': dict(name='whisper')}
    # The clean channel has no noise or fading, so it runs once whatever --replicates says.
    assert len(trials) == 2 + 3*2*(1+2)
    assert (out / 'tx' / 'fake' / '3922' / 'over0.wav.callsign').read_text() == 'Q6YG'
    assert (out / 'tx' / 'fake' / '3922' / 'over1.wav.callsign').read_text() == 'Q0ZSB'
    fake = [t for t in trials if t['pair'] == 'fake->fake']
    for t in fake:
        assert t['transcript'] == 'This is Q6YG listening.' and 'speech' not in t
        assert wavfile.read(out / 'rx' / 'fake-fake' / t['condition'].replace('/', '_') / f'r{t["replicate"]}' / '3922' / f'modem{t["over"]}.wav')[0] == 12000
        assert t['sync_after_signal_s'] == .3
        assert t['text_channel']['other'] == ['Q9ZZZ', *(['Q6YG'] if t['over'] else [])]
        assert t['text_channel']['decoded'] == (t['over'] == 0)
    ssb = [t for t in trials if t['pair'] == 'fake->ssb']
    assert all('events' not in t and 'text_channel' not in t and 'sync_after_signal_s' not in t for t in ssb)
    assert all(t['tx']['clipped'] == 0 for t in trials if 'tx' in t)
    words = [len(score.reference(script.sentences(6)[:5])[0]), len(score.reference(script.sentences(6)[5:])[0])]
    assert [t['score'][k] for t in ssb if t['over'] == 0 for k in ('substitutions', 'deletions', 'insertions')][:3] == [1, 1, 1]
    rows = {(r['pair'], r['condition']): r for r in result['summary']}
    assert math.isclose(rows['clean speech', 'none']['wer']['mean'], 3/sum(words))
    assert math.isclose(rows['fake->ssb', 'awgn/1@3']['wer']['mean'], 3/sum(words))
    assert rows['fake->ssb', 'clean']['wer']['n'] == 1 and rows['fake->ssb', 'awgn/1@3']['wer']['n'] == 2
    row = rows['fake->fake', 'awgn/1@3']
    assert row['wer']['n'] == 2 and row['text_callsign'] == dict(overs=4, decoded=2, wrong=6, median_s=2.45)
    assert row['sync']['never'] == 0
    assert 'sync' not in rows['fake->ssb', 'clean']
    awgn = [t for t in fake if t['condition'] == 'awgn/1@3']
    assert {t['channel']['parameters']['replicate'] for t in awgn} == {0, 1}
    assert all(t['levels']['peak'] == running.PEAK for t in awgn)
    processing = tomllib.loads((running.HERE / 'ssb-processed.toml').read_text())['tx']['processing']
    assert set(processing) == {'attack_ms', 'release_ms', 'threshold_db', 'ratio', 'clip_db', 'passes'}
    assert result['endpoints']['ssb-processed']['tx']['processing'] == processing
    processed = [t['levels']['papr_db'] for t in trials if t['pair'] == 'ssb-processed->ssb']
    assert rows['ssb-processed->ssb', 'clean']['papr_db']['mean'] == processed[0]
    shown = running.table(result['summary'], result['endpoints'])
    assert shown.splitlines()[0] == running.METHOD and 'peak-power SNR' in running.METHOD
    assert 'clean: no noise or fading, so one replicate' in shown
    assert 'ssb-processed: attack_ms 1, release_ms 50, threshold_db -30, ratio 4, clip_db 15, passes 3' in shown
    assert rows['fake->ssb', 'awgn/1@3']['insertions'] == dict(count=2, per_word=1/sum(words))
    ssb_row = next(line for line in shown.splitlines() if line.startswith('fake->ssb') and 'awgn' in line)
    assert ssb_row.split()[-4:-1] == ['n/a', 'n/a', '-'] and ssb_row.split()[6] == f'{1/sum(words):.3f}'
    fake_row = next(line for line in shown.splitlines() if line.startswith('fake->fake') and 'awgn' in line)
    assert fake_row.split()[-4:-1] == ['2/4', '4/4', '0.30']
    processed_row = next(line for line in shown.splitlines() if line.startswith('ssb-processed->ssb') and 'awgn' in line)
    assert processed_row.split()[-1] == f'{processed[0]:.1f}'
    with pytest.raises(ValueError, match='not empty'):
        running.run(out, [('fake', 'fake')], ['clean'], extra=[offline])
    with pytest.raises(ValueError, match='unknown endpoint'):
        running.run(tmp_path / 'other', [('caracara', 'fake')], ['clean'], extra=[offline])
