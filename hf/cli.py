#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Build the pinned hfkernel and run its deterministic PACTOR-1 sessions."""
import argparse
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


def main(argv=None):
    from interop_kit import CAPS
    for name in CAPS:
        os.environ[name] = '1'
    os.setpriority(os.PRIO_PROCESS, 0, max(19, os.getpriority(os.PRIO_PROCESS, 0)))
    argv = list(sys.argv[1:] if argv is None else argv)
    tests = [str(HERE.parent / 'tests/test_hf.py')]
    if argv[:1] == ['selftest']:
        import pytest
        return pytest.main(['--noconftest', '-p', 'no:cacheprovider', *tests, *argv[1:]])
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('setup').add_argument('source', type=Path, help='git clone of DavidGriffith/hf')
    q = sub.add_parser('loopback')
    q.add_argument('--out', type=Path, required=True)
    q.add_argument('blocks', type=int, nargs='*', default=[480, 480, 137])
    q = sub.add_parser('pair')
    q.add_argument('--caller', choices=('hf', 'shrike'), required=True)
    q.add_argument('--out', type=Path, required=True)
    q.add_argument('--block', type=int, default=480)
    q.add_argument('--reverse', action='store_true')
    q.add_argument('--scenario', choices=('baseline', 'speed-down', 'irs-close'), default='baseline')
    q.add_argument('--blackout', type=int, nargs=2, metavar=('START', 'END'),
                   help='caller->answerer blackout in channel samples (speed-down)')
    q = sub.add_parser('compare')
    q.add_argument('first', type=Path)
    q.add_argument('second', type=Path)
    args = p.parse_args(argv)
    from hf import paths
    if args.command == 'setup':
        paths.setup(args.source)
        print(paths.RECEIPT)
        return 0
    if args.command == 'compare':
        from hf.pair import compare
        result = compare(args.first, args.second)
        print(json.dumps(result, indent=1))
        return 0 if result['identical'] else 1
    paths.validate()
    if args.command == 'loopback':
        from hf.loopback import main as loopback
        return loopback(paths.BINARY, args.out, args.blocks)
    from hf.pair import session
    result = session(args.out, caller=args.caller, block=args.block, reverse=args.reverse,
                     scenario=args.scenario, blackout=args.blackout)
    print(json.dumps({k: result[k] for k in ('outcome', 'failure', 'samples', 'exact', 'findings')}, indent=1))
    return 0 if result['outcome'] == 'delivery' else 1


if __name__ == '__main__':
    raise SystemExit(main())
