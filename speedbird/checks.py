# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit harness selftests; outside default pytest collection."""
from contextlib import ExitStack
import json
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

import paths as p
import run as h
import interop_sessions as s


def test_peer_free_stale_receipt_is_refused(monkeypatch, tmp_path):
    receipt = tmp_path / 'build.json'
    receipt.write_text(json.dumps({'archive_path': str(tmp_path / 'missing.zip')}))
    monkeypatch.setattr(p, 'RECEIPT', receipt)
    with pytest.raises(RuntimeError, match='absent or stale'):
        p.validate()


def test_peer_free_the_extracted_tree_must_match_its_archive(tmp_path):
    (tmp_path / 'a').mkdir()
    (tmp_path / 'a' / 'x.py').write_text('x = 1\n')
    digest = p.tree_digest(['a/', 'a/x.py'], tmp_path)
    (tmp_path / 'a' / 'x.py').write_text('x = 2\n')
    assert p.tree_digest(['a/', 'a/x.py'], tmp_path) != digest
    (tmp_path / 'a' / 'planted.py').write_text('')
    with pytest.raises(RuntimeError, match='differs from its archive'):
        p.tree_digest(['a/', 'a/x.py'], tmp_path)


@pytest.mark.parametrize('mutation', ['bytes', 'symlink'])
def test_peer_free_setup_refuses_changed_cached_archive_bytes(tmp_path, monkeypatch, mutation):
    import prepare
    import zipfile
    archive = tmp_path/'source.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.writestr('source/a.py', 'pinned = True\n')
    monkeypatch.setattr(prepare, 'CACHE', tmp_path/'cache')
    prepare.CACHE.mkdir()
    pin = p.sha256(archive)
    extracted, names, root = prepare.extract(archive, pin)
    target = root/'a.py'
    if mutation == 'bytes':
        target.write_text('pinned = False\n')
    else:
        target.unlink()
        target.symlink_to(archive)
    with pytest.raises(RuntimeError, match='differs from its archive'):
        prepare.extract(archive, pin)
    assert target.is_symlink() if mutation == 'symlink' else target.read_text() == 'pinned = False\n'
    assert p.sha256(archive) == pin


def test_peer_free_the_adapter_runs_isolated_with_its_own_numba_cache():
    argv = [str(part) for part in p.station_argv(2300, 'N1CALL', False)]
    assert argv[1:3] == ['-I', '-B'] and argv[-4:] == ['station', '2300', 'N1CALL', 'false']
    env = p.station_env()
    assert env['NUMBA_CACHE_DIR'].startswith(str(p.CACHE)) and env['OMP_NUM_THREADS'] == '1'


@pytest.mark.parametrize('argv', [['pair'], ['session'], ['host'], ['host', '--with', 'xara'],
                                  ['host', '--with', 'speedbird'], ['control', '--with', 'opennms'],
                                  ['control', '--caller', 'speedbird']])
def test_peer_free_parser_rejects_invalid_pairings(argv):
    with pytest.raises(SystemExit):
        h.parse_args([*argv, '--out', '/nonexistent/x'])


@pytest.fixture
def real_peer():
    if not p.RECEIPT.exists():
        pytest.skip(f'no setup receipt at {p.RECEIPT}; run hfinterop --kit speedbird setup')
    p.validate()


@pytest.mark.usefixtures('real_peer')
def test_real_adapter_serves_the_host_interface_and_refuses_bad_requests(tmp_path):
    args = SimpleNamespace(registered=False, compression='OFF')
    lines = []
    with ExitStack() as resources:
        peer = h.SPEEDBIRD.open(args, 2300, lines.append, 'N1CALL', 'N0CALL', tmp_path / 'peer.log', resources)
        replies = [line for line in lines if not line.startswith('BUSY ')]
        assert replies[0].startswith('VERSION ') and replies[1:5] == ['OK'] * 4
        out = peer.exchange(np.zeros(4 * s.BLOCK), 0)
        assert out.shape == (4 * s.BLOCK,) and not out.any()
        peer.command('NOSUCH')
        assert lines[-1] == 'WRONG'
    broken = subprocess.run([str(part) for part in p.station_argv(2300, 'N1CALL', False)],
                            input=b'STEP 100\n', capture_output=True, timeout=120, env=p.station_env())
    assert broken.returncode == 2 and b'multiple of 480' in broken.stderr


@pytest.mark.usefixtures('real_peer')
def test_real_control_session_delivers_both_ways(tmp_path):
    args = h.parse_args(['control', '--bw', '2300', '--caller', 'a', '--bytes', '64', '--out', str(tmp_path / 'r')])
    args.out.mkdir()
    row = s.run_case(args, 2300, 'a', h.SPEEDBIRD, h.SPEEDBIRD)
    assert row['ok'] and row['outcome'] == 'pass', row.get('error')
    assert row['received']['a']['received_length'] == row['received']['b']['received_length'] == 64


@pytest.mark.parametrize('drift', ['version','content'])
def test_peer_free_selected_runtime_drift_is_refused(tmp_path,monkeypatch,drift):
    import sys,zipfile
    archive=tmp_path/'source.zip'
    with zipfile.ZipFile(archive,'w') as z:z.writestr('input.py','fixture')
    extracted=tmp_path/'source';extracted.mkdir();(extracted/'input.py').write_text('fixture')
    expected=dict(python='3.13.fixture',packages={'numpy':'locked'},files_sha256='a'*64)
    actual=dict(expected,**({'packages':{'numpy':'changed'}} if drift=='version' else {'files_sha256':'b'*64}))
    chosen=dict(flow_inputs=p.flow_inputs(),harness_root=str(p.HERE),archive_url='fixture',archive_path=str(archive),archive_sha256=p.sha256(archive),source_root=str(extracted),python=sys.executable,adapter_sha256=p.sha256(p.HERE/'adapter.py'),extract_root=str(extracted),source_sha256=p.tree_digest(['input.py'],extracted),runtime=expected)
    monkeypatch.setattr(p,'selection',lambda:chosen)
    monkeypatch.setattr(p,'SOURCE',extracted);monkeypatch.setattr(p,'PYTHON',__import__('pathlib').Path(sys.executable))
    monkeypatch.setattr(p,'runtime_identity',lambda python:actual,raising=False)
    with pytest.raises(RuntimeError,match='runtime.*expected.*detected.*setup'):p.validate()
