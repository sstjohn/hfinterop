# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free hash binding, offline setup and keying-admission checks."""
import json
from pathlib import Path
import subprocess

import pytest

import paths as p
import prepare as setup


@pytest.mark.parametrize('missing', ['cargo', 'rustc', 'version'])
def test_peer_free_toolchain_requires_provisioning_without_download(tmp_path, monkeypatch, missing):
    monkeypatch.setattr(setup, 'TOOLCHAIN', tmp_path)
    binary = tmp_path / 'cargo/bin'
    binary.mkdir(parents=True)
    for name in ('cargo', 'rustc'):
        if name != missing:
            (binary / name).touch()
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        assert argv[0] in [str(binary / name) for name in ('cargo', 'rustc')]
        assert argv[1:] == [f'+{setup.RUST_VERSION}', '--version']
        assert kwargs['env']['RUSTUP_AUTO_INSTALL'] == '0'
        return subprocess.CompletedProcess(argv, 1, '', 'toolchain absent')

    monkeypatch.setattr(setup.subprocess, 'run', run)
    with pytest.raises(RuntimeError, match='requires Rust 1.90.0.*HFMODEM_INTEROP_TOOLCHAIN'):
        setup.prepare_toolchain(setup.toolchain_environment())
    assert not (tmp_path / 'bootstrap').exists()


@pytest.mark.parametrize('version', ['1.90.0', '1.90.1', '1.90.0-nightly'])
@pytest.mark.parametrize('checked', ['cargo', 'rustc'])
def test_peer_free_toolchain_checks_cargo_and_compiler(tmp_path, monkeypatch, version, checked):
    monkeypatch.setattr(setup, 'TOOLCHAIN', tmp_path)
    binary = tmp_path / 'cargo/bin'
    binary.mkdir(parents=True)
    for name in ('cargo', 'rustc'):
        (binary / name).touch()
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        name = Path(argv[0]).name
        assert kwargs['env']['RUSTUP_AUTO_INSTALL'] == '0'
        reported = version if name == checked else setup.RUST_VERSION
        return subprocess.CompletedProcess(argv, 0, f'{name} {reported} (test)\n', '')

    monkeypatch.setattr(setup.subprocess, 'run', run)
    if version == setup.RUST_VERSION:
        assert setup.prepare_toolchain(setup.toolchain_environment()) == binary / 'cargo'
        assert [Path(call[0]).name for call in calls] == ['cargo', 'rustc']
    else:
        with pytest.raises(RuntimeError, match='requires Rust'):
            setup.prepare_toolchain(setup.toolchain_environment())


@pytest.fixture
def source(tmp_path, monkeypatch):
    original = tmp_path / 'archive'
    original.mkdir()
    (original / 'lib.rs').write_bytes(b'pub fn signal() {}\n')
    files = {'lib.rs': p.sha256(original / 'lib.rs')}
    monkeypatch.setattr(setup, 'inventory', lambda: files)
    monkeypatch.setattr(setup, 'SOURCE', tmp_path / 'cache' / 'source')
    return original, files


def test_peer_free_source_copy_and_offline_reuse(source, monkeypatch):
    original, files = source
    monkeypatch.setattr(setup.subprocess, 'run', lambda *a, **k: pytest.fail('network used'))
    setup.fetch_source(original)
    p.validate_source(setup.SOURCE, files)
    setup.fetch_source()
    assert (original / 'lib.rs').read_bytes() == (setup.SOURCE / 'lib.rs').read_bytes()


@pytest.mark.parametrize('damage', ['changed', 'extra', 'missing', 'symlink'])
def test_peer_free_source_damage_refused_without_repair(source, damage):
    original, files = source
    setup.fetch_source(original)
    target = setup.SOURCE / 'lib.rs'
    if damage == 'changed':
        target.write_bytes(b'changed')
    elif damage == 'extra':
        (setup.SOURCE / 'extra').write_bytes(b'extra')
    elif damage == 'missing':
        target.unlink()
    else:
        target.unlink()
        target.symlink_to(original / 'lib.rs')
    with pytest.raises(RuntimeError):
        setup.fetch_source(original)
    if damage == 'changed':
        assert target.read_bytes() == b'changed'


