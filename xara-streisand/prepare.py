# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Prepare xara-streisand from the requested ref and build its adapter.
The default selects the pinned commit."""
import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess

from pathlib import Path

from interop_kit import rig
from paths import (CACHE, HERE, PIN, PROFILE, RECEIPT, RUST_VERSION, TOOLCHAIN,
                   XARA, XARA_URL, build_inputs, git, sha256, validate_checkout)


def fetch_xara(url, requested_ref=PIN):
    """Resolve the ref only during explicit setup.
    Never reset an existing source checkout."""
    override = os.environ.get('HFMODEM_INTEROP_XARA_STREISAND')
    if override:
        supplied = Path(override).expanduser().resolve()
        if supplied.exists() and not (supplied / '.git').exists():
            raise RuntimeError(f'refusing to replace nonempty xara-streisand directory {supplied}')
    # A tiny bare fetch cache can move its FETCH_HEAD without moving any endpoint.
    remote_key = hashlib.sha256(url.encode()).hexdigest()[:16]
    remote = CACHE / 'remotes' / (remote_key + '.git')
    if not remote.exists():
        remote.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', 'init', '--bare', '--quiet', str(remote)], check=True, timeout=30)
    subprocess.run(['git', '-C', str(remote), 'fetch', '--depth=1', '--no-tags',
                    '--', url, requested_ref], check=True, timeout=600)
    resolved = git(remote, 'rev-parse', 'FETCH_HEAD^{commit}')
    if re.fullmatch(r'[0-9a-f]{40}', requested_ref) and resolved != requested_ref:
        raise RuntimeError('fetched commit does not match the requested full SHA')
    source = (Path(override).expanduser().resolve() if override
              else CACHE / 'checkouts' / resolved)
    if source.exists():
        validate_checkout(source, resolved)
    else:
        source.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', '-C', str(remote), 'worktree', 'add', '--detach',
                        str(source), resolved], check=True, timeout=120)
        validate_checkout(source, resolved)
    return {'xara_root': str(source), 'xara_commit': resolved,
            'requested_ref': requested_ref, 'source_url': url}


def toolchain_environment():
    cargo_home, rustup_home = TOOLCHAIN / 'cargo', TOOLCHAIN / 'rustup'
    return dict(os.environ, CARGO_HOME=str(cargo_home), RUSTUP_HOME=str(rustup_home),
                PATH=str(cargo_home / 'bin') + os.pathsep + os.environ.get('PATH', ''),
                RUSTUP_AUTO_INSTALL='0', CARGO_BUILD_JOBS='1', CARGO_TARGET_DIR=str(CACHE / 'target'),
                HFMODEM_INTEROP_XARA_STREISAND=str(XARA))


def prepare_toolchain(env):
    message = (f'xara-streisand requires Rust {RUST_VERSION}. '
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


def prepare_manifest(source=None):
    adapter = CACHE / 'adapter'
    adapter.mkdir(parents=True, exist_ok=True)
    manifest = (HERE / 'Cargo.toml.in').read_text()
    # JSON's quoted string escaping is also valid inside these TOML basic strings.
    for token, path in (('@HARNESS_ROOT@', HERE), ('@XARA_ROOT@', source or XARA)):
        manifest = manifest.replace(token, json.dumps(str(path), ensure_ascii=False)[1:-1])
    (adapter / 'Cargo.toml').write_text(manifest)
    shutil.copyfile(HERE / 'Cargo.lock', adapter / 'Cargo.lock')
    return adapter / 'Cargo.toml'


def main(argv=None):
    global XARA
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--xara-url', default=XARA_URL,
                        help='Select a Git URL or local mirror for the requested ref.')
    parser.add_argument('--xara-ref', default=PIN,
                        help='Select a tag, full commit hash or remote HEAD. Default: pinned commit.')
    args = parser.parse_args(argv)
    try:
        chosen = fetch_xara(args.xara_url, args.xara_ref)
        XARA = Path(chosen['xara_root'])
        env = toolchain_environment()
        cargo = prepare_toolchain(env)
        from matrix_native import prepare, identity
        matrix_source = prepare(XARA, CACHE)
        env['HFMODEM_INTEROP_XARA_STREISAND'] = str(matrix_source)
        manifest = prepare_manifest(matrix_source)
        inputs = build_inputs()
        subprocess.run([str(cargo), f'+{RUST_VERSION}', 'build', '--locked', '--release',
                        '--manifest-path', str(manifest)], env=env, check=True, timeout=1800)
        validate_checkout(XARA, chosen['xara_commit'])
        if inputs != build_inputs():
            raise RuntimeError('adapter sources changed during compilation; run setup again')
        built = CACHE / 'target/release' / 'kestrel-xara-streisand-probe'
        probe = CACHE / 'bin' / sha256(built) / 'kestrel-xara-streisand-probe'
        probe.parent.mkdir(parents=True, exist_ok=True)
        if not probe.exists(): shutil.copy2(built, probe)
        if sha256(probe) != sha256(built): raise RuntimeError(f'cached binary hash differs: {probe}; refusing activation')
        receipt = dict(chosen, rig=rig('xara-streisand'), matrix_source=str(matrix_source), matrix_inventory=identity(matrix_source), harness_root=str(HERE), rust_version=RUST_VERSION, profile=PROFILE,
                       build_inputs=inputs, probe_path=str(probe), probe_sha256=sha256(probe))
        temporary = RECEIPT.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(receipt, indent=2) + '\n')
        temporary.replace(RECEIPT)
        print(f"Ready: {probe} (requested {args.xara_ref}, resolved {chosen['xara_commit']})")
        return 0
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'setup failed: {error}')
        return 1
