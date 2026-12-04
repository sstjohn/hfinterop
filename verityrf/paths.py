# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Define file-pinned VerityRF source and build identity.
Validation does not download files."""
import json
import re
from pathlib import Path

from interop_kit import cache, configured_path, selection as read_receipt, sha256

KIT = 'verityrf'
SWEEP_CAPABILITY = dict(status='ready',
    native_wait=dict(kind='sample-arrival-or-timeout/1', stage='RX', clock='sample',
                     quiescence='parked',
                     next_event_sample='min(requested-sample,timeout-sample)'))
THROUGHPUT_CAPABILITY = dict(status='ready',
    semantics='aggregate-host-pending-excludes-arq/1', native_storage_bound=65536,
    encoded_storage_bound=67108864)
HERE = Path(__file__).resolve().parent
URL = 'https://modem.verityrf.com/latest/verityrf-source.tar.gz'
RUST_VERSION = '1.90.0'
PROFILE = 'builtin-hf'
BUILD_INPUTS = ('Cargo.toml.in', 'Cargo.lock', 'src/main.rs', '../matrix_native.py',
                'source.json', 'flow.py', 'prepare.py')
HARNESS_FILES = ('paths.py', 'prepare.py', 'cli.py', 'check.sh', 'checks.py', 'run.py') + BUILD_INPUTS
CACHE = cache(KIT)
TOOLCHAIN = configured_path('HFMODEM_INTEROP_TOOLCHAIN', CACHE / 'toolchain')
RECEIPT = CACHE / 'build.json'


def inventory():
    doc = json.loads((HERE / 'source.json').read_text())
    if (doc['schema_version'] != 1 or doc['url'] != URL or not doc['files']
            or doc['version_url'] != f"https://modem.verityrf.com/{doc['version']}/verityrf-source.tar.gz"):
        raise RuntimeError('invalid VerityRF source inventory')
    for name, digest in doc['files'].items():
        path = Path(name)
        if (path.is_absolute() or '..' in path.parts or str(path) != name
                or not re.fullmatch(r'[0-9a-f]{64}', digest)):
            raise RuntimeError('invalid VerityRF source inventory entry')
    return doc['files']


PIN = sha256(HERE / 'source.json')
SOURCE = CACHE / 'sources' / PIN


def selection():
    return read_receipt(RECEIPT)


PROBE = Path(selection().get('probe_path', CACHE / 'absent-probe'))


def build_inputs():
    return {name: sha256(HERE / name) for name in BUILD_INPUTS}


def validate_source(root, files=None):
    root = Path(root)
    files = inventory() if files is None else files
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError('VerityRF source copy is missing or is a symlink')
    actual = set()
    for path in root.rglob('*'):
        if path.is_symlink():
            raise RuntimeError('VerityRF source copy contains a symlink')
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
        elif not path.is_dir():
            raise RuntimeError('VerityRF source copy contains a special file')
    if actual != set(files):
        raise RuntimeError('VerityRF source inventory differs; refusing to replace it')
    for name, digest in files.items():
        if sha256(root / name) != digest:
            raise RuntimeError(f'VerityRF source hash differs: {name}; refusing to replace it')


def validate():
    validate_source(SOURCE)
    record = selection()
    try:
        valid = (record['source_pin'] == PIN and record['source_root'] == str(SOURCE)
                 and record['source_url'] == URL and record['profile'] == PROFILE
                 and record['rust_version'] == RUST_VERSION
                 and record['build_inputs'] == build_inputs()
                 and record['probe_path'] == str(PROBE)
                 and record['probe_sha256'] == sha256(PROBE))
    except (KeyError, OSError):
        valid = False
    if valid:
        from matrix_native import identity
        staged = Path(record.get('matrix_source', '/absent'))
        valid = staged.is_dir() and record.get('matrix_inventory') == identity(staged)
    if not valid:
        raise RuntimeError('VerityRF build is absent or stale; run its explicit setup')


def provenance():
    return selection()
