# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""What the wrapper scripts share: their arguments and exit codes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REFUSED = 3


class Refused(Exception):
    """The implementation declined the message."""


def tool(argv, cwd, **environment):
    return subprocess.run(list(map(str, argv)), cwd=cwd, env={**os.environ, **environment}, capture_output=True, text=True)


def bit_string(hexadecimal, count):
    return f'{int(hexadecimal, 16):0{4 * len(hexadecimal)}b}'[:count]


def main(encode, decode):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest='command', required=True)
    sending = commands.add_parser('encode')
    sending.add_argument('--message', required=True)
    sending.add_argument('--freq', type=float, required=True)
    sending.add_argument('--offset', type=float, required=True)
    sending.add_argument('--out', type=Path, required=True)
    commands.add_parser('decode').add_argument('wav', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='weak-signal-') as scratch:
        if args.command == 'decode':
            print(json.dumps(decode(args.wav.resolve(), Path(scratch))))
            return 0
        try:
            encode(args.message, args.freq, args.offset, args.out.resolve(), Path(scratch))
        except Refused as reason:
            print(reason, file=sys.stderr)
            return REFUSED
        return 0
