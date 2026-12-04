# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run seeded XaraNext/Kestrel sessions.
Recover tables from the generated corpus without supplying the answer key to analyzers."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import wave

from interop_kit import INTEROP, load_kit, sha256
from interop_ipc import worker_ok
from interop_matrix import array_hashes, digest, read_selection, selection
from interop_receipts import (bind, export_answer, recover, recheck,
                              run_process, source_environment, write_json, audio_record, recovery_outcomes)
from interop_tables import compare_v02


# Every keying name a roundtrip can draw: the declared space recovery may search.
NAME_SPACE = dict(prefix='rt-', alphabet='0123456789abcdef', length=8, size=2**32,
                  label='name space 2^32')


def seed_name(seed):
    if not 0 <= seed < NAME_SPACE['size']:
        raise ValueError('seed must be an unsigned 32-bit integer')
    return f"{NAME_SPACE['prefix']}{seed:08x}"


def counts(score):
    return {status: sum(row['status'] == status for row in score['tables'].values())
            for status in ('agree', 'disagree', 'unresolved')}


def recovery_differences(cells):
    """Retain exact table verdicts and asymmetric-recovery diagnostics."""
    left, right = (cells[n]['tables'] for n in ('hfmodem', 'vara-by-ear'))
    differences = {}
    for name in sorted(left.keys() | right.keys()):
        a, b = left.get(name), right.get(name)
        if a is None or b is None or any(a.get(field) != b.get(field) for field in
                ('status', 'complete', 'coverage', 'first_entries')):
            differences[name] = {'hfmodem': a, 'vara-by-ear': b}
    return differences


def validate_corpus(root, audio):
    expected = {f'bw{bw}-caller-{caller}-{direction}.wav': direction
                for bw in (500, 2300, 2750) for caller in ('a', 'b')
                for direction in ('a-to-b', 'b-to-a')}
    if len(audio) != len(expected) or dict(audio) != expected:
        raise ValueError('incomplete session corpus: require all 12 directional WAVs')
    import numpy as np
    measurements = {}
    for name, direction in audio:
        row = audio_record(root / name, direction)
        if row['samples'] <= 0 or row['rate'] != 48000 or row['encoding'] != 'PCM_S16LE':
            raise ValueError(f'invalid session recording: {name}')
        nonzero, peak = 0, 0
        with wave.open(str(root / name), 'rb') as wav:
            while chunk := wav.readframes(48000):
                samples = np.frombuffer(chunk, '<i2').astype(np.int32)
                nonzero += int(np.count_nonzero(samples))
                peak = max(peak, int(np.abs(samples).max(initial=0)))
        if not nonzero:
            raise ValueError(f'silent session recording: {name}')
        measurements[name] = dict(nonzero_samples=nonzero, peak_pcm16=peak)
    return measurements


def audit_workers(root):
    """Retain recorded cleanup failures.
    Probe every worker group independently."""
    workers = []
    for path in sorted(root.rglob('worker.json')):
        workers.append((path.relative_to(root).as_posix(), json.loads(path.read_text())))
    for path in sorted(root.glob('bw*/result.json')):
        session = json.loads(path.read_text())
        if not (path.parent / 'worker.json').exists() and session.get('worker'):
            workers.append((path.relative_to(root).as_posix(), session['worker']))
        if session.get('live_processes'):
            workers.append((path.relative_to(root).as_posix() + ':endpoints',
                            dict(live_processes=session['live_processes'])))
    recovery_path = root / 'result.json'
    if recovery_path.exists():
        for name, score in json.loads(recovery_path.read_text()).get('cells', {}).items():
            if score.get('worker'):
                workers.append((name, score['worker']))
    rows = []
    for evidence, worker in workers:
        alive = False
        if worker.get('pid') is not None:
            try:
                os.killpg(worker['pid'], 0)
                alive = True
            except ProcessLookupError:
                pass
        rows.append(dict(evidence=evidence, pid=worker.get('pid'), alive=alive,
                         recorded_live_processes=worker.get('live_processes', 0)))
    result = dict(workers=rows, live_processes=sum(
        max(int(r['alive']), r['recorded_live_processes']) for r in rows))
    write_json(root / 'leak-check.json', result)
    return result


def checked_worker(command, out, timeout):
    result = run_process(command, out, env=source_environment(), timeout=timeout)
    write_json(out / 'worker.json', result)
    if result['returncode'] or result['error'] or result['live_processes']:
        raise RuntimeError(f'worker failed; see {out / "worker.json"}')
    return result


