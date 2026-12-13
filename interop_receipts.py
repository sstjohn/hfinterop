# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Generate 0.2 audio receipts.
Run table recovery in separate analyzer processes."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
import zipfile

from interop_ipc import (wait_unreaped, retire_process, cancellation, defer_termination,
                         parent_death, child_signals)
from interop_kit import CAPS, INTEROP, load_kit, rig
from interop_tables import compare_v02, file_hash


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode('utf-8')


def write_json(path, value):
    Path(path).write_bytes(canonical(value) + b'\n')


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def audio_record(path, direction):
    path = Path(path)
    with wave.open(str(path), 'rb') as wav:
        if wav.getcomptype() != 'NONE' or wav.getnchannels() != 1:
            raise ValueError('receipt audio must be uncompressed mono WAV')
        return dict(path=path.name, sha256=file_hash(path), bytes=path.stat().st_size,
                    encoding=f'PCM_S{wav.getsampwidth() * 8}LE', rate=wav.getframerate(),
                    channel=0, samples=wav.getnframes(), direction=direction,
                    provenance='generated', transforms=[])


def export_answer(out, arrays, metadata, audio):
    """Write producer-selected arrays to answer.npz and bind metadata and audio hashes in answer.json."""
    import numpy as np
    out = Path(out)
    values, descriptions = {}, {}
    for name, value in sorted(arrays.items()):
        value = np.asarray(value)
        floating = name.endswith('_phasors')
        if value.dtype.kind not in ('fc' if floating else 'iu'):
            raise ValueError(f'{name}: noncanonical selected array')
        value = value.astype('<c16' if floating else '<i8')
        known = np.isfinite(value)
        values[name] = value
        descriptions[name] = dict(shape=list(value.shape), dtype=value.dtype.str,
                                  axis_order=['row', 'column'] if value.ndim == 2 else ['entry'],
                                  index_origin=0, known=known.tolist())
    np.savez(out / 'answer.npz', **values)
    answer = dict(metadata, schema='hfinterop.answer/1', arrays=descriptions,
                  npz=dict(path='answer.npz', sha256=file_hash(out / 'answer.npz')),
                  audio=[audio_record(out / path, direction) for path, direction in audio])
    for row in answer['audio']:
        row['transforms'] = metadata.get('audio_transforms', {}).get(row['path'], [])
    write_json(out / 'answer.json', answer)
    return answer


def verify_pin(path, pin):
    if not isinstance(pin, str) or not re.fullmatch('[0-9a-fA-F]{64}', pin):
        raise ValueError(f'missing or malformed SHA-256: {path}')
    if file_hash(path) != pin.lower():
        raise ValueError(f'SHA-256 mismatch: {path}')
    return pin.lower()


def external_pins(answer_json, answer_npz, audio, json_pin, npz_pin, audio_pins):
    """Check every explicit user pin before starting workers or creating output."""
    pins = {}
    for entry in audio_pins:
        path, sep, pin = entry.rpartition('=')
        if not sep:
            raise ValueError('--audio-sha256 expects PATH=HEX')
        path = str(Path(path).expanduser().resolve())
        if path in pins:
            raise ValueError(f'duplicate audio pin: {path}')
        pins[path] = pin
    expected = {str(Path(p).expanduser().resolve()) for p in audio}
    if len(expected) != len(audio) or set(pins) != expected:
        raise ValueError('supply exactly one pin for each external audio file')
    for path, pin in [(answer_json, json_pin), (answer_npz, npz_pin), *pins.items()]:
        verify_pin(path, pin)
    return dict(answer_json=json_pin.lower(), answer_npz=npz_pin.lower(),
                audio={p: h.lower() for p, h in pins.items()},
                sources={str(Path(p).expanduser().resolve()):h.lower() for p,h in
                         [(answer_json,json_pin),(answer_npz,npz_pin),*pins.items()]})


