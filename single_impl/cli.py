# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Kit command routing; setup is the only fetch/build operation."""
import argparse
import json
import os
from pathlib import Path
import sys
from interop_kit import CAPS, lower_priority
from single_impl.contracts import KITS, SCENARIOS, capability, admission, scenarios, plan_counts


def main(kit,argv=None):
    os.environ.update(dict.fromkeys((*CAPS,'NUMBA_NUM_THREADS','RAYON_NUM_THREADS'),'1'))
    try:lower_priority()
    except OSError:pass
    p=argparse.ArgumentParser(description=f'{kit}: isolated, paced bench-only native PCM self-pairs')
    sub=p.add_subparsers(dest='command',required=True)
    setup=sub.add_parser('setup');setup.add_argument('--offline',action='store_true')
    fidelity=sub.add_parser('fidelity');fidelity.add_argument('--out',required=True,type=Path)
    sub.add_parser('preflight')
    sub.add_parser('capabilities')
    sub.add_parser('scenarios')
    sub.add_parser('selftest')
    run=sub.add_parser('pair');run.add_argument('--out',required=True,type=Path)
    run.add_argument('--bw',type=int,choices=KITS[kit]['settings'],default=500)
    run.add_argument('--peer-bw',type=int,choices=KITS[kit]['settings'])
    run.add_argument('--caller',choices=('A','B'),default='A')
    run.add_argument('--direction',choices=('A->B','B->A'),default='A->B')
    run.add_argument('--channel',choices=('identity','clean','awgn','fading'),default='clean')
    run.add_argument('--seconds',type=int,default=90)
    run.add_argument('--payload-bytes',type=int,default=32)
    run.add_argument('--scenario',choices=SCENARIOS,default='baseline-bidi')
    argv=list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0]=='selftest':
        import pytest
        return pytest.main(['--noconftest','-p','no:cacheprovider',str(Path(__file__).with_name('checks.py')),*argv[1:]])
    args=p.parse_args(argv)
    try:
        if args.command=='setup':
            from single_impl.build import build
            build(kit,offline=args.offline);print('Candidate built; native-reference fidelity is required before use.')
        elif args.command=='fidelity':
            from single_impl.fidelity import qualify
            qualify(kit,args.out);print(f'Paced adapter enabled; evidence: {args.out}')
        elif args.command=='preflight':
            from single_impl.sources import validate
            r=validate(kit);print(json.dumps(dict(kit=kit,binding=r['binding'],platform=r['platform'])))
        elif args.command=='capabilities':print(json.dumps(dict(**KITS[kit],clock=capability(kit),throughput=admission(kit)),indent=2))
        elif args.command=='scenarios':print(json.dumps(dict(cells=scenarios(kit),unequal_settings=[dict(a=a,b=b,rule='native minimum advertised/local ceiling') for a in KITS[kit]['settings'] for b in KITS[kit]['settings'] if a!=b],full_plan=plan_counts(len(KITS[kit]['settings']))),indent=2))
        elif args.command=='pair':
            from single_impl.pair import run
            r=run(kit,args.bw,args.out,channel=args.channel,caller=args.caller,direction=args.direction,
                  seconds=args.seconds,payload_bytes=args.payload_bytes,scenario=args.scenario,peer_bandwidth=args.peer_bw)
            print(f"{r['status']}: {args.out/'result.json'}; interop not applicable")
            return 0 if r['status']=='pass' else 1
    except (OSError,RuntimeError,ValueError) as exc:
        print(str(exc),file=sys.stderr);return 2
    return 0
