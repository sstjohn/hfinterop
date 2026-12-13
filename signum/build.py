# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Headless Linux builds from an immutable archive; never edits the input clone."""
from pathlib import Path
import os
import subprocess

TAG = 'v2.1.0'
PIN = '6a6f4fa77df1bcacc52806b36e48c52b9058c802'
URL = 'https://github.com/jfrancis42/signum'
HERE = Path(__file__).resolve().parent


def build(source, out, threads):
    source, out = Path(source).resolve(), Path(out).resolve()
    if threads not in (0, 4):
        raise ValueError('decode threads must be 0 or 4')
    actual = subprocess.check_output(['git', '-C', str(source), 'rev-parse', TAG + '^{commit}'], text=True).strip()
    if actual != PIN:
        raise ValueError('signum release tag does not resolve to the kit pin')
    if out.exists():
        raise ValueError('build output already exists: ' + str(out))
    src = out / 'src'
    src.mkdir(parents=True)
    archive = subprocess.check_output(['git', '-C', str(source), 'archive', PIN])
    subprocess.run(['tar', '-x', '-C', str(src)], input=archive, check=True)
    flags = (f'-std=c++17 -O2 -g -Wall -Wextra -pthread -DSIGNUM_DECODE_THREADS={threads} '
             f'-ffile-prefix-map={out}=signum-build -ffile-prefix-map={HERE}=signum-kit')
    env = os.environ | {'NO_SETCAP': '1'}
    subprocess.run(['make', '-j1', 'NO_SETCAP=1', 'FRONT=src/frontend_none.cpp',
                    'CRYPTO=no', 'PQC=no', 'CXXFLAGS=' + flags, 'build/signum'], cwd=src, env=env, check=True)
    # Linking the same objects preserves every upstream host and modem implementation.
    objects = sorted(p for p in (src / 'build/obj').rglob('*.o') if p.name != 'signum.o')
    subprocess.run(['g++', *flags.split(), '-DSIGNUM_NO_CRYPTO',
                    *['-I' + str(src / d) for d in ('src', 'src/modem', 'src/radio', 'src/util')],
                    str(HERE / 'bridge.cpp'), *map(str, objects),
                    '-lasound', '-lopus', '-lz', '-llzma', '-o', str(out / 'signum-seam')], check=True)
