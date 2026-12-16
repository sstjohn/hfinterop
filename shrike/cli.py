#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned PACTOR core-session setup and bounded qualification commands."""
import argparse
import os
from pathlib import Path
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))


def main(argv=None):
    from interop_kit import CAPS
    for name in (*CAPS,'CARGO_BUILD_JOBS','RUST_TEST_THREADS','RAYON_NUM_THREADS','NUMBA_NUM_THREADS'):
        os.environ[name]='1'
    os.setpriority(os.PRIO_PROCESS,0,max(19,os.getpriority(os.PRIO_PROCESS,0)))
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['selftest']:
        import pytest
        return pytest.main(['--noconftest','-p','no:cacheprovider',
                            *map(str, sorted((HERE.parent/'tests').glob('test_shrike*.py'))),*argv[1:]])
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('setup')
    t=sub.add_parser('selftest');t.add_argument('pytest_args',nargs=argparse.REMAINDER)
    for name in ('fidelity','qualify','replay'):
        q=sub.add_parser(name)
        q.add_argument('--protocol',choices=('pactor1','pactor3','pactor4'),required=True)
        q.add_argument('--out',type=Path,required=True)
        if name=='qualify':
            q.add_argument('--fidelity',type=Path,required=True)
            q.add_argument('--replay',type=Path,action='append',required=True)
            q.add_argument('--native-tests',type=Path,required=True)
        if name=='replay':
            q.add_argument('--caller',choices=('A','B'),default='A')
            q.add_argument('--close',choices=('acknowledged-close','p1-late-idle-close'),default='acknowledged-close')
            q.add_argument('--block',type=int,default=480)
            q.add_argument('--fragment',type=int,default=0)
            q.add_argument('--reverse',action='store_true')
    q=sub.add_parser('compare');q.add_argument('first',type=Path);q.add_argument('second',type=Path);q.add_argument('--out',type=Path,required=True)
    args=p.parse_args(argv)
    if args.command=='setup':
        from shrike.prepare import main as setup
        return setup([])
    if args.command=='selftest':
        import pytest
        return pytest.main(['--noconftest','-p','no:cacheprovider',
                            *map(str, sorted((HERE.parent/'tests').glob('test_shrike*.py'))),*args.pytest_args])
    from shrike.paths import validate
    validate()
    if args.command=='fidelity':
        from shrike.fidelity import render
        render(args.protocol,args.out)
    elif args.command=='qualify':
        from shrike.qualification import qualify
        qualify(args.protocol,args.fidelity,args.out,replays=args.replay,native_tests=args.native_tests)
    elif args.command=='replay':
        from shrike.replay import session
        session(args.protocol,args.out,caller=args.caller,close=args.close,block=args.block,fragment=args.fragment,reverse=args.reverse)
    else:
        from shrike.replay import compare
        from interop_sweep import exclusive_json
        exclusive_json(args.out,compare(args.first,args.second))
    return 0


if __name__=='__main__':
    raise SystemExit(main())
