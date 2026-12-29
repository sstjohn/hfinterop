# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run the voice test: synthesize the script, send it through each pair and the channel, recognize and score it."""
from dataclasses import replace
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import tomllib

import numpy as np
from scipy import signal
from scipy.io import wavfile

from interop_channel import PRESETS, Channel, ChannelSpec, environment, spec_dict
from interop_kit import sha256
from voice import score, script, sources
from voice.ssb import analytic

SCHEMA = 'hfinterop.voice/1'
ENDPOINT_SCHEMA = 'hfinterop.voice-endpoint/1'
HERE = Path(__file__).resolve().parent
RATE = 48000
SPEECH_RATE = 16000
# Equal peak envelope power: every transmitter's envelope peaks where the channel's 0.12 RMS reference sine's does,
# so a condition's SNR is that sine's SNR in 2,500 Hz.
PEAK = .12*math.sqrt(2)
LEVEL = ('equal peak: transmit audio scaled so its envelope, the magnitude of its analytic signal at 48 kHz, peaks at '
         '0.12*sqrt(2), the reference sine\'s; papr_db is that envelope\'s peak over its RMS')
METHOD = ('SNR is measured against a sine at the shared envelope peak, in 2,500 Hz: a peak-power SNR, '
          'not directly comparable with average-power SNRs elsewhere. PAPR is the envelope\'s; '
          'inserted counts recognized words beyond the script, per script word, so WER can pass 1.')
LEAD_S, TAIL_S, GAP_S = .5, .5, .6
SPEECH_PEAK = 10**(-1/20)
VOICES = ('3922', '6544', '6701', '3274')
SYNTHESIS = dict(noise_scale=0., noise_w_scale=0., threads=1)
RECOGNIZER_ARGS = ('-t', '2', '-l', 'en', '-nf', '-np', '-nt', '-otxt')
HARNESS = ('running.py', 'score.py', 'script.py', 'sources.py', 'tts_worker.py', 'ssb.py')


def endpoints(extra=()):
    found = {}
    for path in [*sorted(HERE.glob('*.toml')), *map(Path, extra)]:
        declared = tomllib.loads(path.read_text())
        if declared.get('schema') != ENDPOINT_SCHEMA:
            continue
        if declared['name'] in found:
            raise ValueError(f'{path}: endpoint {declared["name"]} is declared twice')
        if declared['rx'].get('output', 'wav') not in ('wav', 'text'):
            raise ValueError(f'{path}: rx output must be wav or text')
        found[declared['name']] = dict(declared, path=str(path), sha256=sha256(path))
    return found


def condition(text):
    """clean, or MODEL@SNR: awgn/1@6, watterson-poor-midlat/1@10."""
    if text == 'clean':
        return dict(name=text, model='awgn/1', noise_enabled=False, snr_db=20.)
    model, _, snr = text.partition('@')
    if model not in ('awgn/1', *PRESETS) or not snr:
        raise ValueError(f'unknown condition {text!r}: use clean or MODEL@SNR with awgn/1 or a Watterson preset')
    return dict(name=text, model=model, noise_enabled=True, snr_db=float(snr))


def deterministic(c):
    """A channel with neither noise nor fading gives every replicate the same samples."""
    return not c['noise_enabled'] and c['model'] not in PRESETS


def read(path, rate):
    found, x = wavfile.read(path)
    if x.ndim > 1:
        x = x[:, 0]
    return resample(x.astype(float)/32768 if x.dtype.kind == 'i' else x.astype(float), found, rate)


def full_scale(path):
    """Samples at full scale: clipped by the transmitter, or to be when read as integers."""
    _, pcm = wavfile.read(path)
    if pcm.dtype.kind == 'f':
        return int(np.count_nonzero(np.abs(pcm) >= 1))
    # Integer full scale is asymmetric: +32767 reads as just under 1.
    return int(np.count_nonzero((pcm == np.iinfo(pcm.dtype).max) | (pcm == np.iinfo(pcm.dtype).min)))


