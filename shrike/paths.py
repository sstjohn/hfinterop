# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit immutable source selection; no development fallback."""
import importlib.metadata
import os
import platform
import re
import sys
import subprocess
from pathlib import Path
from interop_kit import (ROOT, cache, git, rig, sha256, source_identity, installed_identity,
                         selection as read_receipt, validate_kestrel_imports)
from shrike.contracts import SETTINGS, setting, CALIBRATION, FLOW

PIN = 'v0.9.1'
SOURCE_URL = 'https://github.com/sstjohn/hfmodem'
HERE = Path(__file__).resolve().parent
CACHE = cache('shrike')
RECEIPT = CACHE / 'build.json'
THROUGHPUT_CAPABILITY = FLOW


def release_commit():
    if ROOT is None:
        raise RuntimeError(f'explicit HFMODEM_TREE must contain tag {PIN}')
    try:
        return git(ROOT, 'rev-parse', '--verify', f'refs/tags/{PIN}^{{commit}}')
    except Exception as error:
        raise RuntimeError(f'selected hfmodem checkout lacks tag {PIN}') from error


def verify_checkout():
    expected = os.environ['HFMODEM_COMMIT'] if 'HFMODEM_COMMIT' in os.environ else release_commit()
    if not re.fullmatch('[0-9a-f]{40}', expected):
        raise RuntimeError('HFMODEM_COMMIT must be a full lowercase commit hash')
    if ROOT is None or git(ROOT, 'rev-parse', 'HEAD') != expected:
        raise RuntimeError('explicit HFMODEM_TREE must match HFMODEM_COMMIT or the release pin')
    paths = ('packages/hfmodem', 'packages/hfhost', 'packages/creance',
             'crates', 'Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml')
    if git(ROOT, 'status', '--porcelain', '--untracked-files=no', '--', *paths):
        raise RuntimeError('selected hfmodem runtime/build sources are dirty')
    untracked = git(ROOT, 'ls-files', '--others', '--exclude-standard', '-z', '--', *paths)
    for path in filter(None, untracked.split('\0')):
        extension = (path.startswith('packages/hfmodem/hfmodem/') and
                     Path(path).suffix in ('.so', '.pyd'))
        target = re.match(r'packages/hfmodem/native/(?:[^/]+/)?target/', path)
        if not (extension or target):
            raise RuntimeError('selected hfmodem runtime/build sources are dirty')
    return expected


def imports():
    verify_checkout()
    validate_kestrel_imports()
    from hfmodem.core import _dsp
    from hfmodem.shrike.staged_runtime import _Rx
    origin = Path(_dsp.__file__).resolve()
    if not origin.is_relative_to(ROOT / 'packages/hfmodem') or origin.suffix not in ('.so', '.pyd'):
        raise RuntimeError('release native extension must come from the selected checkout')
    if (_Rx.budget_policy, _Rx.acquisition_calls, _Rx.projected_phases) != ('p3-fixed-work-v1', 24, 28):
        raise RuntimeError('native staged decoder setting changed; repeat fidelity/admission')
    return origin


def current():
    native = imports()
    from shrike.p4 import setup_cache_state
    return dict(schema='hfinterop.shrike-build/1', source_url=SOURCE_URL,
                source_pin=PIN, verified_commit=verify_checkout(), source_root=str(ROOT), source_identity=source_identity(ROOT),
                installed=installed_identity(), native_path=str(native), native_sha256=sha256(native),
                compiler=subprocess.check_output(['rustc', '--version', '--verbose'], text=True),
                cargo=subprocess.check_output(['cargo', '--version'], text=True),
                native_build=dict(profile='release', log_path=str(CACHE / 'native-build.log'),
                                  log_sha256=sha256(CACHE / 'native-build.log')),
                build_inputs={name: sha256(ROOT / name) for name in git(ROOT, 'ls-files',
                    'Cargo.toml', 'Cargo.lock', 'rust-toolchain.toml', '.cargo', 'crates',
                    'packages/hfmodem/native', 'packages/hfmodem/setup.py',
                    'packages/hfmodem/pyproject.toml').splitlines() if (ROOT / name).is_file()},
                python=sys.executable, python_version=platform.python_version(), platform=platform.platform(),
                dependencies={n: importlib.metadata.version(n) for n in ('numpy', 'scipy', 'setuptools-rust')},
                adapter_inputs={p.name: sha256(p) for p in sorted(HERE.iterdir()) if p.is_file()},
                settings={p: setting(p) for p in SETTINGS}, calibration=CALIBRATION,
                p4_cache=setup_cache_state())


def selection():
    return read_receipt(RECEIPT)


def validate():
    selected, actual = selection(), current()
    if selected != actual:
        detail = ''
        if (selected or {}).get('p4_cache') != actual.get('p4_cache'):
            state = actual.get('p4_cache') or {}
            detail = (f'; P4 C2 cache {state.get("status", "unknown")}, '
                      f'available speed levels {state.get("available_speed_levels", [])}')
        raise RuntimeError('Shrike setup receipt absent or stale; run explicit setup' + detail)


def station_argv(protocol, bandwidth, call, remote, registered, compression):
    return [sys.executable, str(HERE / 'staged.py'), protocol, str(bandwidth), call,
            remote, str(registered), compression]


def descriptor(protocol, surface='adapter-default', receipt=None):
    cfg = setting(protocol)
    if surface not in ('adapter-default', 'core-session') or receipt:
        raise ValueError('Shrike requires local setup and the core-session surface')
    validate()
    capability = dict(status='ready', reason=None)
    if protocol == 'pactor4':
        from shrike.p4 import capability as p4_capability
        capability = p4_capability()
    return dict(**capability, surface='core-session', bandwidths_hz=[cfg['bandwidth_hz']],
                setting_identity=cfg['identity'], setting=cfg, source_receipt=selection(),
                calibration=CALIBRATION, rig=rig('shrike'), receipt_path=str(RECEIPT), explicit_receipt=False,
                worker=dict(kind='staged-pipe', protocol='pactor', host_stage=True,
                            same_sample_rounds=True, clock_contract='staged-sample/1', sample_quantum=1,
                            argv=station_argv(protocol, '{bandwidth_hz}', '{call}', '{remote}',
                                              '{registered}', '{compression}')),
                python=sys.executable)
