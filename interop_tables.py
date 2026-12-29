# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Compare vara-by-ear corpus tables with hfmodem generator or corpus tables."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile

from interop_kit import CAPS, INTEROP, load_kit, niceness, sha256

LADDER = {500: 13, 2300: 16, 2750: 17}
# OFDM also feeds absolute QAM detection, so its phasors stay absolute.
DIFFERENTIAL = {'psk_phasors'}
PHASORS = DIFFERENTIAL | {'ofdm_phasors'}


def table_names(bandwidths):
    names = {'whitener', 'psk_phasors', 'ofdm_phasors'}
    for bw in bandwidths:
        for slot in range(LADDER[bw]):
            fields = ('hops', 'pilot_indices', 'pilot_values') if slot < (3 if bw == 500 else 4) else ('markers',)
            names.update(f'{bw}/r{slot:02d}/{field}' for field in ('channel', 'turbo', *fields))
    return names


def file_hash(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def corpus_files(path):
    path = Path(path).expanduser().resolve()
    candidates = sorted(path.rglob('*')) if path.is_dir() else [path]
    files = sorted({p.resolve() for p in candidates if p.is_file() and p.suffix.lower() in ('.wav', '.flac')})
    if not files:
        raise ValueError('corpus must be a WAV/FLAC file or a directory containing recordings')
    return files


def input_metadata(files):
    paths = set()
    for path in files:
        paths.add(path.with_suffix('.json'))
        paths.update(path.parent / name for name in
                     ('kiwi.json', 'provenance.json', 'tap.json', 'host.jsonl', 'events.jsonl', 'arm.log'))
    return [dict(path=str(path), bytes=path.stat().st_size, sha256=file_hash(path))
            for path in sorted(paths) if path.is_file()]


def comparison_coverage(name, a, b):
    import numpy as np
    known_a, known_b = np.isfinite(a), np.isfinite(b)
    known = known_a & known_b
    coverage = {}
    if name in PHASORS:
        coverage = dict(hfmodem=dict(known=int(known_a.sum()), total=a.size),
                        vara_by_ear=dict(known=int(known_b.sum()), total=b.size),
                        cells=dict(known=int(known.sum()), total=known.size))
    if name in DIFFERENTIAL:
        pairs = known[:, :-1] & known[:, 1:]
        coverage['pairs'] = dict(known=int(pairs.sum()), total=pairs.size)
    return known, coverage


def comparison_entries(name, a, b):
    """Return values and their shared known mask.
    Pair indices identify the left cell."""
    import numpy as np
    known, coverage = comparison_coverage(name, a, b)
    if name in DIFFERENTIAL:
        known = known[:, :-1] & known[:, 1:]
        with np.errstate(invalid='ignore', over='ignore'):
            a, b = a[:, :-1].conj() * a[:, 1:], b[:, :-1].conj() * b[:, 1:]
    return a, b, known, coverage


def entry_matches(a, b, *, floating, atol, rtol):
    import numpy as np
    if not floating:
        return a == b
    with np.errstate(invalid='ignore', over='ignore'):
        return (np.isfinite(a) & np.isfinite(b) &
                (np.abs(a - b) <= atol + rtol * np.maximum(np.abs(a), np.abs(b))))


def nonunit_differences(name, a, b, *, atol, rtol):
    """Check original cells for amplitude defects before forming PSK products."""
    import numpy as np
    if name not in DIFFERENTIAL:
        return None
    known, coverage = comparison_coverage(name, a, b)
    bad, sides = np.zeros(a.shape, bool), []
    for side, values in (('hfmodem', a), ('vara-by-ear', b)):
        with np.errstate(invalid='ignore', over='ignore'):
            invalid = known & ~entry_matches(np.abs(values), np.ones(a.shape),
                                             floating=True, atol=atol, rtol=rtol)
        if invalid.any():
            sides.append(side)
            bad |= invalid
    indices = np.argwhere(bad)
    if not len(indices):
        return None
    return dict(comparison='unit magnitude', comparable_entries=int(known.sum()),
                mismatches=len(indices), first_mismatch=indices[0].tolist(), nonunit_sides=sides,
                first_entries=[dict(index=ix.tolist(), hfmodem=str(a[tuple(ix)].item()),
                                    vara_by_ear=str(b[tuple(ix)].item())) for ix in indices[:5]],
                coverage=coverage)


def coverage_summary(coverage):
    cells = coverage['cells']
    text = f'coverage: {cells["known"]}/{cells["total"]} cells known on both sides'
    if 'pairs' in coverage:
        pairs = coverage['pairs']
        text += f'; {pairs["known"]}/{pairs["total"]} adjacent pairs comparable'
    return text


def compare(left, right, expected, *, atol, rtol, unresolved=None, assumptions=None):
    import numpy as np
    unresolved = unresolved or {}
    assumptions = assumptions or {}
    rows = {}
    names = set(left) | set(right) | set(expected)
    names.update(name for reasons in unresolved.values() for name in reasons)
    names.update(name for reasons in assumptions.values() for name in reasons)
    for name in sorted(names):
        row = rows[name] = dict(agree=False, status='disagree')
        reasons = [f'{side}: {reasons[name]}' for side, reasons in unresolved.items() if name in reasons]
        conditions = {side: reasons[name] for side, reasons in assumptions.items() if name in reasons}
        if conditions:
            row['assumptions'] = conditions
        missing = [side for side, values in (('hfmodem', left), ('vara-by-ear', right)) if name not in values]
        if missing:
            row['missing'] = missing
            reasons.append('missing table: ' + ', '.join(missing))
        if missing:
            row.update(status='unresolved', reason='; '.join(reasons))
            continue
        if reasons:
            row.update(status='unresolved', reason='; '.join(reasons))
        a, b = np.asarray(left[name]), np.asarray(right[name])
        row.update(hfmodem_shape=list(a.shape), vara_by_ear_shape=list(b.shape))
        if name not in expected:
            row['reason'] = 'unexpected table'
            continue
        if a.shape != b.shape or not a.size:
            row['reason'] = 'shape differs or table is empty'
            continue
        floating = name in PHASORS
        row['comparison'] = ('adjacent-pair products' if name in DIFFERENTIAL else
                             'tolerance' if floating else 'exact')
        if a.dtype.kind not in ('fc' if floating else 'iu') or b.dtype.kind not in ('fc' if floating else 'iu'):
            row['reason'] = 'invalid table dtype'
            continue
        if name in DIFFERENTIAL and a.ndim != 2:
            row['reason'] = 'differential table must have rows and columns'
            continue
        unit_error = nonunit_differences(name, a, b, atol=atol, rtol=rtol)
        if unit_error:
            row.update({key: value for key, value in unit_error.items()
                        if key not in ('first_entries', 'comparable_entries')})
            row.update(status='disagree', reason=(
                f'{unit_error["mismatches"]} non-unit phasor cell(s); '
                f'first cell {unit_error["first_mismatch"]}; '
                f'side(s): {", ".join(unit_error["nonunit_sides"])}; '
                + coverage_summary(unit_error['coverage'])))
            if reasons:
                row['reason'] += '; ' + '; '.join(reasons)
            continue
        a, b, known, coverage = comparison_entries(name, a, b)
        if coverage:
            row['coverage'] = coverage
        matches = entry_matches(a, b, floating=floating, atol=atol, rtol=rtol)
        if floating:
            with np.errstate(invalid='ignore', over='ignore'):
                maximum = float(np.abs(a - b)[known].max()) if known.any() else math.nan
            row['max_abs_error'] = maximum if math.isfinite(maximum) else None
        bad = np.argwhere(known & ~matches)
        row.update(mismatches=len(bad), first_mismatch=bad[0].tolist() if len(bad) else None)
        if reasons:
            row['reason'] = '; '.join(reasons)
        elif not known.any():
            row.update(status='unresolved', reason='no comparable entries')
        else:
            row.update(agree=not len(bad), status='disagree' if len(bad) else 'agree',
                       reason=(f'{len(bad)} mismatched element(s)' if len(bad) else
                               'within tolerance' if floating else 'exact match'))
        if coverage:
            row['reason'] += '; ' + coverage_summary(coverage)
    for row in rows.values():
        conditional(row)
        row['label'] = table_label(row)
    return rows


def conditional(row):
    """A restricted search can miss the true state but cannot invent a matching one:
    agreement under a search assumption stands, labelled conditional; a difference
    under it is unresolved, since the true state may lie outside the search."""
    conditions = row.get('assumptions')
    if not conditions:
        return
    assumed = '; '.join(f'{side}: assumes={reason}' for side, reason in conditions.items())
    if row['status'] == 'agree':
        row.update(conditional=True, reason=f"{row['reason']}; conditional on {assumed}")
    elif row['status'] == 'disagree':
        row.update(status='unresolved', reason=f"{row.get('reason', 'disagree')} under {assumed}")


def compare_v02(left, right, required, *, relation, known=None, observed=None,
                unresolved=None, assumptions=None, declared=None, atol=1e-7, rtol=1e-6):
    """Score declared 0.2 geometry with separate semantics from the 0.1.1 comparator.

    ``required`` maps table names to boolean masks in canonical axis order.
    Evidence maps use sides ``left`` and ``right``, then table names.
    Known masks default to finite cells.
    Observed masks default to false.
    The caller validates binding.
    The caller supplies worker/binding failures as unresolved reasons on every affected table before accepting the report.

    ``declared`` lists assumptions recorded in the answer key before recovery.
    A right-side assumption can support key-derived agreement only when declared.
    Reports label that assumption. Other assumptions keep tables unresolved.
    """
    import numpy as np
    if relation not in ('key-key', 'key-derived', 'derived-derived'):
        raise ValueError('relation must be key-key, key-derived or derived-derived')
    if not all(math.isfinite(value) and value >= 0 for value in (atol, rtol)):
        raise ValueError('tolerances must be finite and nonnegative')
    known, observed = known or {}, observed or {}
    unresolved, assumptions = unresolved or {}, assumptions or {}
    for evidence in (known, observed, unresolved, assumptions):
        if set(evidence) - {'left', 'right'}:
            raise ValueError('evidence sides must be left or right')
    names = set(left) | set(right) | set(required)
    for evidence in (known, observed, unresolved, assumptions):
        names.update(name for tables in evidence.values() for name in tables)
    rows = {}

    def mask(value, shape):
        result = np.asarray(value)
        if result.dtype.kind != 'b' or result.shape != shape:
            raise ValueError('mask must be boolean and match declared shape')
        return result

    def counts(shared, needed):
        return dict(known=int(shared.sum()), total=shared.size,
                    required=int(needed.sum()), covered=int((shared & needed).sum()))

    for name in sorted(names):
        row = rows[name] = dict(agree=False, status='unresolved', complete=False,
                               observed_complete=False)
        reasons = [f'{side}: {tables[name]}' for side, tables in unresolved.items() if name in tables]
        conditions = {side: tables[name] for side, tables in assumptions.items() if name in tables}
        if conditions:
            row['assumptions'] = conditions
            accepted = relation == 'key-derived' and (declared is None or conditions.get('right') in declared)
            row['declared_assumption'] = bool(accepted and declared is not None and 'right' in conditions)
            reasons.extend(f'{side}: assumes={reason}' for side, reason in conditions.items()
                           if side != 'right' or not accepted)

        def stop(reason, status='unresolved'):
            row.update(status='unresolved' if reasons else status,
                       reason='; '.join([*reasons, reason]))

        if name not in required:
            stop('unexpected table', 'disagree')
            continue
        missing = [side for side, tables in (('left', left), ('right', right)) if name not in tables]
        if missing:
            row['missing'] = missing
            stop('missing table: ' + ', '.join(missing))
            continue
        a, b = np.asarray(left[name]), np.asarray(right[name])
        row.update(left_shape=list(a.shape), right_shape=list(b.shape))
        need = np.asarray(required[name])
        if need.dtype.kind != 'b':
            stop('required mask must be boolean')
            continue
        if not a.size or not b.size or not need.any():
            stop('empty table or no required entries')
            continue
        if a.shape != b.shape or a.shape != need.shape:
            stop('shape differs from declared geometry', 'disagree')
            continue
        floating = name in PHASORS
        differential = name in DIFFERENTIAL and relation != 'key-key'
        if a.dtype.kind not in ('fc' if floating else 'iu') or b.dtype.kind not in ('fc' if floating else 'iu'):
            stop('invalid table dtype', 'disagree')
            continue
        if name in DIFFERENTIAL and a.ndim != 2:
            stop('PSK table must have rows and columns', 'disagree')
            continue
        masks, observations = {}, {}
        try:
            for side, values in (('left', a), ('right', b)):
                masks[side] = mask(known.get(side, {}).get(name, np.isfinite(values)), a.shape)
                if (masks[side] & ~np.isfinite(values)).any():
                    raise ValueError('known mask includes nonfinite cells')
                observations[side] = mask(observed.get(side, {}).get(name, np.zeros(a.shape, bool)), a.shape)
                if (observations[side] & ~masks[side]).any():
                    raise ValueError('observed mask includes unknown cells')
        except ValueError as error:
            stop(str(error))
            continue
        shared = masks['left'] & masks['right']
        cells = shared & need
        seen = (observations['right'] if relation == 'key-derived' else
                observations['left'] & observations['right']) & cells
        coverage = row['coverage'] = dict(
            left=dict(known=int(masks['left'].sum()), total=a.size),
            right=dict(known=int(masks['right'].sum()), total=b.size),
            cells=counts(shared, need), observed_cells=counts(seen, need))
        comparable, needed, observed_entries = cells, need, seen
        x, y = a, b
        if differential:
            needed = need[:, :-1] & need[:, 1:]
            pairs = shared[:, :-1] & shared[:, 1:]
            comparable = pairs & needed
            observed_entries = seen[:, :-1] & seen[:, 1:]
            coverage['pairs'] = counts(pairs, needed)
            coverage['observed_pairs'] = counts(observed_entries, needed)
            with np.errstate(invalid='ignore', over='ignore'):
                x, y = a[:, :-1].conj() * a[:, 1:], b[:, :-1].conj() * b[:, 1:]
        row['comparison'] = ('adjacent-pair products' if differential else
                             'tolerance' if floating else 'exact')
        bad = comparable & ~entry_matches(x, y, floating=floating, atol=atol, rtol=rtol)
        if name in DIFFERENTIAL:
            unit_bad = [cells & ~entry_matches(np.abs(values), np.ones(a.shape),
                                               floating=True, atol=atol, rtol=rtol) for values in (a, b)]
            if any(errors.any() for errors in unit_bad):
                bad, x, y = unit_bad[0] | unit_bad[1], a, b
                comparable = cells
                row['comparison'] = 'unit magnitude'
                row['nonunit_sides'] = [side for side, errors in zip(('left', 'right'), unit_bad) if errors.any()]
        indices = np.argwhere(bad)
        row.update(comparable_entries=int(comparable.sum()), mismatches=len(indices),
                   first_mismatch=indices[0].tolist() if len(indices) else None,
                   first_entries=[dict(index=ix.tolist(), left=str(x[tuple(ix)].item()),
                                       right=str(y[tuple(ix)].item())) for ix in indices[:5]])
        if reasons:
            stop('comparison diagnostics retained')
        elif len(indices):
            stop(f'{len(indices)} mismatched element(s)', 'disagree')
        elif not comparable.any():
            stop('no comparable entries')
        else:
            complete = bool(np.all(shared[need]) and np.all(comparable[needed]))
            row.update(agree=True, status='agree', reason='agreement on reported coverage',
                       complete=complete,
                       observed_complete=bool(complete and relation != 'key-key' and
                                              np.all(seen[need]) and np.all(observed_entries[needed])))
    for row in rows.values():
        row['label'] = table_label(row)
    return dict(semantics='0.2', relation=relation, tables=rows,
                complete_key_pass=bool(required) and relation != 'derived-derived' and
                                  all(row['complete'] for row in rows.values()),
                observed_recovery_pass=bool(required) and relation == 'key-derived' and
                                       all(row['observed_complete'] for row in rows.values()))


def table_label(row):
    if row.get('declared_assumption'):
        return f"{row['status']} (assumption: {row['assumptions']['right']})"
    conditions = '; '.join(f'{side}: {reason}' for side, reason in row.get('assumptions', {}).items())
    return row['status'] + (f' ({conditions})' if conditions else '')


def first_differences(left, right, rows, *, atol, rtol):
    """Report differences in comparable entries.
    Preserve unresolved table verdicts."""
    import numpy as np
    out = {}
    for name in sorted(set(left) & set(right)):
        a, b = np.asarray(left[name]), np.asarray(right[name])
        floating = name in PHASORS
        if (a.shape != b.shape or not a.size or
                (name in DIFFERENTIAL and a.ndim != 2) or
                a.dtype.kind not in ('fc' if floating else 'iu') or
                b.dtype.kind not in ('fc' if floating else 'iu')):
            continue
        unit_error = nonunit_differences(name, a, b, atol=atol, rtol=rtol)
        if unit_error:
            out[name] = dict(status=rows[name]['status'], **unit_error)
            continue
        a, b, known, coverage = comparison_entries(name, a, b)
        bad = np.argwhere(known & ~entry_matches(a, b, floating=floating, atol=atol, rtol=rtol))
        if len(bad):
            out[name] = dict(status=rows[name]['status'], comparison=rows[name].get('comparison'),
                             comparable_entries=int(known.sum()),
                             mismatches=len(bad), first_entries=[
                                 dict(index=ix.tolist(), hfmodem=str(a[tuple(ix)].item()),
                                      vara_by_ear=str(b[tuple(ix)].item())) for ix in bad[:5]])
            if coverage:
                out[name]['coverage'] = coverage
    return out


def nonnegative(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError('must be finite and nonnegative')
    return number


def positive(value):
    number = nonnegative(value)
    if number == 0:
        raise argparse.ArgumentTypeError('must be positive')
    return number


def run_worker(command, destination, env, timeout):
    from interop_receipts import run_process
    try:
        return run_process(command, destination, env=env, timeout=timeout)
    except OSError as error:
        return dict(returncode=None, error=str(error), live_processes=0)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--corpus', required=True, type=Path, help='Select a received-audio WAV/FLAC file or directory. Inputs remain in place.')
    p.add_argument('--out', required=True, type=Path, help='Select a fresh evidence directory.')
    p.add_argument('--bw', type=int, choices=tuple(LADDER), action='append', help='Select a bandwidth. Repeat for multiple bandwidths. Default: all three.')
    p.add_argument('--atol', type=nonnegative, default=1e-7)
    p.add_argument('--rtol', type=nonnegative, default=1e-6)
    p.add_argument('--timeout', type=positive, default=1800, help='Set the worker timeout in seconds. Default: 1800.')
    p.add_argument('--hf-tables', choices=('generator', 'corpus'), default='generator',
                   help="Select hfmodem's tables: its built-in on-air generator or derivation from the corpus. Default: generator.")
    p.add_argument('--hf-full-scan', action='store_true',
                   help='Search all hfmodem gap states with --hf-tables corpus. This replaces the default restricted Randomize prepass. '
                        'Assumed results remain unresolved.')
    args = p.parse_args(sys.argv[2:] if argv is None else argv)
    if args.hf_full_scan and args.hf_tables != 'corpus':
        p.error('--hf-full-scan requires --hf-tables corpus')
    out = args.out.expanduser().resolve()
    try:
        if out.exists():
            raise ValueError('--out must be a fresh directory')
        files = corpus_files(args.corpus)
        kit = load_kit('vara-by-ear')
        receipt = kit.prepared()
        out.mkdir(parents=True)
    except (OSError, ValueError, RuntimeError) as error:
        print(f'tables: {error}', file=sys.stderr)
        return 2
    started = time.monotonic()
    result = dict(schema_version=6, command='tables', agree=False,
                  bandwidths=sorted(set(args.bw or LADDER)), atol=args.atol, rtol=args.rtol,
                  hf_tables=args.hf_tables, hf_full_scan=args.hf_full_scan,
                  workers={}, tables={}, vara_by_ear=receipt,
                  runtime=dict(python=sys.version, thread_caps={k: os.environ.get(k) for k in CAPS},
                               nice=niceness()),
                  harness={name: sha256(INTEROP / name) for name in
                           ('interop_tables.py', 'tables_hf.py', 'interop_kit.py', 'vara-by-ear/adapter.py')})
    try:
        manifest = dict(bandwidths=result['bandwidths'], hf_tables=args.hf_tables,
                        hf_full_scan=args.hf_full_scan,
                        peer_requirements=list(kit.REQUIREMENTS),
                        metadata=input_metadata(files), recordings=[dict(path=str(path),
                        bytes=path.stat().st_size, sha256=file_hash(path)) for path in files])
        manifest_path = out / 'inputs.json'
        manifest_path.write_text(json.dumps(manifest, indent=2) + '\n')
        commands = {
            'hfmodem': ([sys.executable, INTEROP / 'tables_hf.py', manifest_path, out / 'hfmodem'], dict(os.environ)),
            'vara-by-ear': ([receipt['python'], '-I', '-B', kit.HERE / 'adapter.py', kit.SOURCE,
                             manifest_path, out / 'vara-by-ear'], kit.worker_env()),
        }
        for name, (command, env) in commands.items():
            destination = out / name
            destination.mkdir()
            print(f'tables: running {name}; log {destination / "worker.log"}', flush=True)
            result['workers'][name] = run_worker(command, destination, env, args.timeout)
        import numpy as np
        outputs, unresolved, assumptions = {}, {}, {}
        for name in commands:
            worker = result['workers'][name]
            worker['log'] = str(out / name / 'worker.log')
            path = out / name / 'tables.npz'
            outputs[name] = {}
            try:
                if path.is_file() and worker['returncode'] == 0:
                    with np.load(path, allow_pickle=False) as archive:
                        outputs[name] = {key: archive[key] for key in archive.files}
                    worker['tables_sha256'] = file_hash(path)
                    recovery = out / name / 'recovery.json'
                    evidence = json.loads(recovery.read_text())
                    reasons = evidence.get('unresolved') if isinstance(evidence, dict) else None
                    if not isinstance(reasons, dict) or not all(
                            isinstance(reason, str) and reason for reason in reasons.values()):
                        raise ValueError('invalid unresolved table evidence')
                    unresolved[name] = reasons
                    conditions = evidence.get('assumptions', {})
                    if not isinstance(conditions, dict) or not all(
                            isinstance(reason, str) and reason for reason in conditions.values()):
                        raise ValueError('invalid table assumption evidence')
                    assumptions[name] = worker['assumptions'] = conditions
                    if evidence.get('search'):
                        worker['search'] = evidence['search']
            except (OSError, ValueError, EOFError, zipfile.BadZipFile) as error:
                worker['error'] = f'cannot read worker evidence: {error}'
            if worker['returncode'] != 0 or worker.get('error') or worker.get('live_processes'):
                outputs[name] = {}
                detail = f'{name} worker failure: returncode={worker["returncode"]}'
                if worker.get('error'):
                    detail += f'; {worker["error"]}'
                worker['reason'] = detail + f'; log {worker["log"]}'
                log = Path(worker['log'])
                if log.is_file():
                    with log.open('rb') as stream:
                        stream.seek(max(0, log.stat().st_size - 8192))
                        worker['log_tail'] = stream.read().decode('utf-8', errors='replace').strip()
                unresolved[name] = dict.fromkeys(table_names(result['bandwidths']), worker['reason'])
        result['tables'] = compare(outputs['hfmodem'], outputs['vara-by-ear'], table_names(result['bandwidths']),
                                   atol=args.atol, rtol=args.rtol, unresolved=unresolved,
                                   assumptions=assumptions)
        changed = [r['path'] for r in [*manifest['recordings'], *manifest['metadata']]
                   if file_hash(r['path']) != r['sha256']]
        if changed:
            result['error'] = 'corpus changed during run'
            result['changed_inputs'] = changed
        result['first_differences'] = first_differences(
            outputs['hfmodem'], outputs['vara-by-ear'], result['tables'], atol=args.atol, rtol=args.rtol)
    except (OSError, ValueError, RuntimeError, ImportError) as error:
        result['error'] = str(error)
    if result.get('error'):
        # A run-level failure invalidates conclusions even if arrays were written.
        for name in sorted(table_names(result['bandwidths']) | set(result['tables'])):
            row = result['tables'].setdefault(name, {})
            reason = '; '.join(filter(None, (row.get('reason') if not row.get('agree') else None,
                                             result['error'])))
            row.update(agree=False, status='unresolved', reason=reason)
    for name, detail in result.get('first_differences', {}).items():
        detail['status'] = result['tables'][name]['status']
    for row in result['tables'].values():
        row['label'] = table_label(row)
    (out / 'first-differences.json').write_text(
        json.dumps(result.get('first_differences', {}), indent=2, allow_nan=False) + '\n')
    result['counts'] = {status: sum(r['status'] == status for r in result['tables'].values())
                        for status in ('agree', 'disagree', 'unresolved')}
    result['conditional_agree'] = sum(r['status'] == 'agree' and r.get('conditional', False)
                                      for r in result['tables'].values())
    result['agree'] = (bool(result['tables']) and not result.get('error')
                       and not result['counts']['disagree'] and not result['counts']['unresolved'])
    result['elapsed_seconds'] = time.monotonic() - started
    result['artifacts'] = {p.relative_to(out).as_posix(): file_hash(p) for p in sorted(out.rglob('*')) if p.is_file()}
    (out / 'result.json').write_text(json.dumps(result, indent=2, allow_nan=False) + '\n')
    counts = result['counts']
    outcome = ', '.join(s.upper() for s in ('disagree', 'unresolved') if counts[s]) or 'AGREE'
    lines = [f'Table comparison: {outcome}',
             f'{counts["agree"]} agree / {counts["disagree"]} disagree / {counts["unresolved"]} unresolved'
             + (f' ({result["conditional_agree"]} agree conditionally)' if result['conditional_agree'] else '') + '; '
             f'atol={args.atol:g}, rtol={args.rtol:g}',
             'hfmodem tables: ' + ('built-in on-air generator' if args.hf_tables == 'generator' else
                 'corpus; search: ' + ('full (--hf-full-scan)' if args.hf_full_scan else
                                      'restricted Randomize prepass (default; full fallback if needed)'))]
    if result.get('error'):
        lines.append(result['error'])
    for name, worker in result['workers'].items():
        if worker.get('search'):
            lines.append(f'{name} search: {json.dumps(worker["search"], sort_keys=True)}')
        if worker.get('reason'):
            lines.append(worker['reason'])
            if worker.get('log_tail'):
                lines.append(worker['log_tail'])
    lines += [f'{row["label"].upper()} {name}: {row["reason"]}' for name, row in result['tables'].items()]
    for name, detail in result.get('first_differences', {}).items():
        lines.append(f'DIAGNOSTIC {name} ({detail["status"]}): {detail["mismatches"]} differing '
                     f'entries of {detail["comparable_entries"]} comparable; '
                     f'first entries: {json.dumps(detail["first_entries"])}')
    (out / 'summary.txt').write_text('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    return 0 if result['agree'] else 1
