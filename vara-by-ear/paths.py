# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned source-only vara-by-ear kit; recordings are always supplied separately."""
import os
from pathlib import Path

from interop_kit import CAPS, cache, selection, sha256

HERE = Path(__file__).resolve().parent
PIN = '39a44cf6b509f615146f44797affc557debb9d03'
URL = f'https://raw.githubusercontent.com/whatthebaud/vara-by-ear/{PIN}'
FILES = {
    'vara_turbo_decode.py': 'a7bfa44ad69e481e2b7ae29ff71e01cc0b33d6a68a7a5410005b9b7061a711b2',
    'LICENSE': '4795fbad9c4ef5886a26ad542f1e04c604ef0b6eb78220185208b6be4ef542d9',
}
REQUIREMENTS = ('numpy==2.5.5', 'scipy==1.18.1', 'numba==0.68.1',
                'llvmlite==0.50.0', 'soundfile==0.14.0', 'cffi==2.1.1', 'pycparser==3.12')
CACHE = cache('vara-by-ear')
SOURCE = CACHE / PIN
RECEIPT = CACHE / 'selection.json'


def worker_env():
    env = {k: os.environ[k] for k in ('PATH', 'HOME', 'TMPDIR', 'LANG') if k in os.environ}
    return dict(env, NUMBA_NUM_THREADS='1', NUMBA_CACHE_DIR=str(CACHE / 'numba'),
                **{k: '1' for k in CAPS})


def prepared():
    receipt = selection(RECEIPT)
    if receipt.get('pin') != PIN or receipt.get('files') != FILES:
        raise RuntimeError('vara-by-ear is not prepared; run its kit setup')
    if receipt.get('adapter_sha256') != sha256(HERE / 'adapter.py'):
        raise RuntimeError('vara-by-ear adapter changed; rerun its kit setup')
    for name, digest in FILES.items():
        if not (SOURCE / name).is_file() or sha256(SOURCE / name) != digest:
            raise RuntimeError(f'vara-by-ear source changed: {name}; rerun its kit setup')
    if not Path(receipt['python']).is_file():
        raise RuntimeError('vara-by-ear environment missing; rerun its kit setup')
    return receipt
