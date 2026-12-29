#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run MIL-STD-188-110 serial tone between hfmodem's bateleur and Willt125's modem."""
import argparse
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
TABLE = 'mil-std-188-110-serial'
sys.path[:] = [str(HERE.parent), *(p for p in sys.path if Path(p or '.').resolve() != HERE)]


def main(argv=None):
    from interop_kit import CAPS, lower_priority
    for name in CAPS:
        os.environ[name] = '1'
    lower_priority()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['selftest']:
        import pytest
        return pytest.main(['--noconftest', '-p', 'no:cacheprovider', str(HERE.parent / 'tests/test_willt125.py'),
                            *argv[1:]])
    from willt125 import pair, paths
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('setup').add_argument('--source', help='clone from here instead of the project page')
    q = sub.add_parser('symbols')
    q.add_argument('--modes', nargs='+', choices=pair.MODES, default=pair.MODES)
    q = sub.add_parser('matrix')
    q.add_argument('--out', type=Path, required=True)
    q.add_argument('--modes', nargs='+', choices=pair.MODES, default=pair.MODES)
    q.add_argument('--senders', nargs='+', choices=pair.STATIONS, default=pair.STATIONS)
    q.add_argument('--receivers', nargs='+', choices=pair.STATIONS, default=pair.STATIONS)
    q.add_argument('--controls', action='store_true', help='also run each modem against itself')
    q.add_argument('--bytes', nargs='+', type=int, default=[200])
    q.add_argument('--model', choices=pair.MODELS, default='identity/1')
    q.add_argument('--snr', type=float, help='dB in 2500 Hz; noise needs a model other than identity/1')
    q.add_argument('--offset', type=float, default=0., help='Hz')
    q.add_argument('--order', choices=('lsb', 'msb'), default='lsb')
    q.add_argument('--framing', default='SYNC', help='SYNC or a character format such as 8N1')
    q.add_argument('--seeds', nargs='+', type=int, default=[0])
    q.add_argument('--workers', type=int)
    q = sub.add_parser('requirements', help='the serial-tone BER table, its bench channels and bits needed')
    q.add_argument('--confidence', type=float, default=.95)
    q.add_argument('--allowed-errors', type=int, default=0)
    q = sub.add_parser('ber', help='bit error rate of a known pattern, per pair, with an exact interval')
    q.add_argument('--out', type=Path, required=True)
    q.add_argument('--requirement', help='a row of the serial-tone table; fixes mode, channel and SNR')
    q.add_argument('--mode', choices=pair.MODES)
    q.add_argument('--model', choices=pair.MODELS)
    q.add_argument('--snr', type=float, help='dB in 2500 Hz')
    q.add_argument('--bits', type=int, help='bits per pair; a requirement defaults to what its test needs')
    q.add_argument('--trials', type=int, default=10, help='independent channel realizations per pair')
    q.add_argument('--pattern', default='pn15', choices=('pn9', 'pn15', 'pn23'))
    q.add_argument('--confidence', type=float, default=.95)
    q.add_argument('--allowed-errors', type=int, default=0)
    q.add_argument('--burst-bits', type=int, default=1, help='declared burst length; multiplies the bits')
    q.add_argument('--minimum-units', type=int, default=100,
                   help='interleaver spans and fade periods a verdict needs')
    q.add_argument('--pairs', nargs='+', help='sender,receiver; default every pair, self-pairs included')
    q.add_argument('--first-seed', type=int, default=0)
    q.add_argument('--workers', type=int)
    args = p.parse_args(argv)
    try:
        if args.command == 'setup':
            paths.setup(args.source)
            print(paths.RECEIPT)
            return 0
        if args.command == 'requirements':
            import phy_ber
            from phy_requirements import requirements
            rows = [r | dict(design=phy_ber.design(r['ber'], args.confidence, args.allowed_errors),
                             run_bits=r['model'] and phy_ber.make_plan(pair.Link(), row=r, confidence=args.confidence,
                                                                       allowed=args.allowed_errors)['bits'])
                    for r in requirements(TABLE)]
            print(json.dumps(rows, indent=1))
            return 0
        paths.validate()
        from interop_kit import validate_kestrel_imports
        validate_kestrel_imports()
        if args.command == 'ber':
            import phy_ber
            from phy_requirements import requirement
            row = requirement(TABLE, args.requirement) if args.requirement else None
            pairs = [tuple(p.split(',')) for p in args.pairs] if args.pairs else None
            plan = phy_ber.make_plan(pair.Link(), mode=args.mode, model=args.model, snr_db=args.snr, row=row,
                                     bits=args.bits, trials=args.trials, pattern_name=args.pattern,
                                     confidence=args.confidence, allowed=args.allowed_errors,
                                     burst_bits=args.burst_bits, minimum_units=args.minimum_units, pairs=pairs,
                                     first_seed=args.first_seed)
            result = phy_ber.run(args.out, pair.Link(), plan, row, args.workers)
            for row in result['pairs']:
                print(phy_ber.summary(row))
            return 0 if all(r['verdict']['verdict'] in (None, 'meets') and r['estimate']['bits']
                            for r in result['pairs']) else 1
        if args.command == 'symbols':
            from willt125 import symbols
            rows = symbols.compare(args.modes)
            print(json.dumps(dict(messages=rows, recording=symbols.recording()), indent=1))
            return 1 if any(row['other_symbols'] for row in rows) else 0
        jobs = [((a, b, mode, size), dict(model=args.model, snr_db=args.snr, offset_hz=args.offset, order=args.order,
                                          framing=args.framing.upper(), seed=seed))
                for a in args.senders for b in args.receivers if a != b or args.controls
                for mode in args.modes for size in args.bytes for seed in args.seeds]
        result = pair.matrix(args.out, jobs, args.workers)
    except (RuntimeError, ValueError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    print(f'{result["delivered"]} of {len(result["trials"])} delivered; {args.out / "result.json"}')
    return 0 if result['delivered'] == len(result['trials']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
