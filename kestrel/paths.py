# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Define the pinned Kestrel runtime, explicit checkout selection and setup receipt."""
from pathlib import Path
import sys

from interop_kit import (ROOT, cache, kestrel_provenance, selection as read_receipt,
                         validate_kestrel_imports, git)

KIT = 'kestrel'
SWEEP_CAPABILITY = dict(status='not-applicable', reason_code='kestrel-synchronous-tx-clock',
    reason='Runtime requires resumable TX completion and independent RX, host and timer admission.')
THROUGHPUT_CAPABILITY = SWEEP_CAPABILITY
HERE = Path(__file__).resolve().parent
PIN = '2fb31726d0fd7543a71782dd752c16bd746fa144'
SOURCE_URL = 'https://github.com/sstjohn/hfmodem'
PACKAGES = ('hfmodem', 'hfhost', 'creance')
HARNESS_FILES = ('run.py', 'paths.py', 'cli.py', 'prepare.py', 'check.sh', 'checks.py')
CACHE = cache(KIT)
RECEIPT = CACHE / 'build.json'


def selection():
    return read_receipt(RECEIPT)


def verify_checkout():
    if ROOT is None:
        raise RuntimeError(f'Kestrel requires explicit HFMODEM_TREE at {PIN}')
    try:
        commit = git(ROOT, 'rev-parse', 'HEAD')
        changed = git(ROOT, 'status', '--porcelain', '--untracked-files=all', '--',
                      *(f'packages/{name}/{name}' for name in PACKAGES),
                      *(f'packages/{name}/pyproject.toml' for name in PACKAGES))
    except Exception as error:
        raise RuntimeError('Kestrel requires a Git checkout with a verified commit') from error
    if commit != PIN or changed:
        raise RuntimeError(f'Kestrel requires clean runtime sources at {PIN}; got {commit}')
    return commit


def current():
    commit = verify_checkout()
    validate_kestrel_imports()
    identity = kestrel_provenance()
    return dict(identity, python=sys.executable, harness_root=str(HERE),
                source_url=SOURCE_URL, source_pin=PIN, verified_commit=commit)


def validate():
    chosen, actual = selection(), current()
    keys = ('python', 'harness_root', 'source_url', 'kestrel_source_root', 'kestrel_source_kind', 'source_pin', 'verified_commit')
    if (any(chosen.get(key) != actual[key] for key in keys)
            or chosen.get('kestrel_source_identity') != actual['kestrel_source_identity']):
        raise RuntimeError('Kestrel source or environment is absent or stale; run the explicit setup command first')


def provenance():
    return current()
