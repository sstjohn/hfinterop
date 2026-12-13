# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fetch pinned Python source and licence files.
Prepare a separate environment."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request

from interop_kit import rig, sha256, write_receipt
from paths import CACHE, FILES, HERE, PIN, RECEIPT, REQUIREMENTS, SOURCE, URL, worker_env


def fetch():
    SOURCE.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        target = SOURCE / name
        if target.is_file() and sha256(target) == digest:
            continue
        request = urllib.request.Request(f'{URL}/{name}', headers={'User-Agent': 'hfinterop'})
        with urllib.request.urlopen(request, timeout=120) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise RuntimeError(f'vara-by-ear download checksum differs: {name}')
        with tempfile.NamedTemporaryFile(dir=SOURCE, delete=False) as part:
            part.write(data)
        os.replace(part.name, target)


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    fetch()
    key = hashlib.sha256('\n'.join((sys.version, *REQUIREMENTS)).encode()).hexdigest()[:12]
    venv = CACHE / 'venv' / key
    python = venv / 'bin/python'
    if not python.is_file():
        subprocess.run([sys.executable, '-m', 'venv', str(venv)], check=True, timeout=300)
    subprocess.run([str(python), '-m', 'pip', 'install', '--quiet',
                    '--disable-pip-version-check', *REQUIREMENTS], check=True, timeout=1800)
    frozen = subprocess.check_output([str(python), '-m', 'pip', 'freeze'], text=True).splitlines()
    if not set(REQUIREMENTS) <= set(frozen):
        raise RuntimeError('vara-by-ear environment does not match its numerical pins')
    subprocess.run([str(python), '-I', '-B', '-c',
                    'import sys; sys.path.insert(0, sys.argv[1]); import vara_turbo_decode', str(SOURCE)],
                   env=worker_env(), check=True, timeout=120)
    write_receipt(RECEIPT, dict(rig=rig('vara-by-ear'), pin=PIN, url=URL, files=FILES, python=str(python),
                              python_version=subprocess.check_output(
                                  [str(python), '--version'], text=True).strip(),
                              packages=frozen, adapter_sha256=sha256(HERE / 'adapter.py')))
    print(f'Ready: vara-by-ear {PIN}, environment {python}')
    return 0
