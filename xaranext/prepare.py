# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Prepare XaraNext from the pinned mirror inventory or a verified local copy."""
import argparse
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from interop_kit import rig
from paths import (CACHE, HERE, PIN, PROFILE, RECEIPT, RUST_VERSION, SOURCE,
                   TOOLCHAIN, URL, build_inputs, inventory, sha256, validate_source)


def fetch_source(local=None):
    files = inventory()
    # An explicitly supplied copy is checked even when the cache is populated.
    if local is not None:
        validate_source(local, files)
    if SOURCE.exists():
        validate_source(SOURCE, files)
        return
    SOURCE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fetch-', dir=SOURCE.parent) as temporary:
        staging = Path(temporary) / 'source'
        staging.mkdir()
        for name, digest in files.items():
            dest = staging / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if local is not None:
                shutil.copyfile(Path(local) / name, dest)
            else:
                subprocess.run(['curl', '--fail', '--silent', '--show-error', '--location',
                                '--connect-timeout', '30', '--max-time', '120',
                                '--retry', '3', '--retry-all-errors', '--retry-delay', '30',
                                '--output', str(dest), URL + name], check=True, timeout=600)
            if sha256(dest) != digest:
                raise RuntimeError(f'XaraNext source hash differs: {name}; refusing activation')
        validate_source(staging, files)
        staging.rename(SOURCE)


def toolchain_environment():
    return dict(os.environ, CARGO_HOME=str(TOOLCHAIN / 'cargo'),
                RUSTUP_HOME=str(TOOLCHAIN / 'rustup'), RUSTUP_AUTO_INSTALL='0',
                PATH=str(TOOLCHAIN / 'cargo/bin') + os.pathsep + os.environ.get('PATH', ''),
                CARGO_BUILD_JOBS='1', CARGO_TARGET_DIR=str(CACHE / 'target'),
                HFMODEM_INTEROP_XARANEXT_SOURCE=str(SOURCE))

def prepare_toolchain(env):
    message = (f'XaraNext requires Rust {RUST_VERSION}. '
               'Set HFMODEM_INTEROP_TOOLCHAIN to the provisioned directory containing '
               'cargo/bin/cargo, cargo/bin/rustc and rustup/.')
    binaries = [TOOLCHAIN / 'cargo/bin' / name for name in ('cargo', 'rustc')]
    if not all(binary.is_file() for binary in binaries):
        raise RuntimeError(message)
    for binary in binaries:
        try:
            available = subprocess.run([str(binary), f'+{RUST_VERSION}', '--version'],
                                       env=dict(env, RUSTUP_AUTO_INSTALL='0'),
                                       capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as error:
            raise RuntimeError(message) from error
        if available.returncode or available.stdout.split()[:2] != [binary.name, RUST_VERSION]:
            raise RuntimeError(message)
    return binaries[0]


def prepare_manifest(source=SOURCE):
    adapter = CACHE / 'adapter'
    adapter.mkdir(parents=True, exist_ok=True)
    manifest = (HERE / 'Cargo.toml.in').read_text()
    for token, path in (('@HARNESS_ROOT@', HERE), ('@XARA_ROOT@', source)):
        manifest = manifest.replace(token, json.dumps(str(path), ensure_ascii=False)[1:-1])
    (adapter / 'Cargo.toml').write_text(manifest)
    shutil.copyfile(HERE / 'Cargo.lock', adapter / 'Cargo.lock')
    return adapter / 'Cargo.toml'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-copy', type=Path,
                        help='Select a verified local copy containing exactly the pinned source inventory.')
    args = parser.parse_args(argv)
    try:
        env = toolchain_environment()
        cargo = prepare_toolchain(env)
        fetch_source(args.source_copy)
        from matrix_native import prepare, identity
        matrix_source = prepare(SOURCE, CACHE)
        env['HFMODEM_INTEROP_XARANEXT_SOURCE'] = str(matrix_source)
        manifest = prepare_manifest(matrix_source)
        inputs = build_inputs()
        subprocess.run([str(cargo), f'+{RUST_VERSION}', 'build', '--locked', '--release',
                        '--bins', '--manifest-path', str(manifest)],
                       env=env, check=True, timeout=1800)
        validate_source(SOURCE)
        if inputs != build_inputs():
            raise RuntimeError('build inputs changed during compilation')
        result = dict(rig=rig('xaranext'), matrix_source=str(matrix_source), matrix_inventory=identity(matrix_source), source_pin=PIN, source_root=str(SOURCE), source_url=URL,
                      profile=PROFILE, rust_version=RUST_VERSION, build_inputs=inputs)
        for field, binary in [('probe', 'hfinterop-xaranext-probe'), ('keygen', 'xara-keygen')]:
            built = CACHE / 'target/release' / binary
            digest = sha256(built)
            dest = CACHE / 'bin' / digest / binary
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists() and sha256(dest) != digest:
                raise RuntimeError('cached binary hash differs; refusing to replace it')
            if not dest.exists():
                shutil.copy2(built, dest)
            result[field + '_path'], result[field + '_sha256'] = str(dest), digest
        temporary = RECEIPT.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(result, indent=2) + '\n')
        temporary.replace(RECEIPT)
        print(f'Ready: XaraNext source {PIN}; built-in HF and named keyings')
        return 0
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'setup failed: {error}')
        return 1