def test_peer_free_download_hash_mismatch_never_activates(source, monkeypatch):
    def download(argv, **kwargs):
        Path(argv[argv.index('--output') + 1]).write_bytes(b'wrong')
        return subprocess.CompletedProcess(argv, 0, '200', '')
    monkeypatch.setattr(setup.subprocess, 'run', download)
    with pytest.raises(RuntimeError, match='archive SHA-256 mismatch') as error:
        setup.fetch_source()
    import hashlib
    assert all(value in str(error.value) for value in (
        'VerityRF 0.1.28', 'e8390d010ef9812feb0e29fcb36bb212b73aad8d3fbd53cd2dcbacd14fd812f1',
        hashlib.sha256(b'wrong').hexdigest(), 'https://modem.verityrf.com/0.1.28/', '--source-copy'))
    assert not setup.SOURCE.exists()


@pytest.mark.parametrize('version_status', ['200', '404', '410'])
def test_peer_free_version_fetch_precedes_latest_and_checks_hash(source, tmp_path, monkeypatch, version_status):
    import io
    import tarfile
    original, files = source
    archive = tmp_path / 'archive.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        entry = tarfile.TarInfo('verityrf-0.1.28/lib.rs')
        body = (original / 'lib.rs').read_bytes()
        entry.size = len(body)
        tar.addfile(entry, io.BytesIO(body))
    doc = json.loads((p.HERE / 'source.json').read_text())
    doc['archive_sha256'] = p.sha256(archive)
    (tmp_path / 'source.json').write_text(json.dumps(doc))
    monkeypatch.setattr(setup, 'HERE', tmp_path)
    calls = []
    def download(argv, **kwargs):
        calls.append(argv[-1])
        status = version_status if argv[-1] == doc['version_url'] else '200'
        Path(argv[argv.index('--output') + 1]).write_bytes(archive.read_bytes())
        return subprocess.CompletedProcess(argv, 0, status, '')
    monkeypatch.setattr(setup.subprocess, 'run', download)
    setup.fetch_source()
    assert calls == ([doc['version_url']] if version_status == '200' else [doc['version_url'], doc['url']])
    p.validate_source(setup.SOURCE, files)


@pytest.mark.parametrize('version_status', ['200', '403', '404'])
def test_peer_free_moved_archive_or_http_error_names_pin_and_never_activates(source, monkeypatch, version_status):
    doc = json.loads((p.HERE / 'source.json').read_text())
    calls = []
    def download(argv, **kwargs):
        calls.append(argv[-1])
        Path(argv[argv.index('--output') + 1]).write_bytes(b'moved archive')
        status = version_status if argv[-1] == doc['version_url'] else '200'
        return subprocess.CompletedProcess(argv, 0, status, '')
    monkeypatch.setattr(setup.subprocess, 'run', download)
    with pytest.raises(RuntimeError) as caught:
        setup.fetch_source()
    assert doc['version'] in str(caught.value)
    assert doc['archive_sha256'] in str(caught.value)
    assert len(calls) == (2 if version_status == '404' else 1)
    assert not setup.SOURCE.exists()


