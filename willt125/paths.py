# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned MIL-STD-188-110 modem source and its setup receipt."""
from pathlib import Path
import importlib.util
import shutil
import subprocess
import sys
import tempfile

from interop_kit import cache, git, kestrel_provenance, selection as read_receipt, sha256, write_receipt

HERE = Path(__file__).resolve().parent
SOURCE_URL = 'https://github.com/Willt125/MIL-STD-188-110'
PIN = '917bfeda9e6dc3cf47b7ae89032cdd6b75d83acb'
LICENSE_SHA256 = '1fc4d39d9842a12b9cc8487ca6d248edd0871307dc919ea5dfcdd5925f92c126'
HARNESS_FILES = ('cli.py', 'paths.py', 'peer.py', 'station.py', 'pair.py', 'symbols.py')
CACHE = cache('willt125')
SOURCE = CACHE / 'source'
RECEIPT = CACHE / 'build.json'


def current():
    if git(SOURCE, 'rev-parse', 'HEAD') != PIN or git(SOURCE, 'status', '--porcelain', '--untracked-files=all'):
        raise RuntimeError(f'the modem source is not a clean checkout of {PIN}')
    if sha256(SOURCE / 'LICENSE') != LICENSE_SHA256:
        raise RuntimeError('the modem licence differs from the pinned MIT text')
    return dict(schema='hfinterop.willt125-source/1', source_url=SOURCE_URL, source_pin=PIN, license='MIT',
                license_sha256=LICENSE_SHA256, python=sys.executable,
                harness_inputs={name: sha256(HERE / name) for name in HARNESS_FILES})


def setup(source=None):
    """Replace the prepared source only once a fresh clone of the pin is in hand."""
    if importlib.util.find_spec('threadpoolctl') is None:
        raise RuntimeError("the modem needs threadpoolctl: python -m pip install 'hfinterop[willt125]'")
    CACHE.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as scratch:
        clone = Path(scratch) / 'source'
        for step, command in (('clone', ['clone', '--quiet', '--no-checkout', str(source or SOURCE_URL), str(clone)]),
                              ('checkout', ['-C', str(clone), 'checkout', '--quiet', '--detach', PIN])):
            try:
                subprocess.run(['git', *command], check=True, capture_output=True, text=True)
            except subprocess.CalledProcessError as error:
                raise RuntimeError(f'git {step} failed: {error.stderr.strip()}') from None
        if sha256(clone / 'LICENSE') != LICENSE_SHA256:
            raise RuntimeError('the modem licence differs from the pinned MIT text')
        shutil.rmtree(SOURCE, ignore_errors=True)
        clone.rename(SOURCE)
    write_receipt(RECEIPT, current())


def validate():
    if not SOURCE.is_dir() or read_receipt(RECEIPT) != current():
        raise RuntimeError('modem setup absent or stale; run: hfinterop --kit willt125 setup')


def provenance():
    return dict(modem=current(), hfmodem=kestrel_provenance())
