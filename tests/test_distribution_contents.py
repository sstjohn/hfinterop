# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from pathlib import Path
import os
import subprocess
import tarfile
import tomllib
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]


def distributions():
    # Release checks set HFINTEROP_TEST_DIST so missing artifacts fail there instead of skipping.
    version = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version']
    explicit = os.environ.get('HFINTEROP_TEST_DIST')
    root = Path(explicit) if explicit else ROOT / 'dist'
    wheel, sdist = root / f'hfinterop-{version}-py3-none-any.whl', root / f'hfinterop-{version}.tar.gz'
    if not explicit and not (wheel.is_file() and sdist.is_file()):
        pytest.skip(f'needs {wheel} and {sdist}: run python -m build, or set HFINTEROP_TEST_DIST')
    return wheel, sdist


def test_distributions_ship_exact_kit_sources_without_peers():
    kits = ('single_impl', 'mercury', 'freedata', 'ion', 'data2g', 'aether', 'ardop', 'ardop_admit', 'shrike', 'kestrel', 'opennms', 'xara', 'speedbird', 'xara-streisand', 'xaranext', 'verityrf', 'vara-by-ear', 'linuxale', 'hf', 'signum', 'willt125', 'winlink', 'weak_signal', 'voice', 'besra-burst', 'osprey', 'hobby', 'hfmodem-aether', 'hfmodem-ion')
    expected = set(subprocess.check_output(
        ['git', 'ls-files', '--', *kits], text=True).splitlines())
    assert expected
    docs = set(subprocess.check_output(
        ['git', 'ls-files', '--', 'docs/*.md'], text=True).splitlines())
    assert len(docs) >= 9
    assert {'docs/SINGLE-IMPLEMENTATION.md', 'docs/THROUGHPUT.md', 'docs/PROPAGATION.md', 'docs/M0LTE-STAGED.md'} <= docs
    wheel_path, sdist_path = distributions()
    with zipfile.ZipFile(wheel_path) as archive:
        assert not any('results' in Path(name).parts for name in archive.namelist())
        wheel = {name.removeprefix('hfinterop/') for name in archive.namelist()
                 if name.startswith('hfinterop/')}
    with tarfile.open(sdist_path, 'r:gz') as archive:
        assert not any('results' in Path(member.name).parts for member in archive.getmembers())
        sdist = {member.name.split('/', 1)[1] for member in archive.getmembers()
                 if member.isfile() and '/' in member.name}
    allowed = set(kits) | {'docs', 'tests', '.github', 'hfinterop.egg-info'}
    for contents in (wheel, sdist):
        assert not any(Path(name).name == 'PHASE2.md' or
                       Path(name).name.upper() == 'VALIDATION.MD' for name in contents)
        assert all('/' not in name or name.split('/')[0] in allowed for name in contents)
        assert not any(Path(name).name == 'operator-run.sh' for name in contents)
        assert docs <= contents
        assert {'tests/test_flow_m0lte.py', 'tests/test_staged_m0lte.py',
                'tests/test_m0lte_sdk.py', 'tests/test_shrike.py', 'tests/test_shrike_review.py',
                'tests/test_signum.py', 'tests/test_ardop_admit.py',
                'tests/test_ardop_admit_integration.py', 'tests/test_ardop_storage_budget.py',
                'tests/test_ardop_storage_probe.py', 'throughput_fixtures.py'} <= contents
        actual = {name for name in contents if name.split('/')[0] in kits}
        assert actual == expected
        assert {'interop_tables.py', 'tables_hf.py', 'tables_checks.py',
                'interop_roundtrip.py', 'roundtrip_checks.py', 'interop_defaults.py',
                'matrix_native.py', 'receipt_native.py', 'propagation.py', 'propagation_channel.py',
                'station_clock.py', 'propagation_validation.py', 'propagation_checks.py',
                'channel_sounding.py', 'channel-sounding.json',
                'sweep-propagation-smoke.toml'} <= contents
        assert not any(Path(name).suffix.lower() in {'.wav', '.flac', '.pcm'} for name in contents)
        assert not any(part in {'peers', '.venv', 'target', '__pycache__', '.git', 'results'}
                       for name in contents for part in Path(name).parts)


def test_ardop_extra_and_runtime_share_numeric_baseline():
    import json
    project = tomllib.loads(Path('pyproject.toml').read_text())['project']
    lock = json.loads(Path('ardop/python-lock.json').read_text())
    for name, version in lock['packages'].items():
        requirement = f'{name}=={version}'
        assert requirement in project['dependencies']
        assert all(not r.startswith(name + '==') or r == requirement
                   for r in project['optional-dependencies']['ardop'])


def closed_program_files(members):
    """Compiled programs, and any file with the pinned contents of the ARDOP 2 program."""
    import hashlib
    import json
    pinned = set()
    for entry in (e for release in json.loads(Path('ardop/ardop2-pins.json').read_text())['kits'].values()
                  for e in release['platforms'].values()):
        pinned |= {file['sha256'] for file in entry['files'].values()} | {entry['archive']['sha256']}
    assert pinned
    magic = (b'\x7fELF', b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'MZ')
    return [name for name, data in members if data.startswith(magic) or hashlib.sha256(data).hexdigest() in pinned]


def test_repository_holds_no_closed_program():
    """hfinterop fetches the ARDOP 2 program for each user and never redistributes it."""
    tracked = subprocess.check_output(['git', 'ls-files'], text=True).splitlines()
    assert closed_program_files((name, Path(name).read_bytes()) for name in tracked if Path(name).is_file()) == []
    assert closed_program_files([('planted', b'\x7fELF...')]) == ['planted']


def test_distributions_hold_no_closed_program():
    wheel, sdist = distributions()
    with zipfile.ZipFile(wheel) as archive:
        assert closed_program_files((name, archive.read(name)) for name in archive.namelist()) == []
    with tarfile.open(sdist, 'r:gz') as archive:
        assert closed_program_files((m.name, archive.extractfile(m).read()) for m in archive.getmembers() if m.isfile()) == []
