# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Commands: setup, run, results, selftest."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


def parse(argv):
    parser = argparse.ArgumentParser(prog='hfinterop voice', description='Score digital voice through the channel with a speech recognizer.')
    commands = parser.add_subparsers(dest='command', required=True)
    setup = commands.add_parser('setup', help='fetch and build the pinned components')
    setup.add_argument('name', nargs='*', help='freedv, whisper or piper; default: all')
    run = commands.add_parser('run', help='run pairs through conditions and score them')
    run.add_argument('--out', type=Path, required=True)
    run.add_argument('--pair', action='append', metavar='TX:RX', help='default: freedv:freedv, ssb:ssb and ssb-processed:ssb-processed')
    run.add_argument('--condition', action='append', metavar='COND',
                     help='clean, or MODEL@SNR such as awgn/1@6; default: clean')
    run.add_argument('--endpoint', action='append', type=Path, metavar='TOML', help='declare another endpoint')
    run.add_argument('--voice', action='append', help='LibriTTS-R reader ID; default: 3922, 6544, 6701, 3274')
    run.add_argument('--sentences', type=int, help='the first N sentences of the script; default: all 40')
    run.add_argument('--replicates', type=int, default=1, help='channel realizations per condition')
    run.add_argument('--seed', default='0'*32, help='128-bit channel root seed, hex')
    commands.add_parser('results', help='print a finished run').add_argument('run', type=Path)
    commands.add_parser('selftest', help='run the checks', add_help=False)
    return parser.parse_known_args(argv)


def main(argv=None):
    args, rest = parse(argv)
    if args.command == 'selftest':
        import pytest
        return pytest.main(['--noconftest', '-p', 'no:cacheprovider', str(ROOT / 'tests' / 'test_voice.py'), *rest])
    if rest:
        parse([args.command, '--help'])
    from voice import running, sources
    try:
        if args.command == 'setup':
            for name in args.name or sources.SETUP:
                if name not in sources.SETUP:
                    raise ValueError(f'unknown component: {name}')
                print(f'{name}: setting up', file=sys.stderr)
                sources.setup(name)
            return 0
        if args.command == 'run':
            pairs = [tuple(p.split(':')) for p in args.pair or ('freedv:freedv', 'ssb:ssb', 'ssb-processed:ssb-processed')]
            if any(len(p) != 2 for p in pairs):
                raise ValueError('a pair is TX:RX')
            result = running.run(args.out, pairs, args.condition or ['clean'], args.voice or running.VOICES,
                                 args.sentences, args.replicates, args.seed, args.endpoint or ())
        else:
            result = json.loads((args.run / 'result.json').read_text())
    except (ValueError, RuntimeError, OSError) as error:
        print(f'voice: {error}', file=sys.stderr)
        return 2
    print(running.table(result['summary'], result['endpoints']))
    return 0
