# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Screen a modem against the Winlink HF Modem Acceptance Standard, 3 December 2026.

  plan          fix the run matrix, seeds and payload hashes
  run           clean transfers, calibration, then every trial not yet run
  report        score what has run and write the screening record
  integration   mail, reconnect, busy-channel and timeout checks
  setup-ionos   build Ion HF's IONOS port, for plan --channel ionos
  requirements  print what is checked and what needs outside evidence
"""
import argparse
import json
from pathlib import Path
import secrets
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ardop.contracts import BURST_CALLS
from interop_kit import validate_kestrel_imports
from winlink.standard import PATHS, SERIES
from winlink.integration import SCENARIOS


def modem(value):
    protocol, _, kit = value.partition(':')
    if not kit or ':' in kit:
        raise argparse.ArgumentTypeError('use PROTOCOL:KIT, for example vara:kestrel')
    return protocol, kit


def parser():
    p = argparse.ArgumentParser(prog='hfinterop winlink', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('plan', help='write RUN/plan.json')
    q.add_argument('--modem', type=modem, required=True, metavar='PROTOCOL:KIT', help='a prepared staged kit')
    q.add_argument('--bandwidth', type=int, required=True, help="the kit's bandwidth setting, Hz")
    q.add_argument('--path', choices=tuple(PATHS), required=True)
    q.add_argument('--series', choices=tuple(SERIES), default='screen',
                   help='screen: 5 trials a cell. validation: 20 trials a cell')
    q.add_argument('--sweep', action='store_true', help='add the unscored +30 to 0 dB points')
    q.add_argument('--channel', choices=('bench', 'ionos'), default='bench',
                   help="bench: hfinterop's own channel. ionos: Ion HF's IONOS port, after setup-ionos")
    q.add_argument('--cell', action='append', metavar='PROFILE:SNR',
                   help='run only this cell; the rest stay open and the verdict incomplete')
    q.add_argument('--call', choices=BURST_CALLS, help='ARDOP Burst only: open with a Burst call (the default) or as ARDOP 1')
    q.add_argument('--seed', help='32 hexadecimal digits; drawn and recorded when omitted')
    q.add_argument('--keep-audio', action='store_true', help='keep all four streams of every trial, about 92 MB a minute')
    q.add_argument('--out', type=Path, required=True)
    q = sub.add_parser('run', help='start or continue a planned run')
    q.add_argument('run', type=Path)
    q.add_argument('--workers', type=int, default=1, help='trials side by side, one core each')
    q.add_argument('--limit', type=int, help='stop after this many trials')
    q.add_argument('--budget-seconds', type=float, help='stop starting trials, and end live ones, after this long')
    q = sub.add_parser('report', help='score and write the record')
    q.add_argument('run', type=Path)
    q.add_argument('--out', type=Path, help='a new directory; default RUN/report-NNN')
    q = sub.add_parser('integration', help='mail, reconnect, busy-channel and timeout checks')
    q.add_argument('run', type=Path, help='a planned run; results join its record')
    q.add_argument('--scenario', action='append', choices=SCENARIOS, help='run only this check; repeat for more')
    q.add_argument('--workers', type=int, default=1, help='checks side by side, one core each')
    q = sub.add_parser('setup-ionos', help="build Ion HF's IONOS port as a channel")
    q.add_argument('--source', type=Path, help='a clean checkout at the pinned commit; fetched when omitted')
    sub.add_parser('requirements', help='print the coverage table')
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    # Stations follow HFMODEM_TREE; the B2F hosts must load the same hfmodem.
    validate_kestrel_imports()
    if args.command == 'requirements':
        from winlink.requirements import table
        print(table(), end='')
        return 0
    if args.command == 'setup-ionos':
        from winlink.ionos import setup
        value = setup(args.source)
        print(json.dumps({k: value[k] for k in ('commit', 'toolchain', 'binary')}))
        return 0
    from winlink.runner import Store, run
    say = lambda text: print(text, flush=True)
    if args.command == 'plan':
        from winlink.plan import build
        protocol, kit = args.modem
        plan = build(protocol, kit, args.bandwidth, args.path, series=args.series, sweep=args.sweep,
                     backend=args.channel, only=args.cell,
                     root_seed=args.seed or secrets.token_hex(16), keep_audio=args.keep_audio, call=args.call)
        Store.create(args.out, plan)
        longest = sum(t['deadline_seconds'] for t in plan['trials'])
        say(json.dumps(dict(run=str(args.out), trials=len(plan['trials']), root_seed=plan['root_seed'],
                            longest_simulated_hours=round(longest/3600, 1), plan_sha256=plan['plan_sha256'])))
        return 0
    store = Store(args.run)
    if args.command == 'run':
        if args.workers < 1:
            raise ValueError('at least one worker')
        try:
            run(store, store.plan(), workers=args.workers, limit=args.limit, budget=args.budget_seconds, report=say)
        except KeyboardInterrupt:
            say('Stopped. Repeat the command to continue.')
            return 130
    elif args.command == 'integration':
        from winlink.integration import run as integrate
        try:
            return integrate(store, store.plan(), scenarios=args.scenario, workers=args.workers, report=say)
        except KeyboardInterrupt:
            say('Stopped. Repeat the command to continue.')
            return 130
    from winlink.report import write
    base, record = write(store, getattr(args, 'out', None))
    for p in record['score']['points']+record['score']['recorded']:
        rate = p['goodput_bytes_per_minute']
        say(f'{p["profile"]} {p["snr_db"]:+d} dB: {p["deliveries"]} of {p["scheduled"]} verified, '
            f'{"no" if rate is None else format(rate, ",.0f")} bytes/min, {p["verdict"]}')
    if record['bench_problem']:
        say(f'Nothing is scored: {record["bench_problem"]}.')
    say(f'{record["path"]} path: {record["verdict"]}. Record: {base/"SCREENING-RECORD.md"}')
    return dict(incomplete=3, fail=1).get(record['verdict'], 0)