def resample(x, rate, target):
    g = math.gcd(rate, target)
    return signal.resample_poly(x, target//g, rate//g) if rate != target else np.asarray(x, float)


def write(path, x, rate):
    path.parent.mkdir(parents=True, exist_ok=True)
    pcm = np.clip(np.round(np.asarray(x)*32768), -32768, 32767).astype(np.int16)
    wavfile.write(path, rate, pcm)
    return dict(sha256=sha256(path), clipped=int(np.count_nonzero(np.abs(x) >= 1)))


def command(argv, **values):
    values = dict(python=sys.executable, kit=str(HERE), cache=str(sources.cache()), **{k: str(v) for k, v in values.items()})
    return [re.sub(r'\{(\w+)\}', lambda m: values[m.group(1)], word) for word in argv]


def call(argv, what):
    done = subprocess.run(argv, capture_output=True, text=True, timeout=3600)
    if done.returncode:
        raise RuntimeError(f'{what} failed ({done.returncode}): {done.stderr.strip()[-400:]}')


def synthesize(out, voices, lines):
    """One clean 16 kHz WAV per voice and over: its sentences with gaps between, peaking at -1 dBFS."""
    config = json.loads((sources.path('piper-model').parent / f'{sources.path("piper-model").name}.json').read_text())
    speaker = config['speaker_id_map']
    if unknown := [v for v in voices if v not in speaker]:
        raise ValueError(f'unknown voice {", ".join(unknown)}: use a LibriTTS-R reader ID of the Piper voice')
    work = Path(tempfile.mkdtemp(dir=out))
    jobs, wavs = [], {}
    for voice in voices:
        for i, sentence in enumerate(lines):
            wav = work / f'{voice}-{i}.wav'
            jobs.append(dict(speaker=speaker[voice], text=script.text(sentence['parts']), out=str(wav)))
            wavs.setdefault((voice, sentence['over']), []).append(wav)
    job = work / 'job.json'
    job.write_text(json.dumps(dict(model=str(sources.path('piper-model')), config=str(sources.path('piper-model')) + '.json',
                                   lines=jobs, **SYNTHESIS)))
    call([str(sources.path('piper-python')), '-I', str(HERE / 'tts_worker.py'), str(job)], 'speech synthesis')
    clean = {}
    for (voice, over), parts in wavs.items():
        gap = np.zeros(int(GAP_S*SPEECH_RATE))
        x = np.concatenate([piece for wav in parts for piece in (read(wav, SPEECH_RATE), gap)][:-1])
        path = out / 'clean' / voice / f'over{over}.wav'
        write(path, x*SPEECH_PEAK/np.max(np.abs(x)), SPEECH_RATE)
        clean[voice, over] = path
    shutil.rmtree(work)
    return clean


def recognize(paths):
    """Transcripts of 16 kHz WAVs, in one recognizer run."""
    if not paths:
        return {}
    argv = [str(sources.path('whisper-cli')), '-m', str(sources.path('whisper-model')), *RECOGNIZER_ARGS]
    for path in paths:
        argv += ['-f', str(path)]
    call(argv, 'recognizer')
    texts = {}
    for path in paths:
        text = Path(f'{path}.txt')
        texts[path] = ' '.join(text.read_text().split())
        text.unlink()
    return texts


def channel(x, rate, spec):
    """Transmit audio at rate through the channel at equal peak, as 48 kHz receive audio, with the levels and receipt."""
    y = resample(x, rate, RATE)
    envelope = np.abs(analytic(y))
    peak = float(np.max(envelope))
    if not peak:
        raise ValueError('transmitter sent silence')
    y, envelope = y*PEAK/peak, envelope*PEAK/peak
    levels = dict(rms=float(np.sqrt(np.mean(y**2))), peak=PEAK, envelope_rms=float(np.sqrt(np.mean(envelope**2))))
    levels['papr_db'] = 20*math.log10(PEAK/levels['envelope_rms'])
    padded = np.concatenate([np.zeros(int(LEAD_S*RATE)), y, np.zeros(int(TAIL_S*RATE))])
    link = Channel(replace(spec, horizon_samples=len(padded)))
    received = link.process(padded)
    receipt = link.receipt()
    receipt.pop('environment')
    return received, levels, receipt


def signal_start_s(spec):
    return LEAD_S + spec.first_path_delay_samples/RATE


def events_of(path, start):
    try:
        events = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return None
    for entry in (*events.get('sync', ()), *events.get('text', ())):
        entry['after_signal_s'] = round(entry['at_s'] - start, 3)
    return events


def text_channel(events, station):
    decoded = [e for e in events.get('text', ()) if e['text'].strip().upper() == station]
    return dict(decoded=bool(decoded), first_after_signal_s=decoded[0]['after_signal_s'] if decoded else None,
                other=[e['text'] for e in events.get('text', ()) if e['text'].strip().upper() != station])


def first_sync(events):
    gained = [e['after_signal_s'] for e in events.get('sync', ()) if e['in_sync']]
    return gained[0] if gained else None


def run(out, pairs, conditions, voices=VOICES, limit=None, replicates=1, seed='0'*32, extra=()):
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise ValueError(f'{out} is not empty')
    out.mkdir(parents=True, exist_ok=True)
    declared = endpoints(extra)
    for tx, rx in pairs:
        for name in (tx, rx):
            if name not in declared:
                raise ValueError(f'unknown endpoint {name}; declared: {", ".join(sorted(declared))}')
    setups = {name: sources.prepared(name) for name in
              sorted({'piper', 'whisper', *(declared[n]['setup'] for p in pairs for n in p if 'setup' in declared[n])})}
    conditions = [condition(c) for c in conditions]
    lines = script.sentences(limit)
    overs = sorted({s['over'] for s in lines})
    by_over = {o: [s for s in lines if s['over'] == o] for o in overs}
    station = {s['over']: s['station'] for s in lines}

    clean = synthesize(out, voices, lines)
    trials = [dict(pair='clean speech', condition='none', voice=v, over=o, replicate=0, speech=clean[v, o])
              for v in voices for o in overs]
    transmitted = {}
    for tx, rx in pairs:
        send, hear = declared[tx], declared[rx]
        for v in voices:
            for o in overs:
                if (tx, v, o) not in transmitted:
                    speech = out / 'tx' / tx / v / f'speech{o}.wav'
                    write(speech, read(clean[v, o], send['tx']['speech_rate']), send['tx']['speech_rate'])
                    modem = out / 'tx' / tx / v / f'over{o}.wav'
                    call(command(send['tx']['command'], speech=speech, modem=modem, callsign=station[o], endpoint=send['path']),
                         f'{tx} transmit')
                    rate, _ = wavfile.read(modem)
                    transmitted[tx, v, o] = (read(modem, rate), rate, dict(sha256=sha256(modem), clipped=full_scale(modem)))
                x, rate, sent = transmitted[tx, v, o]
                for c in conditions:
                    for r in range(1 if deterministic(c) else replicates):
                        spec = ChannelSpec(model=c['model'], noise_enabled=c['noise_enabled'], snr_db=c['snr_db'],
                                           root_seed_hex=seed, realization_group=f'voice/{v}/over{o}', replicate=r)
                        received, levels, receipt = channel(x, rate, spec)
                        where = out / 'rx' / f'{tx}-{rx}' / c['name'].replace('/', '_') / f'r{r}' / v
                        modem_rate = hear['rx']['modem_rate']
                        heard = write(where / f'modem{o}.wav', resample(received, RATE, modem_rate), modem_rate)
                        trial = dict(pair=f'{tx}->{rx}', condition=c['name'], voice=v, over=o, replicate=r,
                                     station=station[o], tx=sent, levels=levels, channel=receipt,
                                     rx_in=heard)
                        produced = where / (f'speech{o}.wav' if hear['rx'].get('output', 'wav') == 'wav' else f'text{o}.txt')
                        events = where / f'events{o}.json'
                        call(command(hear['rx']['command'], endpoint=hear['path'], modem=where / f'modem{o}.wav', speech=produced,
                                     text=produced, events=events), f'{rx} receive')
                        if (found := events_of(events, signal_start_s(spec))) is not None:
                            trial['events'] = found
                        if produced.suffix == '.txt':
                            trial['transcript'] = ' '.join(produced.read_text().split())
                        else:
                            trial['speech'] = where / f'heard{o}.wav'
                            write(trial['speech'], read(produced, SPEECH_RATE), SPEECH_RATE)
                        trials.append(trial)

    texts = recognize([t['speech'] for t in trials if 'transcript' not in t])
    for t in trials:
        if 'transcript' not in t:
            t['transcript'] = texts[t['speech']]
            t['speech_sha256'] = sha256(t['speech'])
            t['speech'] = str(Path(t['speech']).relative_to(out))
        t['score'] = score.score(by_over[t['over']], t['transcript'])
        if t['pair'] != 'clean speech':
            hear = declared[t['pair'].split('->')[1]]['rx']
            if hear.get('sync'):
                t['sync_after_signal_s'] = first_sync(t.get('events', {}))
            if hear.get('text_channel'):
                t['text_channel'] = text_channel(t.get('events', {}), t['station'])

    with (out / 'trials.jsonl').open('w') as stream:
        for t in trials:
            stream.write(json.dumps(t, sort_keys=True) + '\n')
    result = dict(
        schema=SCHEMA,
        harness={p: sha256(HERE / p) for p in HARNESS},
        setup=setups,
        endpoints={n: declared[n] for n in sorted({n for p in pairs for n in p})},
        script=script.describe(),
        selection=dict(sentences=len(lines), overs=overs, voices=list(voices), replicates=replicates, seed=seed),
        synthesis=dict(SYNTHESIS, gap_s=GAP_S, peak_dbfs=-1, rate=SPEECH_RATE),
        recognizer=dict(args=list(RECOGNIZER_ARGS), rate=SPEECH_RATE),
        level=LEVEL, lead_s=LEAD_S, tail_s=TAIL_S,
        conditions=[dict(c, replicates=1 if deterministic(c) else replicates, channel=spec_dict(ChannelSpec(model=c['model'], noise_enabled=c['noise_enabled'],
                                                           snr_db=c['snr_db'], root_seed_hex=seed,
                                                           realization_group='voice/VOICE/overN')))
                    for c in conditions],
        channel_environment=environment(),
        trials_sha256=sha256(out / 'trials.jsonl'),
        summary=summarize(trials))
    (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def spread(values):
    return dict(n=len(values), mean=statistics.fmean(values), sd=statistics.stdev(values) if len(values) > 1 else 0.,
                min=min(values), max=max(values))


def summarize(trials):
    """Per pair and condition: WER pooled within each voice and replicate, then its spread across them."""
    rows = []
    for key in dict.fromkeys((t['pair'], t['condition']) for t in trials):
        group = [t for t in trials if (t['pair'], t['condition']) == key]
        units = {}
        for t in group:
            unit = units.setdefault((t['voice'], t['replicate']), [0, 0])
            unit[0] += t['score']['errors']
            unit[1] += t['score']['reference_words']
        fields = {}
        for t in group:
            for kind, f in t['score']['fields'].items():
                total = fields.setdefault(kind, dict(count=0, errors=0))
                total['count'] += f['count']
                total['errors'] += f['errors']
        row = dict(pair=key[0], condition=key[1], overs=len(group),
                   wer=spread([e/n for e, n in units.values()]),
                   wer_by_unit={f'{v}/r{r}': e/n for (v, r), (e, n) in units.items()}, fields=fields)
        row['insertions'] = dict(count=sum(t['score']['insertions'] for t in group),
                                 per_word=sum(t['score']['insertions'] for t in group)/sum(n for _, n in units.values()))
        if levels := [t['levels']['papr_db'] for t in group if 'levels' in t]:
            row['papr_db'] = spread(levels)
        synced = [t['sync_after_signal_s'] for t in group if 'sync_after_signal_s' in t]
        if synced:
            got = [s for s in synced if s is not None]
            row['sync'] = dict(overs=len(synced), never=len(synced)-len(got),
                               median_s=statistics.median(got) if got else None,
                               min_s=min(got, default=None), max_s=max(got, default=None))
        if any('text_channel' in t for t in group):
            texts = [t['text_channel'] for t in group]
            times = [x['first_after_signal_s'] for x in texts if x['decoded']]
            row['text_callsign'] = dict(overs=len(texts), decoded=len(times), wrong=sum(len(x['other']) for x in texts),
                                        median_s=statistics.median(times) if times else None)
        row['replicates'] = len({t['replicate'] for t in group})
        rows.append(row)
    return rows


def table(summary, endpoints=None):
    lines = [('pair', 'condition', 'WER mean', 'sd', 'range', 'n', 'inserted', 'callsigns', 'reports', 'text callsign',
              'synced', 'sync s', 'PAPR dB')]
    notes = []
    for row in summary:
        w, f, text, sync = row['wer'], row['fields'], row.get('text_callsign'), row.get('sync')
        errors = {k: f'{f[k]["errors"]}/{f[k]["count"]}' if k in f else '-' for k in ('callsign', 'report')}
        none = '-' if row['pair'] == 'clean speech' else 'n/a'
        lines.append((row['pair'], row['condition'], f'{w["mean"]:.3f}', f'{w["sd"]:.3f}', f'{w["min"]:.3f}-{w["max"]:.3f}',
                      str(w['n']), f'{row["insertions"]["per_word"]:.3f}', errors['callsign'], errors['report'],
                      f'{text["decoded"]}/{text["overs"]}' if text else none,
                      f'{sync["overs"]-sync["never"]}/{sync["overs"]}' if sync else none,
                      f'{sync["median_s"]:.2f}' if sync and sync['median_s'] is not None else '-',
                      f'{row["papr_db"]["mean"]:.1f}' if 'papr_db' in row else '-'))
        if row['condition'] != 'none' and deterministic(condition(row['condition'])) and row['replicates'] == 1:
            notes.append(row['condition'])
    widths = [max(len(r[i]) for r in lines) for i in range(len(lines[0]))]
    text = METHOD + '\n' + '\n'.join('  '.join(c.ljust(w) for c, w in zip(r, widths)).rstrip() for r in lines)
    for name in dict.fromkeys(notes):
        text += f'\n{name}: no noise or fading, so one replicate; n counts voices only.'
    for name, declared in (endpoints or {}).items():
        if processing := declared['tx'].get('processing'):
            text += f'\n{name}: ' + ', '.join(f'{k} {v}' for k, v in processing.items())
    return text