def generate(seed, root, timeout):
    from receipt_producers import metadata, snapshot_selection
    kit = load_kit('xaranext')
    kit.validate()
    name = seed_name(seed)
    generation = root / 'generation'
    generation.mkdir()
    generated = generation / 'generated'
    invocation = [kit.selection()['keygen_path'], '--name', name, '--out', str(generated)]
    worker = checked_worker(invocation, generation, timeout)
    export = root / 'export'
    export.mkdir()
    checked_worker([kit.PROBE, 'keying-export', name, generated / 'hf_keying', export], export, timeout)
    arrays, control = read_selection(export)
    # Session exports include the complete acquisition key, which uses this same keying.
    control = dict(control, framing_sha256=digest(array_hashes(arrays)))
    # These are exported by the loaded XaraNext key, before any station starts.
    exports = snapshot_selection(root, arrays)
    (root / 'payload.bin').write_bytes(bytes((i*37+11)%256 for i in range(64)))
    exports['payload.bin'] = sha256(root / 'payload.bin')
    for index, path in enumerate(sorted(p for p in generated.rglob('*') if p.is_file())):
        target = root / f'keygen-{index:03d}-{path.name}'
        shutil.copyfile(path, target)
        exports[target.name] = sha256(target)
    for filename in ('worker.log', 'worker.json'):
        target = root / ('generation-' + filename)
        shutil.copyfile(generation / filename, target)
        exports[target.name] = sha256(target)
    meta = metadata('xaranext', name, arrays, kit.provenance(), kit.PROBE, invocation)
    meta.update(seed=seed, seed_encoding='unsigned 32-bit; name rt- followed by 8 lowercase hex digits',
                declared_assumptions=dict(name_space=NAME_SPACE),
                control=control, selected_exports=exports, payload_sha256=exports['payload.bin'],
                keygen_files={p.relative_to(generated).as_posix(): sha256(p)
                              for p in generated.rglob('*') if p.is_file()},
                schedule=[dict(bw=bw, caller=caller, payload_bytes_each=64)
                          for bw in (500, 2300, 2750) for caller in ('a', 'b')],
                stations=dict(a='xaranext', b='kestrel'),
                directional_audio='generated linked-session transmitter audio; PCM16 mono at 48 kHz',
                coverage='actual_tx_levels and frame events in session evidence; no full-ladder claim')
    meta['harness'].update({n: sha256(INTEROP / n) for n in
                           ('interop_roundtrip.py', 'interop_matrix.py', 'matrix_station.py',
                            'xaranext/src/main.rs')})
    # A checkpoint catches selection/input changes during the station stage.
    write_json(root / 'generation.json', meta)
    return meta, arrays, generated / 'hf_keying', worker


