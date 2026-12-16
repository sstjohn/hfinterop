# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit Kestrel kit selftests; peer-free checks never install a runtime."""
import json
from types import SimpleNamespace

import pytest

import paths as p
import prepare
import run as h
import interop_sessions as s

RELEASE = 'c' * 40


def identity(root=None, version='0.7.1'):
    return dict(rig=p.rig(p.KIT), python='/venv/bin/python', harness_root=str(p.HERE), source_url=p.SOURCE_URL, source_pin=p.PIN, verified_commit=RELEASE,
                harness_inputs={'staged.py': 'adapter-sha'},
                kestrel_source_root=root, kestrel_source_kind='installed' if root is None else 'archive',
                kestrel_source_identity={'package_versions': dict.fromkeys(p.PACKAGES, version), 'sha256': 'abc'})


def test_peer_free_setup_requires_verified_checkout(monkeypatch, tmp_path):
    root = tmp_path / 'checkout'
    monkeypatch.setattr(prepare, 'ROOT', root)
    monkeypatch.setattr(prepare, 'CACHE', tmp_path)
    monkeypatch.setattr(prepare, 'RECEIPT', tmp_path / 'build.json')
    inspected, commands = [], []
    monkeypatch.setattr(prepare, 'verify_checkout', lambda: inspected.append('commit'))
    monkeypatch.setattr(prepare, 'source_identity', lambda path: inspected.append(path))
    monkeypatch.setattr(prepare.subprocess, 'run', lambda argv, **kw: commands.append(argv))
    monkeypatch.setattr(prepare.subprocess, 'check_output', lambda *a, **kw: json.dumps(identity(str(root))))
    assert prepare.main([]) == 0
    assert commands[0][-3:] == [str(root / 'packages' / name) for name in p.PACKAGES]
    assert inspected == ['commit', root]
    assert json.loads(prepare.RECEIPT.read_text()) == identity(str(root))


def test_peer_free_bad_tree_preserves_receipt_without_installing(monkeypatch, tmp_path):
    receipt = tmp_path / 'build.json'
    receipt.write_text('previous selection')
    monkeypatch.setattr(prepare, 'ROOT', tmp_path / 'incomplete')
    monkeypatch.setattr(prepare, 'RECEIPT', receipt)
    assert prepare.main([]) == 1
    assert receipt.read_text() == 'previous selection'


def test_peer_free_failed_install_preserves_receipt(monkeypatch, tmp_path):
    receipt = tmp_path / 'build.json'
    receipt.write_text('previous selection')
    monkeypatch.setattr(prepare, 'ROOT', None)
    monkeypatch.setattr(prepare, 'RECEIPT', receipt)

    def fail(*args, **kwargs):
        raise prepare.subprocess.CalledProcessError(1, 'pip')

    monkeypatch.setattr(prepare.subprocess, 'run', fail)
    assert prepare.main([]) == 1
    assert receipt.read_text() == 'previous selection'


@pytest.mark.parametrize('change', ['missing', 'rig', 'python', 'harness_root', 'kestrel_source_root',
                                    'kestrel_source_identity', 'harness_inputs'])
def test_peer_free_changed_selection_requires_setup(monkeypatch, tmp_path, change):
    actual = identity()
    chosen = dict(actual)
    if change == 'missing':
        chosen = {}
    else:
        chosen[change] = 'changed'
    receipt = tmp_path / 'build.json'
    receipt.write_text(json.dumps(chosen))
    monkeypatch.setattr(p, 'RECEIPT', receipt)
    monkeypatch.setattr(p, 'current', lambda: actual)
    with pytest.raises(RuntimeError, match='absent or stale'):
        p.validate()
    receipt.write_text(json.dumps(actual))
    p.validate()


@pytest.mark.parametrize('tree,commit,changed,valid', [
    (None, RELEASE, '', False), ('/tree', '0'*40, '', False),
    ('/tree', RELEASE, ' M packages/hfmodem/hfmodem/foo.py', False),
    ('/tree', RELEASE, '', True)])
def test_peer_free_source_commit_required(monkeypatch, tree, commit, changed, valid):
    monkeypatch.setattr(p, 'ROOT', tree)
    monkeypatch.setattr(p, 'git', lambda root, *args:
                        (RELEASE if '--verify' in args else commit) if args[0] == 'rev-parse' else changed)
    if valid:
        assert p.verify_checkout() == RELEASE
    else:
        with pytest.raises(RuntimeError, match='requires'):
            p.verify_checkout()


def test_peer_free_control_runs_both_kestrel_stations_and_both_callers(monkeypatch, tmp_path):
    args = h.parse_args(['control', '--out', str(tmp_path / 'out')])
    monkeypatch.setattr(h, 'parse_args', lambda: args)
    monkeypatch.setattr(p, 'validate', lambda: None)
    monkeypatch.setattr(s, 'provenance', lambda kits: {'kits': [kit.KIT for kit in kits]})
    cases = []

    def run_case(args, bw, caller, a, b):
        assert a is b is s.KESTREL
        cases.append((bw, caller))
        return {'ok': True}

    monkeypatch.setattr(s, 'run_case', run_case)
    monkeypatch.setattr(s, 'summary', lambda *a: None)
    assert h.main() == 0
    assert cases == [(bw, caller) for bw in (500, 2300, 2750) for caller in ('a', 'b')]
    assert json.loads((args.out / 'result.json').read_text())['provenance'] == {'kits': ['kestrel']}


@pytest.mark.parametrize('argv', [['control', '--caller', 'kestrel'], ['control', '--bytes', '0'], ['session']])
def test_peer_free_control_rejects_invalid_cases(argv):
    with pytest.raises(SystemExit):
        h.parse_args([*argv, '--out', '/nonexistent/control'])


def test_peer_free_each_kestrel_uses_its_own_clock_for_commands_and_audio():
    arq, seen = SimpleNamespace(time=None), []
    endpoints = []
    for sample in (s.RATE, 10 * s.RATE):
        endpoint = s.Kestrel.__new__(s.Kestrel)
        endpoint.arq, endpoint.t = arq, s.Timeline()
        endpoint.t.n = sample
        endpoint.host = SimpleNamespace(_dispatch=lambda line: seen.append(arq.time.monotonic()))
        endpoint.modem = SimpleNamespace(poll=lambda: None,
                                         transmit=lambda data: seen.append(arq.time.monotonic()))
        endpoint.output = lambda at: None
        endpoint.step = lambda heard, at: seen.append(arq.time.monotonic())
        endpoints.append(endpoint)
    a, b = endpoints
    with a.driving(), b.driving():
        for endpoint in endpoints:
            endpoint.command('VERSION')
            endpoint.command('SEND 00')
            endpoint.exchange(None, 0)
    assert seen == [a.t.clock()] * 3 + [b.t.clock()] * 3
    assert arq.time is None


def test_real_control_session_delivers_both_ways(tmp_path):
    if p.ROOT is None:
        pytest.skip(f'Provide HFMODEM_TREE=/path/to/hfmodem with clean runtime sources at {p.PIN}, '
                    'then run bash kestrel/check.sh setup for the real control-session test')
    p.validate()
    args = h.parse_args(['control', '--bw', '2300', '--caller', 'a', '--bytes', '64', '--out', str(tmp_path / 'r')])
    args.out.mkdir()
    row = s.run_case(args, 2300, 'a', s.KESTREL, s.KESTREL)
    assert row['ok'] and row['outcome'] == 'pass', row.get('error')
    assert row['received']['a']['received_length'] == row['received']['b']['received_length'] == 64
