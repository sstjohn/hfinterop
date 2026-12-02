# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""The pinned Kestrel runtime, explicit checkout selection and setup receipt."""
from pathlib import Path
import sys

from interop_kit import (ROOT, cache, kestrel_provenance, selection as read_receipt,
                         validate_kestrel_imports)

KIT = 'kestrel'
HERE = Path(__file__).resolve().parent
PIN = '0.7.1'
SOURCE_URL = 'https://pypi.org/project/hfmodem/0.7.1/'
PACKAGES = ('hfmodem', 'hfhost', 'creance')
REQUIREMENTS = tuple(f'{name}=={PIN}' for name in PACKAGES)
HARNESS_FILES = ('run.py', 'paths.py', 'cli.py', 'prepare.py', 'check.sh', 'checks.py')
CACHE = cache(KIT)
RECEIPT = CACHE / 'build.json'


def selection():
    return read_receipt(RECEIPT)


def current():
    validate_kestrel_imports()
    identity = kestrel_provenance()
    if ROOT is None and identity['kestrel_source_identity']['package_versions'] != dict.fromkeys(PACKAGES, PIN):
        raise RuntimeError(f'Kestrel requires {REQUIREMENTS}; run the explicit setup command first')
    return dict(identity, python=sys.executable, harness_root=str(HERE),
                source_url=SOURCE_URL if ROOT is None else str(ROOT))


def validate():
    chosen, actual = selection(), current()
    keys = ('python', 'harness_root', 'source_url', 'kestrel_source_root', 'kestrel_source_kind')
    if (any(chosen.get(key) != actual[key] for key in keys)
            or chosen.get('kestrel_source_identity') != actual['kestrel_source_identity']):
        raise RuntimeError('Kestrel source or environment is absent or stale; run the explicit setup command first')


def provenance():
    return current()
