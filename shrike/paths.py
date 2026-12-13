# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit immutable source selection; no development fallback."""
import importlib.metadata
import platform
import re
import sys
import subprocess
from pathlib import Path
from interop_kit import (ROOT, cache, git, rig, sha256, source_identity, installed_identity,
                         selection as read_receipt, validate_kestrel_imports)
from shrike.contracts import SETTINGS, setting, CALIBRATION, FLOW

PIN = '7c48240ab695638db949e4e065a517be85b948ab'  # hfmodem v0.8.4
SOURCE_URL = 'https://github.com/sstjohn/hfmodem'
HERE = Path(__file__).resolve().parent
CACHE = cache('shrike')
RECEIPT = CACHE / 'build.json'
THROUGHPUT_CAPABILITY = FLOW


def verify_checkout():
    if not re.fullmatch('[0-9a-f]{40}', PIN):
        raise RuntimeError('public hfmodem release pin has not been finalized')
    if ROOT is None or git(ROOT, 'rev-parse', 'HEAD') != PIN:
        raise RuntimeError('explicit HFMODEM_TREE must match the immutable release pin')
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
    return PIN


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
    return dict(schema='hfinterop.shrike-build/1', source_url=SOURCE_URL,
                source_pin=PIN, source_root=str(ROOT), source_identity=source_identity(ROOT),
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
                settings={p: setting(p) for p in SETTINGS}, calibration=CALIBRATION)


def selection():
    return read_receipt(RECEIPT)


def validate():
    if selection() != current():
        raise RuntimeError('Shrike setup receipt absent or stale; run explicit setup')


def station_argv(protocol, bandwidth, call, remote, registered, compression):
    return [sys.executable, str(HERE / 'staged.py'), protocol, str(bandwidth), call,
            remote, str(registered), compression]


def descriptor(protocol, surface='adapter-default', receipt=None):
    cfg = setting(protocol)
    if surface not in ('adapter-default', 'core-session') or receipt:
        raise ValueError('Shrike requires local setup and the core-session surface')
    validate()
    return dict(status='ready', reason=None, surface='core-session', bandwidths_hz=[cfg['bandwidth_hz']],
                setting_identity=cfg['identity'], setting=cfg, source_receipt=selection(),
                calibration=CALIBRATION, rig=rig('shrike'), receipt_path=str(RECEIPT), explicit_receipt=False,
                worker=dict(kind='staged-pipe', protocol='pactor', host_stage=True,
                            same_sample_rounds=True, clock_contract='staged-sample/1', sample_quantum=1,
                            argv=station_argv(protocol, '{bandwidth_hz}', '{call}', '{remote}',
                                              '{registered}', '{compression}')),
                python=sys.executable)
