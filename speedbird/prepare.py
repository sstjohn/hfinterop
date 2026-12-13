# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fetch and verify the pinned SPEEDBIRD archive.
Prepare a separate Python environment."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

from interop_kit import rig, sha256, write_receipt
from paths import (flow_inputs, ARCHIVE_SHA256, ARCHIVE_URL, CACHE, HERE, MODEM, RECEIPT, REQUIREMENTS, station_env,
                   verify_archive_tree, runtime_identity)


def fetch(url, digest):
    """Verify the archive SHA-256 pin.
    Discard downloads with a different digest."""
    archive = CACHE / 'downloads' / f'{digest}.zip'
    if archive.is_file() and sha256(archive) == digest:
        return archive
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=archive.parent, delete=False) as part:
        local = Path(url).expanduser()
        if local.is_file():
            shutil.copyfileobj(local.open('rb'), part)
        else:
            request = urllib.request.Request(url, headers={'User-Agent': 'hfmodem-interop-kit'})
            with urllib.request.urlopen(request, timeout=120) as response:
                shutil.copyfileobj(response, part)
    got = sha256(part.name)
    if got != digest:
        os.unlink(part.name)
        raise RuntimeError(f'{url} has sha256 {got}, not the selected {digest}')
    os.replace(part.name, archive)
    return archive


def extract(archive, digest):
    """Unpack once into a directory named by the archive digest.
    Never reset an existing tree.
    A shared top-level archive directory becomes the source root."""
    if sha256(archive) != digest:
        raise RuntimeError('SPEEDBIRD archive SHA-256 differs from the selected pin')
    extracted = CACHE / 'source' / digest
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        if len(names) != len(set(names)) or any(Path(name).is_absolute() or '..' in Path(name).parts for name in names):
            raise RuntimeError('unsafe or duplicate SPEEDBIRD archive path')
        if not extracted.exists():
            extracted.parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(dir=CACHE, prefix='source-'))
            try:
                z.extractall(staging)
                staging.replace(extracted)
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        verify_archive_tree(z, extracted)
    tops = {name.split('/', 1)[0] for name in names}
    root = extracted / tops.pop() if len(tops) == 1 else extracted
    return extracted, names, root if root.is_dir() else extracted


def environment():
    """Create a separate environment for the implementation's numerical stack.
    Name it by interpreter and requirements."""
    key = hashlib.sha256('\n'.join((sys.version, *REQUIREMENTS)).encode()).hexdigest()[:12]
    venv = CACHE / 'venv' / key
    python = venv / 'bin' / 'python'
    if not python.is_file():
        shutil.rmtree(venv, ignore_errors=True)
        subprocess.run([sys.executable, '-m', 'venv', str(venv)], check=True, timeout=300)
        subprocess.run([str(python), '-m', 'pip', 'install', '--quiet', '--no-cache-dir',
                        '--disable-pip-version-check', *REQUIREMENTS], check=True, timeout=3600)
    frozen = subprocess.check_output([str(python), '-m', 'pip', 'freeze', '--all',
                                      '--disable-pip-version-check'], text=True).split()
    missing = set(REQUIREMENTS) - set(frozen)
    if missing:
        raise RuntimeError(f'{venv} lacks {sorted(missing)}; remove it and run setup again')
    version = subprocess.check_output([str(python), '-c', 'import sys; print(sys.version)'], text=True).strip()
    return python, version, frozen


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--speedbird-url', default=ARCHIVE_URL,
                        help='Select an archive URL or local file. Default: pinned archive.')
    parser.add_argument('--speedbird-sha256', default=ARCHIVE_SHA256,
                        help='Set the required archive SHA-256. Supply it with another --speedbird-url.')
    args = parser.parse_args(argv)
    if args.speedbird_url != ARCHIVE_URL and args.speedbird_sha256 == ARCHIVE_SHA256:
        parser.error('another archive needs its own --speedbird-sha256')
    digest = args.speedbird_sha256.lower()
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        archive = fetch(args.speedbird_url, digest)
        extracted, names, source = extract(archive, digest)
        if not (source / MODEM / 'speedbird_python' / 'tnc.py').is_file():
            raise RuntimeError(f'{args.speedbird_url} does not contain {MODEM}/speedbird_python')
        python, version, frozen = environment()
        subprocess.run([str(python), '-I', '-B', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); '
                        'import speedbird_python.tnc, speedbird_python.station.hf', str(source / MODEM)],
                       env=station_env(), check=True, timeout=600)
        runtime = runtime_identity(python)
        with zipfile.ZipFile(archive) as z:
            tree = verify_archive_tree(z, extracted)
        release = (source / 'VERSION').read_text().strip() if (source / 'VERSION').is_file() else None
        write_receipt(RECEIPT, dict(
            rig=rig('speedbird'),
            archive_url=args.speedbird_url, archive_sha256=digest, archive_path=str(archive), version=release,
            extract_root=str(extracted), source_root=str(source), source_sha256=tree, python=str(python), python_version=version,
            packages=frozen, runtime=runtime, harness_root=str(HERE), adapter_sha256=sha256(HERE / 'adapter.py'), flow_inputs=flow_inputs()))
        print(f'Ready: SPEEDBIRD {release or "(unversioned)"} at {source}, environment {python}')
        return 0
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError) as error:
        print(f'setup failed: {error}')
        return 1
