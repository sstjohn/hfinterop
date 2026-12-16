#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Build pinned conformance endpoints and record both-caller PACTOR pairs."""
import argparse
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))


def main(argv=None):
    from interop_kit import CAPS
    for name in (*CAPS, 'CARGO_BUILD_JOBS', 'RAYON_NUM_THREADS', 'NUMBA_NUM_THREADS'):
        os.environ[name] = '1'
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['selftest']:
        os.setpriority(os.PRIO_PROCESS, 0, max(19, os.getpriority(os.PRIO_PROCESS, 0)))
        import pytest
        return pytest.main(['--noconftest', '-p', 'no:cacheprovider', str(HERE.parent / 'tests/test_signum.py'), *argv[1:]])
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('setup', '_build'):
        q = sub.add_parser(name)
        q.add_argument('source', type=Path)
        q.add_argument('--decode-threads', type=int, choices=(0, 4), default=4)
    sub.add_parser('throughput-fixtures').add_argument('--out', type=Path, required=True)
    sub.add_parser('setup-hf').add_argument('source', type=Path)
    q = sub.add_parser('compare')
    q.add_argument('first', type=Path)
    q.add_argument('second', type=Path)
    for name in ('pair', 'matrix'):
        q = sub.add_parser(name)
        q.add_argument('--out', type=Path, required=True)
        q.add_argument('--decode-threads', type=int, choices=(0, 4), default=4)
        if name == 'pair':
            q.add_argument('--peer', choices=('shrike', 'hf'), required=True)
            q.add_argument('--protocol', choices=('pactor1', 'pactor2', 'pactor3'), required=True)
            q.add_argument('--caller', choices=('signum', 'shrike', 'hf'), required=True)
            q.add_argument('--scenario', choices=('baseline', 'speed-down', 'irs-close'), default='baseline')
            q.add_argument('--block', type=int, default=480)
            q.add_argument('--reverse', action='store_true')
            q.add_argument('--swap-sides', action='store_true')
            q.add_argument('--blackout', type=int, nargs=2)
        else:
            q.add_argument('--scenarios', nargs='+', choices=('baseline', 'speed-down', 'irs-close'), default=['baseline'])
    args = vars(parser.parse_args(argv))
    os.setpriority(os.PRIO_PROCESS, 0, max(19, os.getpriority(os.PRIO_PROCESS, 0)))
    command = args.pop('command')
    if 'decode_threads' in args:
        args['threads'] = args.pop('decode_threads')
    from signum import paths
    if command == 'setup':
        paths.setup(**args)
        return 0
    if command == '_build':
        from signum.build import build
        build(args['source'], paths.binary(args['threads']).parent, args['threads'])
        return 0
    if command == 'setup-hf':
        from signum import hf_peer
        hf_peer.setup(args['source'])
        return 0
    if command == 'throughput-fixtures':
        from signum.fixtures import smoke_admissions
        print(smoke_admissions(args['out']))
        return 0
    from signum import pair
    result = getattr(pair, 'session' if command == 'pair' else command)(**args)
    if command == 'pair':
        print(json.dumps({key: result[key] for key in ('outcome', 'samples', 'exact', 'findings')}, indent=2))
        return 2 if result['infrastructure_status'] != 'ok' else 1 if result['findings'] else 0
    print(json.dumps(result, indent=2))
    return 0 if result['identical' if command == 'compare' else 'deterministic'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
