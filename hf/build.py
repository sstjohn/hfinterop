# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Headless static hfkernel (FSK modes only) from pinned DavidGriffith/hf.

usage: python3 build.py <hf git clone> <empty output directory>

Linux, GCC 14. Upstream sources are taken from `git archive` of the pin and
never edited; the kit supplies config.h, the sample-clock L1 and the stubs
beside this file. fskl1.c and msg.c are compiled through the *_seam.c units,
which include them whole and add the driver's hooks.
"""
from pathlib import Path
import shutil
import subprocess
import sys

COMMIT = 'f542c17fd2991188f3db1f0cb420844e063342d8'
HERE = Path(__file__).resolve().parent
CC = 'gcc'

# Upstream's own gcc-11 port relies on ISO inline semantics at -O2: the
# plain-inline helpers repeated across protocols (retry, tmg_clear,
# get_crc_preset) are inlined and never emitted, and each extern-inline
# DSP helper is emitted once. A non-inlined call fails the link loudly,
# so -std and -O are part of the pin. -fwrapv and -fno-strict-aliasing
# give the 1996 fixed-point and message-casting code the meaning it assumed.
BASE = ['-std=gnu17', '-O2', '-fwrapv', '-fno-strict-aliasing', '-DHAVE_CONFIG_H']
# main.c and msg.c treat pthread_t as a pointer (thr_l2 = NULL).
PTHREAD_NULL = ['-Wno-error=int-conversion']

UPSTREAM = {
    'main.c': PTHREAD_NULL,
    'fsk/fskutil.c': [],
    'fsk/standby.c': [],
    'fsk/pactor.c': [],
    'fsk/amtor.c': [],
    'fsk/rtty.c': [],
    'fsk/gtor.c': [],
    'l1/refclock.c': [],
}
SEAMS = {'l1_seam.c': [], 'msg_seam.c': PTHREAD_NULL}
KIT = ['sampleclock.c', 'unsupported_modes.c']

REQUIRED = [
    'main', 'io_process',
    'l1_fsk_modem_init', 'l1_fsk_input_samples', 'l1_fsk_output_samples',
    'l1_fsk_tx_request', 'l1_fsk_rx_request', 'l1_fsk_wait_request',
    'mode_standby', 'mode_pactor_standby',
    'mode_pactor_arq', 'mode_pactor_fec', 'pactor_set_params',
    'mode_amtor_arq', 'mode_amtor_colfec', 'mode_amtor_selfec',
    'amtor_set_params',
    'mode_rtty_rx', 'mode_rtty_tx', 'rtty_set_params',
    'mode_gtor_arq', 'gtor_set_params',
]


def run(argv, **kwargs):
    print('+', ' '.join(map(str, argv)), flush=True)
    return subprocess.run(list(map(str, argv)), check=True, **kwargs)


def build(repo, out):
    if out.exists() and any(out.iterdir()):
        raise SystemExit(f'{out} is not empty')
    src, gen, obj = out/'src', out/'gen', out/'obj'
    for d in (src, gen, obj): d.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(['git', '-c', 'safe.directory=*', '-C', repo, 'archive', COMMIT],
                             check=True, capture_output=True).stdout
    subprocess.run(['tar', '-x', '-C', src], input=archive, check=True)
    kernel = src/'hfkernel'
    includes = [f'-I{d}' for d in (HERE, gen, kernel/'fsk', kernel/'l1', kernel/'mt63', kernel/'cw', kernel)]
    # assert() and DEBUG embed __FILE__; keep build paths out of the binary.
    base = [*BASE, f'-ffile-prefix-map={out}=hf', f'-ffile-prefix-map={HERE}=kit']

    run([CC, *base, f'-I{HERE}', kernel/'fsk/mkgtortables.c', '-lm', '-o', gen/'mkgtortables'])
    with open(gen/'gtor_tables.h', 'w') as tables:
        run(['./mkgtortables'], stdout=tables, cwd=gen)

    objects = []
    for name, extra in UPSTREAM.items():
        o = obj/(Path(name).stem + '.o')
        run([CC, *base, *extra, *includes, '-c', kernel/name, '-o', o])
        objects.append(o)
    for name, extra in SEAMS.items():
        o = obj/(Path(name).stem + '.o')
        run([CC, *base, *extra, *includes, '-c', HERE/name, '-o', o])
        objects.append(o)
    for name in KIT:
        o = obj/(Path(name).stem + '.o')
        run([CC, *base, '-Wall', '-Wextra', '-Werror', *includes, '-c', HERE/name, '-o', o])
        objects.append(o)

    binary = out/'hfkernel'
    run([CC, '-static', *objects, '-lm', '-pthread', '-o', binary])

    symbols = subprocess.run(['nm', binary], check=True, capture_output=True, text=True).stdout
    defined = {line.split()[-1] for line in symbols.splitlines() if line.split()[-2] in 'TtDdBbRr'}
    missing = [s for s in REQUIRED if s not in defined]
    if missing:
        raise SystemExit(f'hfkernel lacks {missing}')
    print(binary)


if __name__ == '__main__':
    if len(sys.argv) != 3: raise SystemExit(__doc__)
    sys.path.insert(1, str(Path(__file__).resolve().parents[1]))
    from interop_kit import lower_priority
    lower_priority()
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
