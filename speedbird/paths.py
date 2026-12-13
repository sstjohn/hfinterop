# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Define the SPEEDBIRD archive pin, cache, separate environment and receipt."""
import hashlib
import json
import os
import subprocess
from pathlib import Path
import zipfile

from interop_kit import CAPS, cache, rig, selection as read_receipt, sha256

KIT = 'speedbird'
HERE = Path(__file__).resolve().parent
VERSION = '0.1.18+20261129.150400'
ARCHIVE_URL = f'https://speedbird.io/downloads/files/SPEEDBIRD-EXP-src-{VERSION}.zip'
ARCHIVE_SHA256 = '9c0a86f1405c5af2bb0ff1e6d8cf192dbf43eb93f9a066cb383a05b59d39a979'
REQUIREMENTS = ('numpy==2.5.2', 'scipy==1.18.1', 'numba==0.68.1', 'llvmlite==0.50.0')
MODEM = 'code/libs/speedbird-python/src'
HARNESS_FILES = ('run.py', 'paths.py', 'cli.py', 'prepare.py', 'check.sh', 'checks.py', 'adapter.py', '../throughput_workload.py', '../channel_rng.py')

CACHE = cache(KIT)
RECEIPT = CACHE / 'build.json'


def flow_inputs():
    return {name: sha256(HERE / name) for name in
            ('adapter.py', '../throughput_workload.py', '../channel_rng.py')}


def selection():
    return read_receipt(RECEIPT)


SOURCE = Path(selection().get('source_root', CACHE / 'source' / ARCHIVE_SHA256))
PYTHON = Path(selection().get('python', CACHE / 'venv' / 'bin' / 'python'))


def tree_digest(archive_names, root):
    """Check extracted files against the archive inventory.
    Reject added files."""
    root = Path(root)
    expected = sorted(name for name in archive_names if not name.endswith('/'))
    present = sorted(path.relative_to(root).as_posix() for path in root.rglob('*') if path.is_file())
    if present != expected:
        extra = sorted(set(present) - set(expected))[:3]
        missing = sorted(set(expected) - set(present))[:3]
        raise RuntimeError(f'SPEEDBIRD source at {root} differs from its archive '
                           f'(extra {extra}, missing {missing}); refusing to reset it')
    files = {name: sha256(root / name) for name in expected}
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def verify_archive_tree(archive, root):
    """Bind cached source bytes to the verified ZIP, before any source import."""
    root = Path(root)
    if root.is_symlink() or any(path.is_symlink() for path in root.rglob('*')):
        raise RuntimeError(f'SPEEDBIRD source at {root} differs from its archive (symlink); refusing to reset it')
    tree = tree_digest(archive.namelist(), root)
    for member in archive.infolist():
        if member.is_dir():
            continue
        with archive.open(member) as stream:
            expected = hashlib.file_digest(stream, 'sha256').hexdigest()
        if sha256(root/member.filename) != expected:
            raise RuntimeError(f'SPEEDBIRD source at {root} differs from its archive ({member.filename}); refusing to reset it')
    return tree


def runtime_identity(python):
    """Query the isolated interpreter and hash its locked installed artifacts."""
    script = """
import hashlib, importlib.metadata as metadata, json, pathlib, sys
requirements=json.loads(sys.argv[1]); packages={}; files={}
for requirement in requirements:
    name,expected=requirement.split('=='); dist=metadata.distribution(name)
    packages[name]=dist.version
    if dist.version!=expected:
        raise RuntimeError(f'{name}: expected {expected}, detected {dist.version}; run hfinterop --kit speedbird setup')
    for item in dist.files or ():
        path=pathlib.Path(dist.locate_file(item)).resolve()
        if path.is_file() and path.suffix not in ('.pyc','.pyo'):
            files[str(path)]=hashlib.sha256(path.read_bytes()).hexdigest()
files[str(pathlib.Path(sys.executable).resolve())]=hashlib.sha256(pathlib.Path(sys.executable).read_bytes()).hexdigest()
print(json.dumps(dict(python=sys.version,packages=packages,files_sha256=hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest())))
"""
    try:
        output=subprocess.run([str(python), '-I', '-B', '-c', script, json.dumps(REQUIREMENTS)],
            env=station_env(),capture_output=True,text=True,timeout=120,check=True)
        return json.loads(output.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = getattr(exc, 'stderr', None) or str(exc)
        raise RuntimeError(f'SPEEDBIRD runtime query failed for {python}: {detail}; run hfinterop --kit speedbird setup') from exc


def validate():
    chosen = selection()
    try:
        archive = Path(chosen['archive_path'])
        valid = (chosen['harness_root'] == str(HERE)
                 and chosen['archive_url'] and chosen['archive_sha256'] == sha256(archive)
                 and chosen['source_root'] == str(SOURCE)
                 and chosen['python'] == str(PYTHON) and PYTHON.is_file()
                 and chosen['adapter_sha256'] == sha256(HERE / 'adapter.py')
                 and chosen.get('flow_inputs') == flow_inputs())
        if valid:
            with zipfile.ZipFile(archive) as z:
                valid = chosen['source_sha256'] == verify_archive_tree(z, chosen['extract_root'])
    except (OSError, KeyError, zipfile.BadZipFile):
        valid = False
    if valid:
        actual = runtime_identity(PYTHON)
        expected = chosen.get('runtime')
        if actual != expected:
            raise RuntimeError(f'SPEEDBIRD runtime at {PYTHON} differs: expected {expected}, detected {actual}; run hfinterop --kit speedbird setup')
    if not valid:
        raise RuntimeError('SPEEDBIRD source or environment is absent or stale; run the explicit setup command first')


def station_argv(bw, call, registered):
    # -I ignores Python environment settings and the working directory; -B disables bytecode writes.
    return [PYTHON, '-I', '-B', HERE / 'adapter.py', SOURCE / MODEM, 'station', bw, call, str(registered).lower()]


def station_env():
    env = {name: os.environ[name] for name in ('PATH', 'HOME', 'TMPDIR', 'LANG') if name in os.environ}
    return dict(env, NUMBA_CACHE_DIR=str(CACHE / 'numba'), **{name: '1' for name in CAPS})


def provenance():
    chosen = selection()
    return dict({key: chosen.get(key) for key in ('archive_url', 'archive_sha256', 'version', 'source_root',
                                             'source_sha256', 'python', 'python_version', 'packages',
                                             'harness_root', 'adapter_sha256', 'runtime', 'flow_inputs')}, rig=rig('speedbird'))