def local_path(root, name):
    path = Path(name)
    if path.is_absolute() or len(path.parts) != 1 or path.name in ('.', '..'):
        raise ValueError('receipt paths must be immediate run-directory files')
    result = root / path
    if result.is_symlink():
        raise ValueError('receipt input is a symlink')
    return result


def declared_profile():
    return json.loads((INTEROP / 'receipt_profile.json').read_text())


def validate_profile(answer):
    import numpy as np
    shapes = declared_profile()
    profile = answer['profile']
    if profile.get('name') != 'hf-0.1.1-163' or set(profile['tables']) != set(shapes):
        raise ValueError('answer must declare the complete hf-0.1.1-163 profile')
    if set(answer['arrays']) != set(shapes):
        raise ValueError('answer array roster differs from the declared profile')
    for name, shape in shapes.items():
        spec, descriptor = profile['tables'][name], answer['arrays'][name]
        mask, known = np.asarray(spec['required']), np.asarray(descriptor['known'])
        if (spec['shape'] != shape or list(mask.shape) != shape or mask.dtype.kind != 'b' or not mask.all()
                or descriptor['shape'] != shape or list(known.shape) != shape or known.dtype.kind != 'b'
                or descriptor['dtype'] != ('<c16' if name.endswith('_phasors') else '<i8')):
            raise ValueError(f'answer changes canonical shape, dtype or coverage: {name}')


def bind(root, supplied=None):
    root = Path(root)
    answer = json.loads((root / 'answer.json').read_text())
    if answer.get('schema') != 'hfinterop.answer/1':
        raise ValueError('unsupported answer schema')
    validate_profile(answer)
    if answer['npz']['path'] != 'answer.npz':
        raise ValueError('canonical answer NPZ path must be answer.npz')
    npz = local_path(root, answer['npz']['path'])
    verify_pin(npz, answer['npz']['sha256'])
    files = {'answer.json': file_hash(root / 'answer.json'), npz.name: file_hash(npz)}
    for name, pin in answer.get('selected_exports', {}).items():
        if name in files:
            raise ValueError('selected export collides with an answer file')
        path = local_path(root, name)
        if supplied is None or path.exists():
            verify_pin(path, pin)
            files[name] = pin
    for name, pin in answer.get('input_hashes', {}).items():
        if name in files:
            raise ValueError('input evidence collides with an answer file')
        path = local_path(root, name)
        inline = answer.get('inputs', {}).get(name)
        if inline is None or hashlib.sha256(canonical(inline) + b'\n').hexdigest() != pin:
            raise ValueError(f'missing or changed inline input evidence: {name}')
        if path.is_file():
            verify_pin(path, pin)
            files[name] = pin
    seen = set(files)
    for row in answer['audio']:
        path = local_path(root, row['path'])
        if path.name in seen:
            raise ValueError('duplicate receipt input')
        seen.add(path.name)
        verify_pin(path, row['sha256'])
        actual = audio_record(path, row['direction'])
        for field in ('bytes', 'encoding', 'rate', 'channel', 'samples'):
            if actual[field] != row[field]:
                raise ValueError(f'audio geometry differs: {field}')
        files[path.name] = row['sha256']
        for transform in row.get('transforms', []):
            parent = local_path(root, transform['parent_path'])
            if supplied is None or parent.exists():
                verify_pin(parent, transform['parent_sha256'])
                files[parent.name] = transform['parent_sha256']
    if not answer['audio']:
        raise ValueError('answer has no audio')
    receipt = dict(schema='hfinterop.receipt/1', rig=answer.get('rig', rig(answer.get('producer'))), answer_sha256=digest(answer), files=files,
                   supplied_pins=supplied, binding_ok=True,
                   declared_assumptions=answer.get('declared_assumptions', {}))
    return answer, receipt


def recheck(root, receipt):
    for path, pin in (receipt.get('supplied_pins') or {}).get('sources', {}).items():
        verify_pin(path, pin)
    for name, pin in receipt['files'].items():
        verify_pin(local_path(Path(root), name), pin)
    if digest(json.loads((Path(root) / 'answer.json').read_text())) != receipt['answer_sha256']:
        raise ValueError('canonical answer changed')


