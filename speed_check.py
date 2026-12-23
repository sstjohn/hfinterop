# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Compare shared speed-pass changes with retained sources and identical cells.

The native plan mode requires a freshly validated plan and prepared kits. The
standalone mode exercises the complete runner with an RX-dependent native double.
"""
import argparse
from contextlib import contextmanager
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
MODULES = ('channel_filters', 'interop_channel', 'propagation_channel', 'single_impl.audio', 'ardop.audio',
           'throughput_runner', 'shrike.flow', 'sweep_runner')


class Sources(importlib.abc.MetaPathFinder):
    def __init__(self, root):
        self.root = root

    def find_spec(self, fullname, path=None, target=None):
        name = fullname.removeprefix('hfinterop.')
        if name in MODULES:
            source = self.root / (name.replace('.', '/') + '.py')
            return importlib.util.spec_from_file_location(fullname, source)
        return None


@contextmanager
def sources(root):
    finder = Sources(root)
    sys.meta_path.insert(0, finder)
    popen = subprocess.Popen

    def launch(argv, *args, **kwargs):
        if isinstance(argv, (list, tuple)) and argv:
            command = list(map(str, argv))
            interpreter = 3 if command[0] == '/usr/bin/sandbox-exec' and command[1:2] == ['-f'] else 0
            if len(command) <= interpreter or 'python' not in Path(command[interpreter]).name:
                return popen(argv, *args, **kwargs)
            for i, item in enumerate(command[interpreter+1:], interpreter+1):
                path = Path(item)
                if path.suffix == '.py' and path.is_absolute() and path.is_relative_to(ROOT):
                    # The same descriptor and preflight remain visible in the row;
                    # only computational imports inside Python adapters differ.
                    command = command[:i] + [str(ROOT/'speed_check.py'), '--adapter',
                              '--source', str(root), '--', item] + command[i+1:]
                    break
            argv = command
        return popen(argv, *args, **kwargs)

    subprocess.Popen = launch
    try:
        yield
    finally:
        subprocess.Popen = popen
        sys.meta_path.remove(finder)


def adapter(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument('--adapter', action='store_true')
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[0] == '--' else args.command
    sys.argv = command
    sys.path.insert(0, str(Path(command[0]).parent))
    with sources(args.source):
        runpy.run_path(command[0], run_name='__main__')


def worker(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--cell', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--standalone', action='store_true')
    parser.add_argument('--profile', action='store_true')
    args = parser.parse_args(argv)
    sys.path.insert(0, str(ROOT))
    with sources(args.source):
        from signum.speed_check import run
        row = run(json.loads(args.cell.read_text()), args.out,
                  standalone=args.standalone, profile=args.profile)
    return 0 if row['infrastructure_status'] == 'ok' else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--standalone', action='store_true')
    parser.add_argument('--plan', type=Path)
    parser.add_argument('--cell-index', type=int, default=0)
    parser.add_argument('--seconds', type=float)
    parser.add_argument('--channel', choices=('identity/1', 'awgn/1', 'watterson-moderate/1'), default='identity/1')
    parser.add_argument('--profile', action='store_true')
    parser.add_argument('--optimized-first', action='store_true')
    args = parser.parse_args(argv)
    if args.standalone == bool(args.plan):
        parser.error('choose --standalone or --plan')
    import math
    if args.seconds is not None and (not math.isfinite(args.seconds) or args.seconds <= 1):
        parser.error('--seconds must be finite and greater than one')
    if args.plan and args.channel != 'identity/1':
        parser.error('--channel is only for standalone diagnostics')
    from signum.speed_check import standalone_cell, compare
    from interop_kit import sha256
    args.out.mkdir(parents=True, exist_ok=False)
    cell = standalone_cell(args.out) if args.standalone else json.loads(args.plan.read_text())['cells'][args.cell_index]
    if args.standalone:
        for value in (cell['channel'], cell.get('reverse_channel')):
            if value is not None:
                value['model'] = args.channel
                value['noise_enabled'] = args.channel != 'identity/1'
    seconds = args.seconds if args.seconds is not None else 1.1 if args.standalone else None
    if seconds is not None:
        resolved = cell['resolved']
        resolved['observation_samples'] = round(seconds*48000)
        resolved['deadlines']['close_seconds'] = .05 if args.standalone else 2
        resolved['workload']['post_close_seconds'] = .03 if args.standalone else 1
        resolved['capture_samples'] = resolved['observation_samples'] + round(48000*(
            resolved['deadlines']['close_seconds'] + resolved['workload']['post_close_seconds'])) + 480
    cell_path = args.out.resolve()/'cell.json'
    cell_path.write_text(json.dumps(cell, sort_keys=True, indent=2)+'\n')
    inventory = {label: {name: sha256(root/(name.replace('.', '/')+'.py')) for name in MODULES}
                 for label, root in (('reference', args.reference), ('optimized', ROOT))}
    (args.out/'sources.json').write_text(json.dumps(inventory, sort_keys=True, indent=2)+'\n')
    labels = ['optimized', 'reference'] if args.optimized_first else ['reference', 'optimized']
    statuses = {}
    for label in labels:
        source = args.reference.resolve() if label == 'reference' else ROOT
        command = [sys.executable, str(ROOT/'speed_check.py'), '--worker', '--source', str(source),
                   '--cell', str(cell_path), '--out', str(args.out.resolve()/label)]
        if args.standalone: command.append('--standalone')
        if args.profile: command.append('--profile')
        with (args.out/(label+'.worker.log')).open('wb') as log:
            if args.standalone:
                result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT,
                                        timeout=cell['resolved']['deadlines']['wall_seconds']+60)
            else:
                from interop_ipc import run_command
                result = run_command(command, stdout=log, stderr=subprocess.STDOUT,
                                     timeout=cell['resolved']['deadlines']['wall_seconds']+60,
                                     cwd=args.out.resolve())
        statuses[label] = result.returncode
    if not all((args.out/label/'observation.json').exists() for label in labels):
        result = dict(identical=False, failures=['worker did not produce observation'], worker_statuses=statuses)
    else:
        result = compare(args.out/'reference', args.out/'optimized')
        result['worker_statuses'] = statuses
        if any(statuses.values()):
            result['identical'] = False
            result['failures'].append('worker failed')
    (args.out/'comparison.json').write_text(json.dumps(result, sort_keys=True, indent=2)+'\n')
    print(json.dumps(result, sort_keys=True, indent=2))
    return int(not result['identical'])


if __name__ == '__main__':
    if '--adapter' in sys.argv[1:2]:
        adapter(sys.argv[1:])
    else:
        raise SystemExit(worker(sys.argv[1:]) if '--worker' in sys.argv[1:2] else main())
