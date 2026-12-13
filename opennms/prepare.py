# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Prepare opennmsmodem from the requested ref and build its adapter.
The default selects the pinned commit."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from interop_kit import rig, git, sha256, write_receipt
from paths import CACHE, HERE, PEER_URL, PIN, RECEIPT, build_inputs, validate_checkout


def fetch_peer(url, requested_ref=PIN):
    """Resolve the ref only during explicit setup.
    Never reset an existing source checkout."""
    override = os.environ.get('HFMODEM_INTEROP_OPENNMS')
    if override:
        supplied = Path(override).expanduser().resolve()
        if supplied.exists() and not (supplied / '.git').exists():
            raise RuntimeError(f'refusing to replace nonempty directory {supplied}')
    remote = CACHE / 'remotes' / (hashlib.sha256(url.encode()).hexdigest()[:16] + '.git')
    if not remote.exists():
        remote.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', 'init', '--bare', '--quiet', str(remote)], check=True, timeout=30)
    subprocess.run(['git', '-C', str(remote), 'fetch', '--depth=1', '--no-tags',
                    '--', url, requested_ref], check=True, timeout=600)
    resolved = git(remote, 'rev-parse', 'FETCH_HEAD^{commit}')
    source = Path(override).expanduser().resolve() if override else CACHE / 'checkouts' / resolved
    if not source.exists():
        source.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(['git', '-C', str(remote), 'worktree', 'add', '--detach',
                        str(source), resolved], check=True, timeout=120)
    validate_checkout(source, resolved)
    return {'peer_root': str(source), 'peer_commit': resolved,
            'requested_ref': requested_ref, 'source_url': url}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--opennms-url', default=PEER_URL,
                        help='Select a Git URL or local mirror for the requested ref.')
    parser.add_argument('--opennms-ref', default=PIN,
                        help='Select a branch, full commit hash or remote HEAD. Default: pinned commit.')
    args = parser.parse_args(argv)
    try:
        cmake = shutil.which('cmake')
        if not cmake:
            raise RuntimeError('CMake 3.13 or later is required on PATH')
        chosen = fetch_peer(args.opennms_url, args.opennms_ref)
        commit = chosen['peer_commit']
        from matrix_native import prepare_staged_opennms, identity
        # A failed alternative build must not replace the active source inventory.
        staging = Path(tempfile.mkdtemp(prefix='staged-build-', dir=CACHE))
        staged = prepare_staged_opennms(chosen['peer_root'], staging)
        inputs = build_inputs()
        build = CACHE / 'build' / commit
        subprocess.run([cmake, '-S', str(HERE), '-B', str(build), '-DCMAKE_BUILD_TYPE=Release',
                        f'-DOPENNMSMODEM_SOURCE={staged}'], check=True, timeout=600)
        subprocess.run([cmake, '--build', str(build), '--parallel', '1', '--target',
                        'kestrel-opennms-probe'], check=True, timeout=3600)
        validate_checkout(Path(chosen['peer_root']), commit)
        if inputs != build_inputs():
            raise RuntimeError('adapter sources changed during compilation; run setup again')
        probe = CACHE / 'bin' / commit / 'kestrel-opennms-probe'
        probe.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build / 'kestrel-opennms-probe', probe)
        receipt = dict(chosen, rig=rig('opennms'), staged_source=str(staged), staged_inventory=identity(staged), harness_root=str(HERE), build_inputs=inputs,
                       probe_path=str(probe), probe_sha256=sha256(probe))
        write_receipt(RECEIPT, receipt)
        print(f'Ready: {probe} (requested {args.opennms_ref}, resolved {commit})')
        return 0
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(f'setup failed: {error}')
        return 1
