# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run a plan: encode, measure, decode and score."""
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import hashlib
import json
from multiprocessing import get_context
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

from interop_kit import CAPS, lower_priority, sha256
from weak_signal import analysis, protocol, sources, stats, waveform
from weak_signal.planning import HERE, WRITTEN
from weak_signal.wrapping import REFUSED

SCHEMA = 'hfinterop.weak-signal-result/1'
UNDESCRIBED = 'the written description does not carry this message'
TIMEOUT_S = 120
# The kit's own allowances around the described nominal values.
LIMITS = dict(spacing=.005, symbol=.0005, start_s=.02, duration_s=.02, frequency=.1, bandwidth=1.1)


def argv(command, **values):
    values = dict(python=sys.executable, kit=str(HERE), **{name: str(value) for name, value in values.items()})
    result = []
    for word in command:
        for name, value in values.items():
            if word == f'{{{name}}}':
                word = value
                break
            if name in ('python', 'kit'):
                word = word.replace(f'{{{name}}}', value)
        result.append(word)
    return result


def call(command, cwd, **values):
    try:
        return subprocess.run(argv(command, **values), cwd=cwd, capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f'{values}: no answer within {TIMEOUT_S} s') from error


def bit_string(value, count):
    if value is None or len(value) == count and set(value) <= {'0', '1'}:
        return value
    if len(value) != -(-count // 4):
        raise RuntimeError(f'expected {count} bits, not {value!r}')
    return f'{int(value, 16):0{4 * len(value)}b}'[:count]


def decode(implementation, mode, wav, cwd):
    done = call(implementation['decode']['command'], cwd, mode=mode.name, wav=wav)
    if done.returncode:
        raise RuntimeError(f'{implementation["name"]}: decode exited with status {done.returncode}: {done.stderr[-2000:]}')
    return [dict(bits=bit_string(row['bits'], mode.bits), text=str(row['text']), freq_hz=float(row['freq_hz']),
                 dt_s=float(row['dt_s']), snr_db=float(row['snr_db']), sure=bool(row.get('sure', True)))
            for row in json.loads(done.stdout)]


def written(mode, message):
    bits = protocol.pack(mode, message)
    return bits, protocol.symbols(mode, bits, sources.generator() if mode is protocol.FT8 else None)


def heard_as(sent, text):
    """Whether decoded text is the message, allowing <...> for a callsign the decoder has not heard."""
    words, got = sent.split(), text.split()
    return len(words) == len(got) and all(a == b or b == '<...>' and protocol.bracketed(a) for a, b in zip(words, got))


def compare(mode, measured, freq_hz):
    """The measured quantities that fall outside the written values."""
    checks = dict(
        tones=(measured['tones'], mode.tones, 0), symbol_count=(measured['symbol_count'], mode.symbols, 0),
        spacing_hz=(measured['spacing_hz'], mode.spacing_hz, LIMITS['spacing'] * mode.spacing_hz),
        symbol_s=(measured['symbol_s'], mode.symbol_s, LIMITS['symbol'] * mode.symbol_s),
        start_s=(measured['start_s'], mode.start_s, LIMITS['start_s']),
        duration_s=(measured['duration_s'], mode.duration_s, LIMITS['duration_s']),
        lowest_hz=(measured['lowest_hz'], mode.lowest(freq_hz), LIMITS['frequency'] * mode.spacing_hz))
    outside = {name: dict(measured=value, written=expected) for name, (value, expected, allowed) in checks.items()
               if abs(value - expected) > allowed}
    if measured['bandwidth_hz'] > LIMITS['bandwidth'] * mode.bandwidth_hz:
        outside['bandwidth_hz'] = dict(measured=measured['bandwidth_hz'], written=mode.bandwidth_hz)
    return outside


def tidy(value):
    return round(value, 6) if isinstance(value, float) else value


def exchange(plan, mode, encoder, kind, message, scratch):
    """One message from one encoder, into every decoder on a clean channel."""
    spec, wav = plan['modes'][mode.name], scratch / 'sent.wav'
    row = dict(part='encoding', mode=mode.name, encoder=encoder, message_class=kind, message=message)
    try:
        bits, symbols = written(mode, message)
    except ValueError:
        if encoder == WRITTEN:
            return dict(row, status='not-applicable', reason=UNDESCRIBED)
        bits = symbols = None
    if encoder == WRITTEN:
        waveform.write(wav, waveform.synthesize(mode, symbols, spec['freq_hz']))
    else:
        side = named(plan, encoder)['encode']
        done = call(side['command'], scratch, message=message, mode=mode.name, freq_hz=spec['freq_hz'], offset_s=0., wav=wav)
        reason = side['not_offered'].get(kind) or (UNDESCRIBED if bits is None else None)
        if done.returncode == REFUSED:
            return dict(row, status='not-applicable' if reason else 'refused', reason=reason or done.stderr.strip())
        if done.returncode or not wav.is_file():
            raise RuntimeError(f'{encoder}: encode exited with status {done.returncode}: {done.stderr[-2000:]}')
    measured = analysis.measure(mode, waveform.load(wav))
    if measured is None:
        return dict(row, status='no-signal', wav_sha256=sha256(wav))
    generator = sources.generator() if mode is protocol.FT8 else None
    received = measured.pop('symbols')
    on_air = protocol.read(mode, received, generator) if len(received) == mode.symbols else None
    row.update(wav_sha256=sha256(wav), measured={name: tidy(value) for name, value in measured.items()},
               outside=compare(mode, measured, spec['freq_hz']), written_bits=bits, on_air_bits=on_air,
               status='no-codeword' if on_air is None else 'not-described' if bits is None else
               'as-written' if protocol.agrees(mode, on_air, bits) else 'other-message', decoders={})
    for name in spec['decoders']:
        found = decode(named(plan, name), mode, wav, scratch)
        if on_air is None:
            row['decoders'][name] = dict(status='nothing-sent', decodes=found, others=0, repeats=0)
            continue
        same = [item for item in found if item['bits'] == on_air]
        reason = named(plan, name)['decode']['not_offered'].get(kind)
        if not same:
            status = 'missed'
        elif any(heard_as(message, item['text']) for item in same) or row['status'] == 'other-message':
            status = 'agrees'
        else:
            status = 'not-applicable' if reason else 'other-text'
        row['decoders'][name] = dict(status=status, decodes=found, others=len(found) - len(same),
                                     repeats=max(len(same) - 1, 0), **({'reason': reason} if status == 'not-applicable' else {}))
    return row


def crowd(plan, mode, condition, slot):
    """The messages and frequencies sharing one slot."""
    spec = plan['modes'][mode.name]
    setting, traffic = spec['conditions'][condition], spec['traffic']
    count = setting['signals']
    return [(traffic[(slot + k) % len(traffic)], setting['freq_hz'] + (k - (count - 1) / 2) * setting['apart_hz'])
            for k in range(count)]


def reported(mode, side, hit, freq_hz, offset_s, snr_db):
    """A decode's frequency, time and SNR against what was sent, on the decoder's declared conventions."""
    start_s = offset_s + (mode.start_s if side['dt_origin'] == 'slot' else 0.)
    return dict(freq_hz=tidy(hit['freq_hz'] - freq_hz), dt_s=tidy(hit['dt_s'] - start_s),
                snr_db=tidy(hit['snr_db'] - snr_db) if side['snr_calibrated'] else None,
                reported_snr_db=tidy(hit['snr_db']))


def noisy(plan, mode, condition, snr_db, slot, scratch):
    """One slot in noise, into every decoder; no condition means noise alone."""
    spec, wav = plan['modes'][mode.name], scratch / 'sent.wav'
    audio = waveform.noise(mode.slot_s * protocol.RATE, seed=plan['seed'], mode=mode.name, condition=condition, slot=slot)
    sent = crowd(plan, mode, condition, slot) if condition is not None else []
    setting = spec['conditions'][condition] if condition is not None else None
    for message, freq_hz in sent:
        audio += waveform.synthesize(mode, written(mode, message)[1], freq_hz, offset_s=setting['offset_s'],
                                     drift_hz=setting['drift_hz'], level=waveform.amplitude(snr_db))
    waveform.write(wav, audio)
    row = dict(part='noise' if condition is None else 'sweep', mode=mode.name, condition=condition, snr_db=snr_db,
               slot=slot, wav_sha256=sha256(wav), decoders={})
    wanted = [written(mode, message)[0] for message, _ in sent]
    for name in spec['decoders']:
        side = named(plan, name)['decode']
        found = decode(named(plan, name), mode, wav, scratch)
        hits = [next((item for item in found if item['bits'] == bits), None) for bits in wanted]
        false = [item for item in found if item['bits'] not in wanted]
        row['decoders'][name] = dict(
            decoded=sum(hit is not None for hit in hits),
            reported=[reported(mode, side, hit, freq_hz, setting['offset_s'], snr_db)
                      for hit, (_, freq_hz) in zip(hits, sent) if hit],
            false=[dict(bits=item['bits'], text=item['text'], sure=item['sure']) for item in false])
    return row


def named(plan, name):
    return next(item for item in plan['implementations'] if item['name'] == name)


def schedule(plan):
    tasks = []
    for name, spec in plan['modes'].items():
        tasks += [('exchange', name, encoder, kind, message) for encoder in spec['encoders']
                  for kind, messages in spec['messages'].items() for message in messages]
        tasks += [('noisy', name, condition, snr, slot) for condition in spec['conditions'] for snr in spec['snr_db']
                  for slot in range(spec['slots'])]
        tasks += [('noisy', name, None, None, slot) for slot in range(spec['noise_slots'])]
    return tasks


def perform(plan, task):
    action, mode, *rest = task
    with tempfile.TemporaryDirectory(prefix='weak-signal-') as scratch:
        try:
            return globals()[action](plan, protocol.MODES[mode], *rest, Path(scratch))
        except (RuntimeError, OSError, ValueError, KeyError, TypeError) as error:
            return dict(part='error', task=list(task), error=f'{type(error).__name__}: {error}'.replace(scratch, '.'))


def quiet():
    os.environ.update(dict.fromkeys(CAPS, '1'))
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    try:
        lower_priority()
    except OSError:
        pass


def middle(values):
    return tidy(float(np.median(values))) if values else None


def findings(rows):
    """Every departure from the written description, and every disagreement between implementations.

    A transmission quantity outside its allowance is one finding per encoder, over all its messages."""
    found, transmissions = [], {}
    for row in rows:
        if row['part'] != 'encoding':
            continue
        where = dict(mode=row['mode'], encoder=row['encoder'], message_class=row['message_class'], message=row['message'])
        if row['status'] not in ('as-written', 'not-applicable'):
            found.append(dict(where, kind=f'encoder-{row["status"]}', **{key: row[key] for key in
                              ('reason', 'written_bits', 'on_air_bits') if key in row}))
        for name, values in row.get('outside', {}).items():
            transmissions.setdefault((row['mode'], row['encoder'], name, values['written']), []).append(values['measured'])
        for decoder, result in row.get('decoders', {}).items():
            texts = [item['text'] for item in result['decodes']]
            if result['status'] in ('missed', 'other-text'):
                found.append(dict(where, kind=f'decoder-{result["status"]}', decoder=decoder, texts=texts))
            if result['others']:
                found.append(dict(where, kind='decoder-other-message', decoder=decoder, texts=texts))
    for (mode, encoder, name, expected), measured in transmissions.items():
        found.append(dict(mode=mode, encoder=encoder, kind='transmission', quantity=name, written=tidy(expected),
                          measured=[tidy(min(measured)), tidy(max(measured))], messages=len(measured)))
    return found


def matrix(plan, rows):
    cells = []
    for mode, spec in plan['modes'].items():
        for encoder in spec['encoders']:
            mine = [row for row in rows if row['part'] == 'encoding' and (row['mode'], row['encoder']) == (mode, encoder)]
            sent = {status: sum(row['status'] == status for row in mine) for status in
                    ('as-written', 'other-message', 'not-described', 'no-codeword', 'no-signal', 'refused', 'not-applicable')}
            for decoder in spec['decoders']:
                got = [row['decoders'][decoder]['status'] for row in mine if 'decoders' in row]
                cells.append(dict(mode=mode, encoder=encoder, decoder=decoder, messages=len(mine), encoded=sent,
                                  decoded={status: got.count(status) for status in
                                           ('agrees', 'other-text', 'missed', 'not-applicable', 'nothing-sent')}))
    return cells


def summarize(plan, rows):
    errors = [row for row in rows if row['part'] == 'error']
    transmissions, sweeps, noise = [], [], []
    for mode, spec in plan['modes'].items():
        for encoder in spec['encoders']:
            measured = [row['measured'] for row in rows if row['part'] == 'encoding' and 'measured' in row
                        and (row['mode'], row['encoder']) == (mode, encoder)]
            if measured:
                transmissions.append(dict(mode=mode, encoder=encoder, transmissions=len(measured), ranges={
                    name: [min(item[name] for item in measured), max(item[name] for item in measured)] for name in measured[0]}))
        for decoder in spec['decoders']:
            for condition, setting in spec['conditions'].items():
                mine = {(row['snr_db'], row['slot']): row['decoders'][decoder] for row in rows
                        if row['part'] == 'sweep' and (row['mode'], row['condition']) == (mode, condition)}
                if len(mine) < len(spec['snr_db']) * spec['slots']:
                    continue
                counts = [[mine[snr, slot]['decoded'] for slot in range(spec['slots'])] for snr in spec['snr_db']]
                reports = [item for value in mine.values() for item in value['reported']]
                sweeps.append(dict(
                    mode=mode, decoder=decoder, condition=condition,
                    threshold=stats.threshold(spec['snr_db'], counts, setting['signals'], seed=plan['seed'], mode=mode,
                                              decoder=decoder, condition=condition),
                    false_decodes=sum(len(value['false']) for value in mine.values()),
                    reported_minus_sent={name: middle([item[name] for item in reports if item[name] is not None])
                                         for name in ('freq_hz', 'dt_s', 'snr_db')},
                    reported_snr_db=middle([item['reported_snr_db'] for item in reports])))
            slots = [row['decoders'][decoder]['false'] for row in rows if row['part'] == 'noise' and row['mode'] == mode]
            if slots:
                line = dict(mode=mode, decoder=decoder, slots=len(slots))
                for name, wanted in (('sure', True), ('unsure', False)):
                    events = [sum(item['sure'] is wanted for item in slot) for slot in slots]
                    hit = sum(map(bool, events))
                    line[name] = dict(decodes=sum(events), slots=hit, rate=round(hit / len(slots), 6),
                                      upper=round(stats.upper_bound(hit, len(slots)), 6), confidence=stats.CONFIDENCE)
                noise.append(line)
    found = findings(rows)
    return dict(schema=SCHEMA, status='error' if errors else 'fail' if found else 'pass', findings=found, errors=errors,
                limits=LIMITS, cross_feed=matrix(plan, rows), transmissions=transmissions, thresholds=sweeps,
                noise_alone=noise)


def dump(value):
    return json.dumps(value, indent=1, sort_keys=True, allow_nan=False) + '\n'


def run(plan, out, workers, progress=lambda done, total: None):
    for item in plan['implementations']:
        for name, pin in sources.pins().items():
            if item['pin'] == pin and sources.validate(name)['products'] != item['products']:
                raise RuntimeError(f'{item["name"]}: the build differs from the plan; plan again')
    out.mkdir(parents=True)
    (out / 'plan.json').write_text(dump(plan))
    tasks, rows = schedule(plan), []
    with ProcessPoolExecutor(workers, mp_context=get_context('spawn'), initializer=quiet) as pool, \
            (out / 'trials.jsonl').open('w') as log:
        for row in pool.map(partial(perform, plan), tasks, chunksize=4):
            log.write(json.dumps(row, sort_keys=True, allow_nan=False) + '\n')
            rows.append(row)
            progress(len(rows), len(tasks))
    result = summarize(plan, rows)
    result.update(plan_sha256=hashlib.sha256(dump(plan).encode()).hexdigest(), trials=len(rows),
                  trials_sha256=sha256(out / 'trials.jsonl'),
                  implementations=[{key: item[key] for key in ('name', 'pin', 'products', 'declaration_sha256')}
                                   for item in plan['implementations']])
    (out / 'result.json').write_text(dump(result))
    return result


def load(out):
    out = Path(out)
    result = json.loads((out / 'result.json').read_text())
    if result.get('schema') != SCHEMA or sha256(out / 'trials.jsonl') != result['trials_sha256'] \
            or sha256(out / 'plan.json') != result['plan_sha256']:
        raise RuntimeError(f'{out}: result, plan and trials do not belong together')
    return result
