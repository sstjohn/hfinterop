# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Record hfmodem ALE contacts, decode them with LinuxALE and keep the evidence."""
import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import hashlib
import json
from multiprocessing import get_context
from pathlib import Path
import shutil
import sys
import tempfile

import numpy as np
from scipy.signal import resample_poly

from interop_channel import Channel, ChannelSpec
from interop_kit import kestrel_provenance, sha256, validate_kestrel_imports
import paths

ALIGNMENTS = 16
RMS = .12


def condition(value):
    if value == 'clean':
        return value
    try:
        snr = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected 'clean' or an SNR in dB, not {value!r}") from None
    if not 0 <= snr <= 60:
        raise argparse.ArgumentTypeError('SNR must be 0 to 60 dB')
    return snr


def label(value):
    return value if value == 'clean' else f'awgn-{value:g}dB'


def at_level(contact):
    from decoder import padded
    keyed = np.zeros(contact.audio.size, dtype=bool)
    for burst in contact.bursts:
        keyed[burst['start']:burst['end']] = True
    return padded(contact.audio * RMS / np.sqrt(np.mean(contact.audio[keyed] ** 2)))


def receive(audio, value, name, attempt):
    """What a monitor hears; every attempt has its own noise."""
    if value == 'clean':
        return audio, None
    bus = resample_poly(audio, 6, 1)
    channel = Channel(ChannelSpec(snr_db=value, realization_group='linuxale', replicate=attempt,
                                  root_seed_hex=hashlib.sha256(name.encode()).hexdigest()[:32],
                                  horizon_samples=bus.size))
    heard = np.concatenate([channel.process(bus[at:at + 48000]) for at in range(0, bus.size, 48000)])
    return resample_poly(heard, 1, 6)[:audio.size], channel.receipt()


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')


def attempt_audio(audio, value, name, attempt, offset, path):
    from decoder import write_wav
    heard, channel = receive(audio, value, name, attempt)
    write_wav(path, np.concatenate([heard[offset:], np.zeros(offset)]))
    return channel


def cell(name, value, contact, out, *, alignments, control=False):
    import decoder
    from hfmodem.bateleur.ale import words as W
    out.mkdir(parents=True)
    audio = at_level(contact)
    result = dict(case=name, condition=label(value), control=control, problems=contact.problems,
                  bursts=[dict(burst, text=[W.describe(w) for w in burst['words']]) for burst in contact.bursts],
                  decoders={})
    offsets = [round(k * decoder.SYMBOL / alignments) for k in range(alignments)]
    with tempfile.TemporaryDirectory(prefix='linuxale-') as scratch:
        files = {offset: Path(scratch) / f'offset-{offset:02d}.wav' for offset in offsets}
        channels = {offset: attempt_audio(audio, value, name, attempt, offset, files[offset])
                    for attempt, offset in enumerate(offsets)}
        for variant, binary in paths.DECODERS.items():
            ended = {offset: decoder.decode(paths.BUILD / binary, path) for offset, path in files.items()}
            outputs = {offset: output for offset, (output, _) in ended.items()}
            abnormal = {str(offset): how for offset, (_, how) in ended.items() if how}
            readings = {offset: decoder.parse(output) for offset, output in outputs.items()}
            judged = decoder.score(list(readings.values()), contact.words)
            judged['status'] = 'pass' if not abnormal and (not any(readings.values()) if control
                                                           else decoder.acceptable(variant, judged)) else 'fail'
            best = max(offsets, key=lambda offset: len(readings[offset]))
            kept = out / f'{variant}.wav'
            shutil.copyfile(files[best], kept)
            (out / f'{variant}.txt').write_bytes(outputs[best])
            judged.update(best_offset=best, channel=channels[best], wav_sha256=sha256(kept),
                          command=[binary, '-f', kept.name], exit_status=255, abnormal_ends=abnormal,
                          words_by_offset={str(offset): [' '.join(item) for item in reading]
                                           for offset, reading in readings.items()})
            result['decoders'][variant] = judged
    result['status'] = 'pass' if not contact.problems and all(
        judged['status'] == 'pass' for judged in result['decoders'].values()) else 'fail'
    write_json(out / 'result.json', result)
    return result


def run_case(name, conditions, out, alignments):
    validate_kestrel_imports()
    from contacts import CASES, CONTROLS
    contact = {**CASES, **CONTROLS}[name]()
    cells = [cell(name, value, contact, out / name / label(value), alignments=alignments, control=name in CONTROLS)
             for value in conditions]
    return dict(case=name, cells=cells, **case_status(cells))


def case_status(cells):
    """LinuxALE as released must read every word it can print at least once across the case."""
    if any(result['status'] != 'pass' for result in cells):
        return dict(status='fail', stock_never_read=[])
    if any(result['control'] for result in cells):
        return dict(status='pass', stock_never_read=[])
    missing = [result['decoders']['stock']['missing'] for result in cells]
    never = [item for item in missing[0] if all(item in other for other in missing[1:])]
    return dict(status='incomplete' if never else 'pass', stock_never_read=never)