def source_environment():
    # Source selection is for producer/station workers only. Recovery gets no
    # producer cache or station selection variables.
    names = ('HFMODEM_TREE', 'HFMODEM_INTEROP_ROOT', 'HFMODEM_INTEROP_CACHE',
             'HFMODEM_INTEROP_XARA', 'HFMODEM_INTEROP_XARA_STREISAND')
    return {name:os.environ[name] for name in names if name in os.environ}




def run_process(command, directory, *, env=None, timeout=600):
    """Bound a fresh process group.
    Reap the child and reject surviving workers."""
    directory = Path(directory)
    environment = {k: os.environ[k] for k in ('PATH', 'HOME', 'TMPDIR', 'LANG') if k in os.environ}
    environment.update({k: '1' for k in (*CAPS, 'NUMBA_NUM_THREADS', 'RAYON_NUM_THREADS')})
    environment.update(env or {})
    environment['HFINTEROP_GROUP_WORKER'] = '1'
    started = time.monotonic()
    process = None
    priority = None
    error = None
    survivors = False
    parent = os.getpid()
    with cancellation(), (directory / 'worker.log').open('wb') as log:
        try:
            with defer_termination() as previous:
                def prepare_child():
                    parent_death(parent)
                    child_signals(previous)
                process = subprocess.Popen(list(map(str, command)), cwd=directory, env=environment,
                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                    preexec_fn=prepare_child)
                priority = os.getpriority(os.PRIO_PROCESS, process.pid)
            if not wait_unreaped(process.pid, timeout):
                error = f'worker exceeded {timeout:g} seconds'
        except ChildProcessError:
            error = 'worker reaped unexpectedly; process-group identity is no longer reserved'
        finally:
            if process is not None:
                # Retirement reserves the leader through all group operations.
                # The same bounded mechanism owns receipt and sweep workers.
                cleanup = retire_process(process)
                survivors = bool(cleanup['live_processes'])
                error = '; '.join(filter(None, (error, cleanup['error']))) or None
    if survivors:
        error = error or 'process group still exists after cleanup'
    return dict(returncode=process.returncode, error=error, live_processes=int(survivors),
                nice=priority, thread_caps={k:environment[k] for k in (*CAPS,'NUMBA_NUM_THREADS','RAYON_NUM_THREADS')},
                elapsed_seconds=time.monotonic() - started, pid=process.pid,
                cleanup='leader reserved until process-group cleanup completes')


def load_arrays(path):
    import numpy as np
    with np.load(path, allow_pickle=False) as archive:
        if len(archive.files) != len(set(archive.files)):
            raise ValueError('duplicate NPZ member')
        return {name: archive[name] for name in archive.files}


def recovery_outcomes(cells, name_space=None):
    """Keep incomplete recovery distinct from disagreements and worker failures."""
    outcomes = {}
    for name, score in cells.items():
        worker = score.get('worker', {})
        failed = bool(score.get('error') or worker.get('error') or
                      worker.get('returncode') != 0 or worker.get('live_processes'))
        disagreement = any(row['status'] == 'disagree' or row.get('mismatches', 0)
                           for row in score['tables'].values())
        status = ('error' if failed else 'disagree' if disagreement else
                  'agree' if score['complete_key_pass'] else 'unresolved')
        label = status
        outcomes[name] = dict(status=status, label=label, ok=not (failed or disagreement))
    return outcomes