def run_seed(seed, root, timeout, full_scan):
    import numpy as np
    meta, arrays, keying, generation_worker = generate(seed, root, timeout)
    name = seed_name(seed)
    frozen = dict(meta['selected_exports'], **{'generation.json': sha256(root / 'generation.json')})
    required = {n: np.ones(a.shape, bool) for n, a in arrays.items()}
    report = dict(seed=seed, name=name, sessions=[], generation_worker=generation_worker)
    audio = []
    for bw in (500, 2300, 2750):
        for caller in ('a', 'b'):
            label = f'bw{bw}-caller-{caller}'
            target = root / label
            target.mkdir()
            case = dict(a='xaranext', b='kestrel', bw=bw, caller=caller, kind='positive',
                        left=selection(name, name), right=selection(name, name),
                        component='all', modulation=None, level=0, record_audio=True,
                        keying_directory=str(keying))
            write_json(target / 'case.json', case)
            worker = run_process([sys.executable, INTEROP / 'interop_matrix.py', '--cell', target,
                                  '45', '90'], target, env=source_environment(), timeout=timeout)
            write_json(target / 'worker.json', worker)
            result = json.loads((target / 'result.json').read_text()) if (target / 'result.json').exists() else {}
            result['worker'] = worker
            result['ok'] = bool(result.get('ok') and worker_ok(worker))
            if result['ok']:
                result['ok'] &= result.get('payload_sha256') == meta['payload_sha256']
                # Bind each actual endpoint selection to the independently exported answer.
                result['answer_selection'] = {}
                for side in ('a', 'b'):
                    selected, control = read_selection(target / side)
                    score = compare_v02(arrays, selected, required, relation='key-key')
                    result['answer_selection'][side] = score
                    result['ok'] &= score['complete_key_pass'] and control == meta['control']
            write_json(target / 'result.json', result)
            report['sessions'].append(dict(cell=label, ok=result['ok'],
                result_sha256=sha256(target / 'result.json'), worker=worker,
                payload_sha256=result.get('payload_sha256'),
                application_bytes=result.get('application_bytes'),
                live_processes=result.get('live_processes', 0), error=result.get('error'),
                actual_tx_levels=result.get('actual_tx_levels')))
            for direction in ('a-to-b', 'b-to-a'):
                path = target / f'{direction}.wav'
                if path.exists():
                    dest = root / f'{label}-{direction}.wav'
                    shutil.copyfile(path, dest)
                    audio.append((dest.name, direction))
            print(f'roundtrip {name} {label}: {"pass" if result["ok"] else "fail"}', flush=True)
            write_json(root / 'sessions.json', report)
    for file, pin in frozen.items():
        if sha256(root / file) != pin:
            raise ValueError(f'producer evidence changed during sessions: {file}')
    meta['audio_signal'] = validate_corpus(root, audio)
    meta['selected_exports'].update({'sessions.json': sha256(root / 'sessions.json'),
                                     'generation.json': frozen['generation.json']})
    meta['session_evidence'] = report['sessions']
    meta['kestrel'] = load_kit('kestrel').current()
    export_answer(root, arrays, meta, audio)
    _, receipt = bind(root)
    # Both analyzers receive only this session corpus and public geometry.
    recovery = recover(root, timeout=timeout, full_scan=full_scan)
    recheck(root, receipt)
    report['counts'] = {n: counts(score) for n, score in recovery['cells'].items()}
    report['recovery_differences'] = recovery_differences(recovery['cells'])
    report['declared_assumptions'] = meta['declared_assumptions']
    report['labels'] = {n: sorted({row['label'] for row in score['tables'].values()})
                        for n, score in recovery['cells'].items()}
    report['analyzer_choices'] = dict(
        hfmodem=dict(mode='corpus', search='every name of the declared name space'),
        vara_by_ear=dict(search='restricted 65,536 reset-low-byte states'))
    report['pair_pass'] = all(row['ok'] for row in report['sessions'])
    report['complete_key_pass'] = all(score['complete_key_pass'] for score in recovery['cells'].values())
    report['analyzer_outcomes'] = recovery_outcomes(recovery['cells'], NAME_SPACE)
    report['live_processes'] = sum(row['worker']['live_processes'] + row['live_processes']
                                    for row in report['sessions']) + sum(
        score['worker'].get('live_processes', 0) for score in recovery['cells'].values())
    report['ok'] = (report['pair_pass'] and
                    all(row['ok'] for row in report['analyzer_outcomes'].values()) and
                    not report['live_processes'])
    write_json(root / 'roundtrip.json', report)
    write_json(root / 'recovery-differences.json', report['recovery_differences'])
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seeds', type=int, default=5, help='Set the number of random seeds. Minimum and default: 5.')
    parser.add_argument('--seed', type=lambda v: int(v, 0), action='append', help='Select an explicit seed. Repeat at least 5 times.')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--timeout', type=float, default=600, help='Set the timeout for each session or analyzer in seconds. Default: 600.')
    parser.add_argument('--hf-full-scan', action='store_true')
    args = parser.parse_args(sys.argv[2:] if argv is None else argv)
    seeds = args.seed if args.seed is not None else [secrets.randbits(32) for _ in range(max(0, args.seeds))]
    if len(seeds) < 5 or len(set(seeds)) != len(seeds) or args.timeout <= 0:
        parser.error('at least five distinct seeds and a positive timeout are required')
    for seed in seeds:
        try:
            seed_name(seed)
        except ValueError as exc:
            parser.error(str(exc))
    for name in ('kestrel', 'xaranext'):
        load_kit(name).validate()
    load_kit('vara-by-ear').prepared()
    root = args.out.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=False)
    report = dict(schema='hfinterop.roundtrip/1', seeds=seeds, results=[], live_processes=0)
    write_json(root / 'result.json', report)
    for index, seed in enumerate(seeds):
        target = root / f'seed-{index+1:02d}'
        target.mkdir()
        try:
            result = run_seed(seed, target, args.timeout, args.hf_full_scan)
        except (RuntimeError, ValueError, OSError, KeyError) as exc:
            result = json.loads((target / 'sessions.json').read_text()) if (target / 'sessions.json').exists() else {}
            result.update(seed=seed, ok=False, pair_pass=False, error=str(exc))
            write_json(target / 'roundtrip.json', result)
        audit = audit_workers(target)
        result['live_processes'] = max(result.get('live_processes', 0), audit['live_processes'])
        result['ok'] &= not result['live_processes']
        write_json(target / 'roundtrip.json', result)
        report['results'].append(dict(result, evidence=target.name))
        report['live_processes'] += result.get('live_processes', 0)
        write_json(root / 'result.json', report)
    report['ok'] = all(row['ok'] for row in report['results']) and not report['live_processes']
    write_json(root / 'result.json', report)
    lines = ['seed | pairs | hfmodem A/D/U | vara-by-ear A/D/U']
    for row in report['results']:
        scores = []
        for n in ('hfmodem', 'vara-by-ear'):
            score = '/'.join(str(row.get('counts', {}).get(n, {}).get(s, '?'))
                             for s in ('agree', 'disagree', 'unresolved'))
            # Name the declared assumption only when every table that agrees rests on it.
            agreeing = [label for label in row.get('labels', {}).get(n, []) if label.startswith('agree')]
            scores.append(score + (agreeing[0][len('agree'):] if len(agreeing) == 1 else ''))
            outcome = row.get('analyzer_outcomes', {}).get(n, {})
            if outcome.get('status') == 'unresolved':
                scores[-1] += ' ' + outcome['label']
        lines.append(f'{row["seed"]} | {"pass" if row["pair_pass"] else "fail"} | ' + ' | '.join(scores))
    lines.append(f'live processes: {report["live_processes"]}')
    (root / 'summary.txt').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines), flush=True)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
