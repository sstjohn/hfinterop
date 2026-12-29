# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit Data2G source/build, evidence, admission and common campaign commands."""
import argparse
import json
import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


def main(argv=None):
    from interop_kit import CAPS,lower_priority
    os.environ.update(dict.fromkeys((*CAPS,'NUMBA_NUM_THREADS','RAYON_NUM_THREADS'),'1'))
    lower_priority()
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('setup').add_argument('--offline',action='store_true',help='use verified cached inputs only')
    sub.add_parser('preflight');sub.add_parser('capabilities')
    for name in ('demand','flow','replay','tx','admit'):
        sub.add_parser(name).add_argument('--out',required=True,type=Path)
    campaign=sub.add_parser('campaign');campaign.add_argument('--out',required=True,type=Path)
    campaign.add_argument('--validation',required=True,type=Path)
    args=p.parse_args(argv)
    try:
        if args.command=='setup':
            from data2g.build import build
            build(offline=args.offline);print('Data2G candidate built; explicit fidelity and throughput admission still required.')
        elif args.command=='preflight':
            from data2g.qualification import validate
            _,receipt=validate();print(json.dumps(dict(kit='data2g',qualification=receipt['sha256'])))
        elif args.command=='capabilities':
            from single_impl.contracts import KITS,capability
            print(json.dumps(KITS['data2g']|dict(unqualified=capability('data2g')),indent=2))
        elif args.command in ('demand','flow','replay'):
            from data2g import probes
            getattr(probes,args.command)(args.out)
        elif args.command=='tx':
            from data2g.tx import run
            run(args.out)
        elif args.command=='admit':
            from data2g.qualification import admit
            admit(args.out)
        elif args.command=='campaign':
            from data2g.campaign import run
            run(args.out,args.validation)
    except (OSError,ValueError,RuntimeError) as exc:
        print(str(exc),file=sys.stderr);return 2
    return 0


if __name__=='__main__':raise SystemExit(main())
