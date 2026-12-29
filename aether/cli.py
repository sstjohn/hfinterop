# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit Aether build, evidence, admission and common campaign commands."""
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
    sub.add_parser('setup').add_argument('--offline',action='store_true',help='use verified source and Cargo caches only')
    sub.add_parser('preflight');sub.add_parser('capabilities')
    for name in ('demand','flow','replay','tx','native','admit'):
        sub.add_parser(name).add_argument('--out',required=True,type=Path)
    campaign=sub.add_parser('campaign');campaign.add_argument('--out',required=True,type=Path)
    campaign.add_argument('--validation',required=True,type=Path)
    args=p.parse_args(argv)
    try:
        if args.command=='setup':
            from aether.build import build
            build(offline=args.offline);print('Aether candidate built; explicit fidelity and throughput admission still required.')
        elif args.command=='preflight':
            from aether.qualification import validate
            _,receipt=validate();print(json.dumps(dict(kit='aether',qualification=receipt['sha256'])))
        elif args.command=='capabilities':
            from single_impl.contracts import KITS,capability
            print(json.dumps(KITS['aether']|dict(unqualified=capability('aether')),indent=2))
        elif args.command in ('demand','flow','replay'):
            from aether import probes
            getattr(probes,args.command)(args.out)
        elif args.command=='tx':
            from aether.tx import run
            run(args.out)
        elif args.command=='native':
            from aether.qualification import native
            native(args.out)
        elif args.command=='admit':
            from aether.qualification import admit
            admit(args.out)
        elif args.command=='campaign':
            from aether.campaign import run
            run(args.out,args.validation)
    except (OSError,ValueError,RuntimeError) as exc:
        print(str(exc),file=sys.stderr);return 2
    return 0


if __name__=='__main__':raise SystemExit(main())
