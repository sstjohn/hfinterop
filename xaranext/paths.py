# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Define file-pinned XaraNext source and build identity.
Validation does not download files."""
import json
import re
from pathlib import Path

from interop_kit import cache, configured_path, selection as read_receipt, sha256

KIT = 'xaranext'
HERE = Path(__file__).resolve().parent
URL = 'https://anonymous.4open.science/api/repo/xara-55B2/file/'
RUST_VERSION = '1.90.0'
PROFILE = 'builtin-hf'
BUILD_INPUTS = ('Cargo.toml.in', 'Cargo.lock', 'build.rs', 'src/lib.rs', 'src/main.rs', '../receipt_xara.rs', '../matrix_native.py', 'source.json')
HARNESS_FILES = ('paths.py', 'prepare.py', 'cli.py', 'check.sh', 'checks.py', 'keygen.py') + BUILD_INPUTS
CACHE = cache(KIT)
TOOLCHAIN = configured_path('HFMODEM_INTEROP_TOOLCHAIN', CACHE / 'toolchain')
RECEIPT = CACHE / 'build.json'


def inventory():
    doc = json.loads((HERE / 'source.json').read_text())
    if doc['schema_version'] != 1 or doc['url'] != URL or not doc['files']:
        raise RuntimeError('invalid XaraNext source inventory')
    for name, digest in doc['files'].items():
        path = Path(name)
        if (path.is_absolute() or '..' in path.parts or str(path) != name
                or not re.fullmatch(r'[0-9a-f]{64}', digest)):
            raise RuntimeError('invalid XaraNext source inventory entry')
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
        raise RuntimeError('XaraNext source copy is missing or is a symlink')
    actual = set()
    for path in root.rglob('*'):
        if path.is_symlink():
            raise RuntimeError('XaraNext source copy contains a symlink')
        if path.is_file():
            actual.add(path.relative_to(root).as_posix())
        elif not path.is_dir():
            raise RuntimeError('XaraNext source copy contains a special file')
    if actual != set(files):
        raise RuntimeError('XaraNext source inventory differs; refusing to replace it')
    for name, digest in files.items():
        if sha256(root / name) != digest:
            raise RuntimeError(f'XaraNext source hash differs: {name}; refusing to replace it')


def validate():
    validate_source(SOURCE)
    record = selection()
    try:
        valid = (record['source_pin'] == PIN and record['source_root'] == str(SOURCE)
                 and record['source_url'] == URL and record['profile'] == PROFILE
                 and record['rust_version'] == RUST_VERSION
                 and record['build_inputs'] == build_inputs()
                 and record['probe_path'] == str(PROBE)
                 and record['probe_sha256'] == sha256(PROBE)
                 and record['keygen_sha256'] == sha256(record['keygen_path']))
    except (KeyError, OSError):
        valid = False
    if valid:
        from matrix_native import identity
        valid = record.get('matrix_inventory') == identity(Path(record.get('matrix_source', '/absent')))
    if not valid:
        raise RuntimeError('XaraNext build is absent or stale; run its explicit setup')


def provenance():
    return selection()


def check_name(name):
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', name) or name in ('.', '..'):
        raise RuntimeError('keying name must be 1-64 letters, digits, dot, underscore or hyphen')
    return name


def keying(name):
    check_name(name)
    root = CACHE / 'keyings' / PIN / name
    record = read_receipt(root / 'receipt.json')
    try:
        if (record['generator'] != 1 or record['name'] != name or record['source_pin'] != PIN
                or record['keygen_sha256'] != selection()['keygen_sha256']):
            raise RuntimeError('keying provenance differs')
        validate_source(root / 'generated', record['files'])
    except (KeyError, OSError) as error:
        raise RuntimeError('named keying is missing; run xaranext keygen --name NAME') from error
    return root / 'generated' / 'hf_keying', record
