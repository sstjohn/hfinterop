# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Commands: setup, plan, run, results, selftest."""
import argparse
import json
from pathlib import Path
import sys

EXIT = {'pass': 0, 'fail': 1, 'error': 2}


def table(rows):
    widths = [max(len(str(row[k])) for row in rows) for k in range(len(rows[0]))]
    return '\n'.join('  '.join(str(cell).ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows)


def tally(counts):
    return ', '.join(f'{count} {name}' for name, count in counts.items() if count) or 'none'


def report(result):
    parts = [f'{result["status"]}: {len(result["findings"])} findings, {len(result["errors"])} errors, {result["trials"]} trials']
    parts.append(table([('mode', 'encoder', 'decoder', 'encoded', 'decoded'), *(
        (row['mode'], row['encoder'], row['decoder'], tally(row['encoded']), tally(row['decoded'])) for row in result['cross_feed'])]))
    lines = [('mode', 'decoder', 'condition', '50% SNR (dB)', '95% interval', 'false decodes')]
    for row in result['thresholds']:
        point = row['threshold']
        lines.append((row['mode'], row['decoder'], row['condition'], point['outside'] or f'{point["snr_db"]:.2f}',
                      ' to '.join('outside' if value is None else f'{value:.2f}' for value in (point['low_db'], point['high_db'])),
                      row['false_decodes']))
    parts.append(table(lines))
    parts.append(table([('mode', 'decoder', 'noise slots', 'with a sure decode', 'with an unsure one'), *(
        (row['mode'], row['decoder'], row['slots'], *(f'{row[kind]["slots"]} (at most {row[kind]["upper"]:.3%})'
                                                       for kind in ('sure', 'unsure'))) for row in result['noise_alone'])]))
    grouped = {}
    for item in result['findings']:
        detail = item.get('quantity') or item['message']
        grouped.setdefault((item['mode'], item['encoder'], item.get('decoder', ''), item['kind']), []).append(detail)
    if grouped:
        parts.append('\n'.join(f'{" / ".join(filter(None, group))}: {"; ".join(dict.fromkeys(details))}'
                               for group, details in grouped.items()))
    parts += [f'error: {row["task"]}: {row["error"]}' for row in result['errors'][:20]]
    return '\n\n'.join(parts)


def parse(argv):
    parser = argparse.ArgumentParser(prog='hfinterop weak-signal', description='Check FT8 and WSPR implementations.')
    commands = parser.add_subparsers(dest='command', required=True)
    setup = commands.add_parser('setup', help='fetch and build the pinned implementations')
    setup.add_argument('name', nargs='*')
    plan = commands.add_parser('plan', help='write a plan')
    plan.add_argument('--out', type=Path, required=True)
    plan.add_argument('--implementation', type=Path, action='append', metavar='TOML')
    plan.add_argument('--mode', action='append', choices=('FT8', 'WSPR'))
    plan.add_argument('--seed', default='0' * 32)
    plan.add_argument('--slots', type=int, help='slots at each SNR')
    plan.add_argument('--noise-slots', type=int)
    run = commands.add_parser('run', help='run a plan')
    run.add_argument('plan', type=Path)
    run.add_argument('--out', type=Path, required=True)
    run.add_argument('--workers', type=int, default=1)
    commands.add_parser('results', help='print a finished run').add_argument('run', type=Path)
    commands.add_parser('selftest', help='run the checks', add_help=False)
    return parser.parse_known_args(argv)


def main(argv=None):
    args, rest = parse(argv)
    if args.command == 'selftest':
        import pytest
        return pytest.main(['--noconftest', '-p', 'no:cacheprovider', str(Path(__file__).with_name('checks.py')), *rest])
    if rest:
        parse([args.command, '--help'])
    try:
        if args.command == 'setup':
            from weak_signal import sources
            for name in args.name or sources.pins():
                if name not in sources.pins():
                    raise ValueError(f'unknown implementation: {name}')
                sources.setup(name)
                print(f'Ready: {name} {sources.pins()[name]["tag"]}, {sources.cache() / name / "build.json"}')
            return 0
        if args.command == 'plan':
            from weak_signal import planning, running
            plan = planning.build(args.implementation, modes=args.mode, seed=args.seed, slots=args.slots,
                                  noise_slots=args.noise_slots)
            args.out.write_text(running.dump(plan))
            print(f'{len(running.schedule(plan))} trials: {args.out}')
            return 0
        from weak_signal import planning, running
        if args.command == 'run':
            if args.workers < 1:
                raise ValueError('--workers must be positive')
            running.quiet()

            def progress(done, total):
                if done % 500 == 0 or done == total:
                    print(f'{done}/{total}', file=sys.stderr, flush=True)
            result = running.run(planning.load(args.plan), args.out, args.workers, progress)
        else:
            result = running.load(args.run)
        print(report(result))
        return EXIT[result['status']]
    except (RuntimeError, ValueError, OSError, KeyError, json.JSONDecodeError) as error:
        print(f'{type(error).__name__}: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