def summary(cases, tables):
    lines = ['LinuxALE 0.0.2 reading hfmodem ALE', '',
             'Words: how many of the words it can print the stock decoder read, at best and on average.',
             'Whole: contacts read without a gap, by the stock and the symbol-timing decoder.', '',
             f"{'case':<15}{'result':<12}{'condition':<13}{'words':<20}{'whole':<18}false commands"]
    for case in cases:
        for k, cell in enumerate(case['cells']):
            stock, timed = cell['decoders']['stock'], cell['decoders']['symbol-timing']
            first = f"{case['case']:<15}{case['status']:<12}" if not k else ' ' * 27
            words = f"{stock['most_words']} and {stock['mean_words']:.1f} of {stock['printable_words']}"
            whole = f"{stock['complete_readings']} and {timed['complete_readings']} of {stock['readings']}"
            lines.append(f"{first}{cell['condition']:<13}" + (
                'control, must read nothing' if cell['control'] else
                f"{words:<20}{whole:<18}{stock['false_commands']} and {timed['false_commands']}"))
            lines += [f'    {problem}' for problem in cell['problems']]
            lines += [f"    {variant}: {judged['wrong_readings']} readings had words that were not sent, or out of order"
                      for variant, judged in cell['decoders'].items() if judged['wrong_readings'] and not cell['control']]
        if 'error' in case:
            lines.append(f"{case['case']:<15}{case['status']:<12}{case['error']}")
        for cell in case['cells']:
            lines += [f"    {cell['condition']} {variant}: {len(judged['abnormal_ends'])} readings ended abnormally"
                      for variant, judged in cell['decoders'].items() if judged['abnormal_ends']]
        if case['stock_never_read']:
            lines.append('    stock never read ' + ', '.join(' '.join(item) for item in case['stock_never_read']))
    lines += ['', f"Golay tables {'agree' if tables['agree'] else 'DISAGREE'} on {tables['codewords']} codewords "
                  f"and {tables['error_patterns']} error patterns"]
    return '\n'.join(lines) + '\n'


def main():
    command = sys.argv[1]
    parser = argparse.ArgumentParser(prog=f'hfinterop --kit linuxale {command}', description=__doc__)
    if command == 'run':
        parser.add_argument('--out', type=Path, required=True, help='new output directory')
        parser.add_argument('--case', action='append', help='run one case (repeatable; default: all)')
        parser.add_argument('--condition', action='append', type=condition, metavar='clean|SNR_DB',
                            help='channel condition (repeatable; default: clean and 10 dB in 2500 Hz)')
        parser.add_argument('--alignments', type=int, choices=(1, 2, 4, 8, 16, 32, 64), default=ALIGNMENTS,
                            help=f'start points within one 64-sample tone (default: {ALIGNMENTS})')
        parser.add_argument('--workers', type=int, default=2, help='cases at once (default: 2)')
    args = parser.parse_args(sys.argv[2:])
    receipt = paths.validate()
    validate_kestrel_imports()
    from contacts import CASES, CONTROLS
    from decoder import tables
    compared = tables(paths.BUILD / paths.TABLES)
    if command == 'tables':
        print(json.dumps(compared, indent=2))
        return 0 if compared['agree'] else 1
    known = [*CASES, *CONTROLS]
    names = list(dict.fromkeys(args.case or known))
    if unknown := sorted(set(names) - set(known)):
        parser.error(f"unknown case {', '.join(unknown)}; choose from {', '.join(known)}")
    if args.workers < 1:
        parser.error('--workers must be positive')
    conditions = list(dict.fromkeys(args.condition or ['clean', 10.]))
    args.out.mkdir(parents=True)
    finished = {}
    with ProcessPoolExecutor(args.workers, mp_context=get_context('spawn')) as pool:
        jobs = {pool.submit(run_case, name, conditions, args.out, args.alignments): name for name in names}
        for job in as_completed(jobs):
            name = jobs[job]
            try:
                finished[name] = job.result()
            except Exception as error:
                finished[name] = dict(case=name, cells=[], status='fail', stock_never_read=[],
                                      error=f'{type(error).__name__}: {error}')
            print(f"{name}: {finished[name]['status']}", flush=True)
    cases = [finished[name] for name in names]
    ok = compared['agree'] and all(result['status'] == 'pass' for result in cases)
    write_json(args.out / 'result.json', dict(
        schema='hfinterop.linuxale/1', status='pass' if ok else 'fail', alignments=args.alignments, conditions=[label(value) for value in conditions],
        tables=compared, cases=cases, linuxale=receipt, hfmodem=kestrel_provenance(),
        adapter={path.name: sha256(path) for path in sorted(paths.HERE.glob('*.py'))}))
    text = summary(cases, compared)
    (args.out / 'summary.txt').write_text(text)
    print('\n' + text, end='')
    return 0 if ok else 1
