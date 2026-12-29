# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Define the pinned Kestrel runtime, explicit checkout selection and setup receipt."""
from pathlib import Path
import sys

from interop_kit import (ROOT, cache, rig, kestrel_provenance, selection as read_receipt,
                         validate_kestrel_imports, git, sha256)

KIT = 'kestrel'
SWEEP_CAPABILITY = dict(status='ready', clock_contract='staged-sample/1')
THROUGHPUT_CAPABILITY = dict(status='ready',
    semantics='aggregate-host-pending-excludes-arq/1', native_storage_bound=65536,
    encoded_storage_bound=67108864)
HERE = Path(__file__).resolve().parent
PIN = 'v0.10.3'
SOURCE_URL = 'https://github.com/sstjohn/hfmodem'
PACKAGES = ('hfmodem', 'hfhost', 'creance')
HARNESS_FILES = ('run.py', 'paths.py', 'staged.py', 'flow.py', 'staged-smoke.toml', 'cli.py', 'prepare.py', 'check.sh', 'checks.py')
CACHE = cache(KIT)
RECEIPT = CACHE / 'build.json'


def station_argv(bandwidth, call, remote, registered, compression):
    return [sys.executable, str(HERE / 'staged.py'), str(bandwidth), call,
            remote, str(registered), compression]


def selection():
    return read_receipt(RECEIPT)


def verify_checkout():
    if ROOT is None:
        raise RuntimeError(f'Kestrel requires explicit HFMODEM_TREE at {PIN}')
    try:
        commit = git(ROOT, 'rev-parse', 'HEAD')
        tagged = git(ROOT, 'rev-parse', '--verify', f'refs/tags/{PIN}^{{commit}}')
        changed = git(ROOT, 'status', '--porcelain', '--untracked-files=all', '--',
                      *(f'packages/{name}/{name}' for name in PACKAGES),
                      *(f'packages/{name}/pyproject.toml' for name in PACKAGES))
    except Exception as error:
        raise RuntimeError('Kestrel requires a Git checkout with a verified commit') from error
    if commit != tagged or changed:
        raise RuntimeError(f'Kestrel requires clean runtime sources at {PIN}; got {commit}')
    return commit


def current():
    commit = verify_checkout()
    validate_kestrel_imports()
    identity = kestrel_provenance()
    return dict(identity, rig=rig('kestrel'), python=sys.executable, harness_root=str(HERE),
                harness_inputs={name: sha256(HERE / name) for name in HARNESS_FILES},
                source_url=SOURCE_URL, source_pin=PIN, verified_commit=commit)


def validate():
    chosen, actual = selection(), current()
    keys = ('rig', 'python', 'harness_root', 'harness_inputs', 'source_url', 'kestrel_source_root', 'kestrel_source_kind', 'source_pin', 'verified_commit')
    if (any(chosen.get(key) != actual[key] for key in keys)
            or chosen.get('kestrel_source_identity') != actual['kestrel_source_identity']):
        raise RuntimeError('Kestrel source or environment is absent or stale; run the explicit setup command first')


def provenance():
    return current()
