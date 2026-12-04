# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free hash binding, offline setup and keying-admission checks."""
import json
from pathlib import Path
import subprocess

import pytest

import paths as p
import prepare as setup
import keygen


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
    monkeypatch.setattr(setup.subprocess, 'run', download)
    with pytest.raises(RuntimeError, match='hash differs'):
        setup.fetch_source()
    assert not setup.SOURCE.exists()


@pytest.fixture
def receipt(tmp_path, monkeypatch):
    root = tmp_path / 'source'
    root.mkdir()
    (root / 'file').write_bytes(b'source')
    monkeypatch.setattr(p, 'SOURCE', root)
    monkeypatch.setattr(p, 'inventory', lambda: {'file': p.sha256(root / 'file')})
    monkeypatch.setattr(p, 'RECEIPT', tmp_path / 'build.json')
    probe, generator = tmp_path / 'probe', tmp_path / 'keygen'
    probe.write_bytes(b'probe'); generator.write_bytes(b'generator')
    monkeypatch.setattr(p, 'PROBE', probe)
    record = dict(source_pin=p.PIN, source_root=str(root), source_url=p.URL,
                  profile=p.PROFILE, rust_version=p.RUST_VERSION, build_inputs=p.build_inputs(),
                  probe_path=str(probe), probe_sha256=p.sha256(probe),
                  keygen_path=str(generator), keygen_sha256=p.sha256(generator),
                  matrix_source=str(root), matrix_inventory={'file': p.sha256(root / 'file')})
    p.RECEIPT.write_text(json.dumps(record))
    return record


@pytest.mark.parametrize('field', ['source_pin', 'source_root', 'source_url', 'profile',
                                  'rust_version', 'build_inputs', 'probe_sha256', 'keygen_sha256',
                                  'matrix_inventory'])
def test_peer_free_stale_receipt_refused(receipt, field):
    p.validate()
    receipt[field] = ''
    p.RECEIPT.write_text(json.dumps(receipt))
    with pytest.raises(RuntimeError, match='stale'):
        p.validate()


@pytest.mark.parametrize('binary', ['probe_path', 'keygen_path'])
def test_peer_free_changed_binary_refused(receipt, binary):
    Path(receipt[binary]).write_bytes(b'changed')
    with pytest.raises(RuntimeError, match='stale'):
        p.validate()


@pytest.mark.parametrize('name', ['', '.', '..', '../foo', '/foo', 'a/b', 'a b', 'x'*65, 'é'])
def test_peer_free_keying_name_refuses_paths(name):
    with pytest.raises(RuntimeError):
        p.check_name(name)


@pytest.mark.parametrize('failed', [False, True])
def test_peer_free_build_is_locked_and_failure_keeps_receipt(source, tmp_path, monkeypatch, failed):
    import matrix_native
    monkeypatch.setattr(matrix_native, 'prepare', lambda root, cache: root)
    original, files = source
    cache = tmp_path / 'build-cache'
    cache.mkdir()
    receipt = cache / 'build.json'
    receipt.write_text('old receipt')
    monkeypatch.setattr(setup, 'CACHE', cache)
    monkeypatch.setattr(setup, 'RECEIPT', receipt)
    monkeypatch.setattr(setup, 'prepare_toolchain', lambda env: Path('cargo'))
    monkeypatch.setattr(setup, 'validate_source', lambda root, expected=None: p.validate_source(root, files))
    def build(argv, **kwargs):
        assert '--locked' in argv and '--release' in argv and '--bins' in argv
        assert kwargs['env']['CARGO_BUILD_JOBS'] == '1'
        assert kwargs['env']['HFMODEM_INTEROP_XARANEXT_SOURCE'] == str(setup.SOURCE)
        if failed:
            raise subprocess.CalledProcessError(1, argv)
        target = cache / 'target/release'
        target.mkdir(parents=True)
        for name in ('hfinterop-xaranext-probe', 'xara-keygen'):
            (target / name).write_bytes(name.encode())
    monkeypatch.setattr(setup.subprocess, 'run', build)
    assert setup.main(['--source-copy', str(original)]) == int(failed)
    if failed:
        assert receipt.read_text() == 'old receipt'
    else:
        record = json.loads(receipt.read_text())
        assert record['source_pin'] == p.PIN
        assert record['keygen_sha256'] == p.sha256(record['keygen_path'])


@pytest.mark.parametrize('failed', [False, True])
def test_peer_free_keygen_checks_before_activation(receipt, tmp_path, monkeypatch, failed):
    monkeypatch.setattr(p, 'CACHE', tmp_path / 'cache')
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        if '--out' in argv:
            hf = Path(argv[-1]) / 'hf_keying'
            hf.mkdir(parents=True)
            (hf / 'generated').write_bytes(b'keying')
        elif failed:
            raise subprocess.CalledProcessError(1, argv)
    monkeypatch.setattr(keygen.subprocess, 'run', run)
    if failed:
        with pytest.raises(subprocess.CalledProcessError):
            keygen.main(['--name', 'test-A'])
        assert not (p.CACHE / 'keyings' / p.PIN / 'test-A').exists()
    else:
        assert keygen.main(['--name', 'test-A']) == 0
        directory, record = p.keying('test-A')
        assert record['files'] == {'hf_keying/generated': p.sha256(directory / 'generated')}
        (directory / 'generated').write_bytes(b'changed')
        with pytest.raises(RuntimeError, match='hash differs'):
            p.keying('test-A')
    assert calls[1][1:3] == ['verify-keying', 'test-A']


def test_peer_free_named_station_arguments_and_provenance(tmp_path, monkeypatch):
    import interop_pair as pair
    from types import SimpleNamespace
    kit = SimpleNamespace(PROBE='probe', keying=lambda name: (tmp_path / 'hf_keying', {'name': name}))
    monkeypatch.setattr(pair, 'load_kit', lambda name: kit)
    captured = []
    monkeypatch.setattr(pair, 'Xara', lambda *args: captured.append(args) or SimpleNamespace(close=lambda: None))
    _, station = pair.xara('xaranext')
    args = SimpleNamespace(xaranext_keying='test-A')
    from contextlib import ExitStack
    with ExitStack() as resources:
        station.open(args, 500, print, 'N0CALL', 'N1CALL', tmp_path / 'log', resources)
    assert captured[0][-1] == ('test-A', str(tmp_path / 'hf_keying'))
