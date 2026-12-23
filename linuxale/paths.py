# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned LinuxALE source and the kit's two decoder builds."""
from pathlib import Path

from interop_kit import cache, selection, sha256

HERE = Path(__file__).resolve().parent
VERSION = '0.0.2'
URL = ('https://downloads.sourceforge.net/project/linuxale/LinuxALE/'
       f'LinuxALE-{VERSION}/LinuxALE-{VERSION}.tar.gz')
ARCHIVE_SHA256 = '90693c6c36ac6bc58c20c5650b65d0278244293eb98d8b612ecfc3185e86231f'
FILES = {
    'LICENSE': '67f82e045cf7acfef853ea0f426575a8359161a0a325e19f02b529a87c4b6c34',
    'main.c': 'e8bc7c2adeb40890c47ce0a4823cb92b4f2d5fdd9c401f179750bcdeda2736fb',
    'modem.c': 'e5235dbceb192852ffbea7b76cb8e6e1ce9cd0c63b20910fd00a238e1cd8dbeb',
    'modem.h': '1b4b916cee15fc9941bf635b54c49a7a0480554cbfc259828ec197d2ee08922f',
    'golay.c': '9516f77d0ee7cec60884b0f8d9628bc9b42b858fd5316bf811372a34fc7e2f1b',
    'golay.h': 'e7aa7875a6509a1c0fad902530f422a97872ba17770f34d1accddf7021a837b5',
}
SOURCES = ('main.c', 'modem.c', 'golay.c')
CFLAGS = ('-std=gnu89', '-O2', '-w')
DECODERS = {'stock': 'linuxale', 'symbol-timing': 'linuxale-symbol-timing'}
TABLES = 'golay.so'
ADAPTER_PATCH = HERE / 'symbol-timing.patch'
CACHE = cache('linuxale')
ARCHIVE = CACHE / f'LinuxALE-{VERSION}.tar.gz'
SOURCE = CACHE / 'source'
BUILD = CACHE / 'build'
RECEIPT = CACHE / 'build.json'


def adapter_inputs():
    return {path.relative_to(HERE).as_posix(): sha256(path) for path in sorted(HERE.rglob('*'))
            if path.suffix in ('.patch', '.h') or path.name in ('paths.py', 'prepare.py')}


def products():
    return {name: sha256(BUILD / name) for name in (*DECODERS.values(), TABLES)}


def validate():
    receipt = selection(RECEIPT)
    try:
        current = (receipt['archive_sha256'] == ARCHIVE_SHA256 and receipt['products'] == products()
                   and receipt['adapter_inputs'] == adapter_inputs())
    except (KeyError, OSError):
        current = False
    if not current:
        raise RuntimeError('LinuxALE is not prepared, or changed since; run: hfinterop --kit linuxale setup')
    return receipt