@pytest.fixture
def receipt(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    root.mkdir()
    (root / 'file').write_bytes(b'source')
    monkeypatch.setattr(p, 'SOURCE', root)
    monkeypatch.setattr(p, 'inventory', lambda: {'file': p.sha256(root / 'file')})
    monkeypatch.setattr(p, 'RECEIPT', tmp_path / 'build.json')
    probe = tmp_path / 'probe'
    probe.write_bytes(b'probe')
    monkeypatch.setattr(p, 'PROBE', probe)
    record = dict(source_pin=p.PIN, source_root=str(root), source_url=p.URL,
                  profile=p.PROFILE, rust_version=p.RUST_VERSION, build_inputs=p.build_inputs(),
                  probe_path=str(probe), probe_sha256=p.sha256(probe),
                  matrix_source=str(root), matrix_inventory={'file': p.sha256(root / 'file')})
    p.RECEIPT.write_text(json.dumps(record))
    return record


@pytest.mark.parametrize('field', ['source_pin', 'source_root', 'source_url', 'profile',
                                  'rust_version', 'build_inputs', 'probe_sha256',
                                  'matrix_inventory'])
def test_peer_free_stale_receipt_refused(receipt, field):
    p.validate()
    receipt[field] = ''
    p.RECEIPT.write_text(json.dumps(receipt))
    with pytest.raises(RuntimeError, match='stale'):
        p.validate()


@pytest.mark.parametrize('binary', ['probe_path'])
def test_peer_free_changed_binary_refused(receipt, binary):
    Path(receipt[binary]).write_bytes(b'changed')
    with pytest.raises(RuntimeError, match='stale'):
        p.validate()




def test_peer_free_archive_pin_is_complete_and_dependencies_keep_upstream_checksums():
    import tomllib
    doc = json.loads((p.HERE / 'source.json').read_text())
    assert doc['commit'] is None
    assert doc['version'] == '0.1.28'
    assert {'LICENSE', 'Cargo.lock', 'crates/verityrf-modem/src/link_sm.rs'} <= doc['files'].keys()
    lock = tomllib.loads((p.HERE / 'Cargo.lock').read_text())
    for package in lock['package']:
        if 'source' in package:
            assert package['source'] == 'registry+https://github.com/rust-lang/crates.io-index'
            assert len(package['checksum']) == 64


def test_native_control_has_exact_bidirectional_bytes_and_close(tmp_path):
    import sys
    if not p.RECEIPT.exists():
        pytest.skip(f'no setup receipt at {p.RECEIPT}; run hfinterop --kit verityrf setup')
    p.validate()
    result = subprocess.run([sys.executable, str(p.HERE / 'cli.py'), 'control', '--bytes', '64',
                             '--keep-going', '--out', str(tmp_path / 'control')],
                            capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads((tmp_path / 'control/result.json').read_text())
    assert report['complete'] and len(report['cases']) == 6
    assert all(row['ok'] for row in report['cases'])


def test_peer_free_failed_build_preserves_active_receipt_and_binary(source, tmp_path, monkeypatch):
    import matrix_native
    original, files = source
    active = tmp_path / 'active'
    active.mkdir()
    binary = active / 'probe'
    binary.write_bytes(b'active probe')
    receipt = tmp_path / 'build.json'
    receipt.write_bytes(b'active receipt')
    monkeypatch.setattr(setup, 'CACHE', tmp_path)
    monkeypatch.setattr(setup, 'RECEIPT', receipt)
    monkeypatch.setattr(setup, 'prepare_toolchain', lambda env: Path('/provided/cargo'))
    monkeypatch.setattr(setup, 'prepare_manifest', lambda source: tmp_path / 'Cargo.toml')
    monkeypatch.setattr(matrix_native, 'prepare', lambda source, cache, kit: original)
    def fail(argv, **kwargs):
        assert '--locked' in argv and '--release' in argv
        assert kwargs['env']['RUSTUP_AUTO_INSTALL'] == '0'
        assert kwargs['env']['VERITYRF_NO_HAMLIB'] == '1'
        assert kwargs['env']['CARGO_BUILD_JOBS'] == '1'
        raise subprocess.CalledProcessError(1, argv)
    monkeypatch.setattr(setup.subprocess, 'run', fail)
    assert setup.main(['--source-copy', str(original)]) == 1
    assert receipt.read_bytes() == b'active receipt'
    assert binary.read_bytes() == b'active probe'