def recover(root, analyzers=('hfmodem', 'vara-by-ear'), timeout=600, full_scan=False, supplied=None,
            generated_independence=False):
    import numpy as np
    root = Path(root).resolve()
    answer, receipt = bind(root, supplied)
    required = {name: np.asarray(spec['required'], dtype=bool)
                for name, spec in answer['profile']['tables'].items()}
    # Freeze declared geometry before recovery, independent of worker output.
    for name, spec in answer['profile']['tables'].items():
        mask = np.asarray(spec['required'])
        if mask.dtype.kind != 'b' or list(mask.shape) != spec['shape']:
            raise ValueError(f'invalid required geometry: {name}')
    # Only what the answer key recorded before recovery counts as declared.
    declared = answer.get('declared_assumptions', {})
    result = dict(schema='hfinterop.recovery/1', receipt=receipt, cells={})
    write_json(root / 'receipt.json', receipt)
    for analyzer in analyzers:
        print(f'receipts: {analyzer}: {root.name}', flush=True)
        target = root / analyzer
        target.mkdir()
        worker, output, evidence = {}, {}, {}
        failure = None
        try:
            recheck(root, receipt)
            with tempfile.TemporaryDirectory(prefix='hfinterop-recovery-') as temp:
                isolated = Path(temp)
                recordings = []
                for i, row in enumerate(answer['audio']):
                    if generated_independence and any(r['sha256'] == row['sha256'] for r in recordings):
                        continue
                    path = isolated / f'audio-{i:03d}.wav'
                    shutil.copyfile(root / row['path'], path)
                    verify_pin(path, row['sha256'])
                    recordings.append(dict(path=str(path), sha256=row['sha256']))
                manifest = dict(recordings=recordings, bandwidths=answer['profile']['bandwidths'],
                                hf_reference='corpus', hf_full_scan=full_scan, generated=True,
                                declared_assumptions=declared)
                manifest['generated_independence'] = generated_independence
                if analyzer == 'hfmodem':
                    command = [sys.executable, INTEROP / 'receipt_hf.py', isolated / 'inputs.json', isolated]
                    env = {k:os.environ[k] for k in ('HFMODEM_TREE','HFMODEM_INTEROP_ROOT') if k in os.environ}
                elif analyzer == 'vara-by-ear':
                    kit = load_kit(analyzer)
                    prepared = kit.prepared()
                    manifest['peer_requirements'] = list(kit.REQUIREMENTS)
                    command = [prepared['python'], '-I', '-B', kit.HERE / 'adapter.py',
                               kit.SOURCE, isolated / 'inputs.json', isolated]
                    env = kit.worker_env()
                else:
                    raise ValueError(f'unknown analyzer: {analyzer}')
                write_json(isolated / 'inputs.json', manifest)
                worker = run_process(command, isolated, env=env, timeout=timeout)
                for path in isolated.iterdir():
                    if path.is_file() and not path.name.startswith('audio-'):
                        shutil.copyfile(path, target / path.name)
                for row in recordings:
                    verify_pin(row['path'], row['sha256'])
                if worker['returncode'] != 0 or worker['error'] or worker.get('live_processes'):
                    raise ValueError(f'worker failure: {worker}')
                worker['artifacts'] = {p.name:file_hash(p) for p in target.iterdir() if p.is_file()}
                output = load_arrays(target / 'tables.npz')
                evidence = json.loads((target / 'recovery.json').read_text())
                for field in ('unresolved', 'assumptions'):
                    reasons = evidence.get(field, {})
                    if not isinstance(reasons, dict) or any(not isinstance(v, str) or not v for v in reasons.values()):
                        raise ValueError(f'invalid {field} evidence')
            for name, pin in worker.get('artifacts', {}).items():
                verify_pin(target / name, pin)
            recheck(root, receipt)
        except (OSError, ValueError, RuntimeError, KeyError, EOFError, zipfile.BadZipFile) as exc:
            failure = str(exc)
        # Only the scoring parent opens the selected answer arrays.
        try:
            recheck(root, receipt)
            left = load_arrays(root / answer['npz']['path'])
        except (OSError, ValueError, EOFError, zipfile.BadZipFile) as exc:
            failure, left = f'failed binding: {exc}', {}
            receipt['binding_ok'] = False
        reasons = dict.fromkeys(required, failure) if failure else dict(evidence.get('unresolved', {}))
        if answer.get('generator', {}).get('algorithm') == 'xara-keygen' and 'name_space' not in declared:
            for name in required:
                reasons[name] = '; '.join(filter(None, (reasons.get(name),
                    'named keying requires a declared name space')))
        known = {n: np.asarray(d['known']) for n, d in answer['arrays'].items()}
        score = compare_v02(left, output, required, relation='key-derived', known={'left': known},
                            unresolved={'right': reasons},
                            assumptions={'right': evidence.get('assumptions', {})},
                            declared={entry['label'] for entry in declared.values()})
        # Model-expanded recovery leaves direct observation masks false.
        score.update(worker=worker, error=failure, observed_policy='model-expanded; observed masks false')
        result['cells'][analyzer] = score
        write_json(root / 'result.json', result)
    recheck(root, receipt)
    write_json(root / 'receipt.json', receipt)
    return result


