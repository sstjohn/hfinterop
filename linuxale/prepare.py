# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fetch the pinned LinuxALE archive and build its decoders."""
import argparse
import hashlib
import io
from pathlib import Path
import shutil
import subprocess
import tarfile
import urllib.request

from interop_kit import write_receipt
from paths import (ADAPTER_PATCH, ARCHIVE, ARCHIVE_SHA256, BUILD, CACHE, CFLAGS, DECODERS, FILES, HERE,
                   RECEIPT, SOURCE, SOURCES, TABLES, URL, VERSION, adapter_inputs, products)


def archive_bytes(source=None):
    if source is not None:
        data = Path(source).read_bytes()
    elif ARCHIVE.is_file():
        data = ARCHIVE.read_bytes()
    else:
        request = urllib.request.Request(URL, headers={'User-Agent': 'hfinterop'})
        with urllib.request.urlopen(request, timeout=120) as response:
            data = response.read()
    if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256:
        raise RuntimeError(f'LinuxALE archive checksum differs: {source or ARCHIVE}')
    return data


def extract(data, target):
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as archive:
        for name, digest in FILES.items():
            content = archive.extractfile(f'LinuxALE/{name}').read()
            if hashlib.sha256(content).hexdigest() != digest:
                raise RuntimeError(f'LinuxALE source checksum differs: {name}')
            (target / name).write_bytes(content)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='hfinterop --kit linuxale setup', description=__doc__)
    parser.add_argument('--from', dest='source', type=Path, help='use a downloaded LinuxALE-0.0.2.tar.gz')
    parser.add_argument('--cc', default='cc', help='C compiler (default: cc)')
    args = parser.parse_args(argv)
    data = archive_bytes(args.source)
    CACHE.mkdir(parents=True, exist_ok=True)
    ARCHIVE.write_bytes(data)
    for directory in (SOURCE, BUILD):
        shutil.rmtree(directory, ignore_errors=True)
    BUILD.mkdir()
    with (CACHE / 'build.log').open('w') as log:
        def run(*argv):
            print('+', *argv, file=log, flush=True)
            try:
                subprocess.run(list(map(str, argv)), stdout=log, stderr=log, check=True, timeout=300)
            except subprocess.CalledProcessError as error:
                raise RuntimeError(f'LinuxALE build failed; see {log.name}') from error
        for variant, name in DECODERS.items():
            tree = SOURCE / variant
            extract(data, tree)
            if variant == 'symbol-timing':
                run('patch', '-d', tree, '-p1', '-i', ADAPTER_PATCH)
            run(args.cc, *CFLAGS, f'-I{HERE / "compat"}', *(tree / name for name in SOURCES),
                '-o', BUILD / name, '-lm')
        run(args.cc, *CFLAGS, '-Derror=linuxale_error', '-shared', '-fPIC', SOURCE / 'stock/golay.c', '-o', BUILD / TABLES)
    write_receipt(RECEIPT, dict(
        schema='hfinterop.linuxale-build/1', version=VERSION, url=URL, archive_sha256=ARCHIVE_SHA256,
        files=FILES, cflags=CFLAGS, compiler=subprocess.check_output([args.cc, '--version'], text=True).splitlines()[0],
        products=products(), adapter_inputs=adapter_inputs()))
    print(f'Ready: LinuxALE {VERSION}, {BUILD}')
    return 0