def main(argv=None):
    from receipt_producers import PRODUCERS
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--producer', choices=PRODUCERS)
    parser.add_argument('--name', default='builtin')
    parser.add_argument('--analyzer', action='append', choices=('hfmodem', 'vara-by-ear'))
    parser.add_argument('--timeout', type=float, default=600)
    parser.add_argument('--hf-full-scan', action='store_true')
    parser.add_argument('--answer-json', type=Path)
    parser.add_argument('--answer-npz', type=Path)
    parser.add_argument('--audio', action='append', type=Path, default=[])
    parser.add_argument('--answer-json-sha256', action='append', default=[])
    parser.add_argument('--answer-npz-sha256', action='append', default=[])
    parser.add_argument('--audio-sha256', action='append', default=[])
    args = parser.parse_args(sys.argv[2:] if argv is None else argv)
    try:
        if args.out.exists():
            raise ValueError('--out must be fresh')
        supplied = None
        external = bool(args.answer_json or args.answer_npz or args.audio)
        if external:
            if args.producer or not (args.answer_json and args.answer_npz and args.audio):
                raise ValueError('choose a producer or a complete external answer/audio set')
            if len(args.answer_json_sha256) != 1 or len(args.answer_npz_sha256) != 1:
                raise ValueError('supply exactly one answer JSON and NPZ pin')
            supplied = external_pins(args.answer_json, args.answer_npz, args.audio,
                                     args.answer_json_sha256[0], args.answer_npz_sha256[0], args.audio_sha256)
        elif not args.producer or args.answer_json_sha256 or args.answer_npz_sha256 or args.audio_sha256:
            raise ValueError('select --producer; external pins require external inputs')
        args.out = args.out.resolve()
        args.out.mkdir(parents=True)
        if external:
            answer = json.loads(args.answer_json.read_text())
            shutil.copyfile(args.answer_json, args.out / 'answer.json')
            verify_pin(args.out / 'answer.json', supplied['answer_json'])
            if answer['npz']['path'] != 'answer.npz':
                raise ValueError('canonical answer NPZ path must be answer.npz')
            shutil.copyfile(args.answer_npz, args.out / 'answer.npz')
            verify_pin(args.out / 'answer.npz', supplied['answer_npz'])
            if len(answer['audio']) != len(args.audio):
                raise ValueError('external audio count differs from answer')
            # Match bytes by hash, never by caller ordering or an untrusted path.
            by_hash = {file_hash(p): p for p in args.audio}
            for row in answer['audio']:
                source = by_hash[row['sha256']]
                target = local_path(args.out, row['path'])
                if target.exists():
                    raise ValueError('duplicate external destination')
                shutil.copyfile(source, target)
                verify_pin(target, supplied['audio'][str(source.resolve())])
        else:
            from receipt_producers import produce
            produce(args.producer, args.name, args.out, timeout=args.timeout)
        result = recover(args.out, args.analyzer or ('hfmodem', 'vara-by-ear'), args.timeout,
                         args.hf_full_scan, supplied)
        return 0 if all(c['complete_key_pass'] for c in result['cells'].values()) and all(
            row['ok'] for row in recovery_outcomes(result['cells']).values()) else 1
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        print(f'receipts: {exc}', file=sys.stderr)
        return 2
