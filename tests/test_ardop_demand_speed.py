# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Scheduler, fork isolation and failure contracts without native packages."""
import functools
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import ModuleType

import pytest

from ardop import besra_demand_capture as forked
from ardop.round_demand import two_cases


def test_two_cases_overlap_but_write_in_order():
    barrier = threading.Barrier(2)
    lock = threading.Lock()
    active = peak = 0
    def execute(i):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        if i < 4:
            barrier.wait(timeout=5)
        if i % 2 == 0:
            time.sleep(.02)  # Force the later case to finish first.
        with lock:
            active -= 1
        return i
    assert list(two_cases(execute, range(5))) == list(range(5))
    assert peak == 2 and active == 0


@pytest.fixture
def module(monkeypatch):
    module = ModuleType('hfmodem.besra.fake')
    module.FRAMES = {72: [1, 2]}
    module._DATA_LADDER = {500: [(72, 80)]}
    module.cache = functools.lru_cache()(lambda x: x)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def test_fork_children_start_pristine_and_close_parent_files(module, tmp_path):
    initial = forked.module_fingerprint()
    parent = os.getpid()
    with (tmp_path/'parent-file').open('w') as inherited:
        fd = inherited.fileno()
        def execute(i):
            assert os.getpid() != parent
            assert forked.module_fingerprint() == initial
            with pytest.raises(OSError):
                os.fstat(fd)
            if i < 2:
                (tmp_path/f'child-{i}').touch()
                deadline = time.monotonic()+5
                while not (tmp_path/f'child-{1-i}').exists():
                    if time.monotonic() >= deadline:
                        raise TimeoutError('children did not overlap')
                    time.sleep(.005)
            module.FRAMES[72].append(i)
            module._DATA_LADDER[500].clear()
            module.cache(i)
            # More than pipe capacity: both children must be drained/reaped.
            return {'i': i, 'pid': os.getpid(), 'blob': 'x'*200000}
        rows = []
        for pair in ([0, 1], [2]):
            rows += forked.fork_runs(pair, execute, forked.module_fingerprint, initial)
    assert [r['i'] for r in rows] == [0, 1, 2]
    assert len({r['pid'] for r in rows}) == 3
    assert forked.module_fingerprint() == initial
    for row in rows:
        with pytest.raises(ChildProcessError):
            os.waitpid(row['pid'], os.WNOHANG)


@pytest.mark.parametrize('change', ['frame', 'ladder', 'cache', 'file', 'rng'])
def test_module_fingerprint_detects_parent_state(module, tmp_path, change):
    initial = forked.module_fingerprint()
    if change == 'frame':
        module.FRAMES[72].append(3)
    elif change == 'ladder':
        module._DATA_LADDER[500].clear()
    elif change == 'cache':
        module.cache(1)
    elif change == 'rng':
        import random
        module.rng = random.Random(1)
    else:
        module.file = (tmp_path/'open').open('w')
    try:
        if change in ('frame', 'ladder'):
            with pytest.raises(ValueError, match='parent module state changed'):
                forked.fork_runs([0], lambda _: None, forked.module_fingerprint, initial)
        else:
            with pytest.raises((TypeError, ValueError), match='module state|cache was exercised'):
                forked.module_fingerprint()
    finally:
        if change == 'file':
            module.file.close()


def test_fork_child_start_guard(module, monkeypatch):
    initial = forked.module_fingerprint()
    original_fork = os.fork
    def dirty_fork():
        pid = original_fork()
        if pid == 0:
            module.FRAMES.clear()
        return pid
    monkeypatch.setattr(os, 'fork', dirty_fork)
    with pytest.raises(RuntimeError, match='child module state differs before run'):
        forked.fork_runs([0], lambda _: pytest.fail('must not execute'), forked.module_fingerprint, initial)


@pytest.mark.parametrize('failure', ['exception', 'signal', 'timeout', 'invalid-json'])
def test_child_failure_reaps_all_children(monkeypatch, failure):
    pids = []
    original_fork = os.fork
    def remember_fork():
        pid = original_fork()
        if pid:
            pids.append(pid)
        return pid
    monkeypatch.setattr(os, 'fork', remember_fork)
    def execute(i):
        if i == 0:
            if failure == 'exception':
                raise ValueError('broken case')
            if failure == 'signal':
                os.kill(os.getpid(), signal.SIGKILL)
            if failure == 'invalid-json':
                os._exit(0)
        time.sleep(10)
    with pytest.raises((RuntimeError, TimeoutError, ValueError)):
        forked.fork_runs([0, 1], execute, lambda: 'pristine', 'pristine', timeout=.3)
    assert len(pids) == 2
    for pid in pids:
        with pytest.raises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)


@pytest.mark.parametrize('failure', ['extra', 'missing', 'exit'])
def test_capture_rejects_broken_parent(tmp_path, monkeypatch, failure):
    header = dict(setting_hz=500, matrix=dict(cases=[]))
    def execute(argv, *, stdout, stderr, cwd):
        if failure == 'extra':
            stdout.write('[]\n')
        stderr.write('native failure')
        return subprocess.CompletedProcess(argv, 1 if failure == 'exit' else 0)
    if failure == 'missing':
        header['matrix']['cases'] = [{}]
    monkeypatch.setattr(forked.subprocess, 'run', execute)
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        forked.capture(['fixture'], header, tmp_path/'first.jsonl')


def test_capture_parent_audits_and_imports_once(module, monkeypatch, tmp_path, capsys):
    from ardop import besra_demand_support as support
    calls = []
    cases = [dict(case=i) for i in range(3)]
    monkeypatch.setattr(support, 'source_audit', lambda root: calls.append('audit'))
    monkeypatch.setattr(support, 'audit_complete', lambda audit: True)
    monkeypatch.setattr(support, 'inventory', lambda root, setting: [])
    monkeypatch.setattr(support, 'declaration', lambda modes: {'cases': cases})
    monkeypatch.setattr(forked, 'preload', lambda root: calls.append('preload'))
    manifest = tmp_path/'input.json'
    manifest.write_text(json.dumps(dict(setting_hz=500, cases=cases)))
    parent = os.getpid()
    def run(root, setting, case, block, recording):
        assert os.getpid() != parent
        assert module.FRAMES[72] == [1, 2]
        module.FRAMES[72].append('exercised')
        return [case, block, recording, os.getpid()]
    forked.serve(tmp_path, manifest, run)
    triples = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [[row[:3] for row in triple] for triple in triples] == [
        [[case, block, recording] for block, recording in forked.CHECKS] for case in cases]
    assert len({row[3] for triple in triples for row in triple}) == 9
    assert calls == ['audit', 'preload']


@pytest.mark.skipif(os.environ.get('HFINTEROP_TEST_NATIVE_DEMAND_SPEED') != '1',
                    reason='opt-in native fork/process equivalence and timing')
def test_native_besra_forks_equal_processes(tmp_path):
    from ardop.besra_demand_support import inventory, declaration
    from ardop.round_demand import execute_case
    from sweep_backends import resolve
    source = resolve('ardop1', 'besra', 'native-host-parser')['source_receipt']['source_copy']
    cases = declaration(inventory(source, 500))['cases']
    # Every entry/window, with parity/rung variants exercised by the full matrix.
    selected = {}
    for case in cases:
        selected.setdefault((case['entry'], case['window']), case)
    header = dict(setting_hz=500, matrix=dict(cases=list(selected.values())))
    argv = [sys.executable, '-I', '-B', str(Path(forked.__file__).with_name('besra_demand.py')), source]
    started = time.monotonic()
    forked.capture(argv, header, tmp_path/'first.jsonl')
    fork_seconds = time.monotonic()-started
    forked.capture(argv, header, tmp_path/'second.jsonl')
    assert (tmp_path/'first.jsonl').read_bytes() == (tmp_path/'second.jsonl').read_bytes()
    triples = [json.loads(line) for line in (tmp_path/'first.demand-native.jsonl').read_text().splitlines()]
    started = time.monotonic()
    for case, triple in zip(selected.values(), triples):
        for (block, recording), expected in zip(forked.CHECKS, triple):
            actual = execute_case(argv, 500, int(case['mode'], 16), case['bound'], case['pattern'],
                                  block, recording, directory=tmp_path, case=case)
            assert actual == expected, (case, block, recording)
    timing = dict(cases=len(selected), runs=3*len(selected), fork_seconds=fork_seconds,
                  process_seconds=time.monotonic()-started)
    (tmp_path/'timing.json').write_text(json.dumps(timing, sort_keys=True)+'\n')
    print(json.dumps(timing, sort_keys=True), flush=True)


def test_acceptance_and_selfpair_share_one_probe_per_parameter(tmp_path):
    test = tmp_path/'test_fixture_reuse.py'
    test.write_text('''import pytest
from test_ardop_demand_native import native_capture

@pytest.fixture(scope='module', autouse=True)
def fake_probe():
    import ardop.round_demand as demand
    from pathlib import Path
    patch = pytest.MonkeyPatch()
    def probe(kit, bandwidth, directory):
        with Path(__file__).with_name('calls.txt').open('a') as output:
            output.write(f'{kit}-{bandwidth}\\n')
        return {'kit': kit, 'bandwidth': bandwidth}
    patch.setattr(demand, 'probe', probe)
    yield
    patch.undo()

def test_acceptance(native_capture):
    assert native_capture[2]['kit'] == native_capture[0]

def test_selfpair(native_capture):
    assert native_capture[2]['bandwidth'] == native_capture[1]
''')
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
               PYTHONPATH=os.pathsep.join([str(root), str(root/'tests')]))
    result = subprocess.run([sys.executable, '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider', str(test)],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout+result.stderr
    from ardop.contracts import BANDWIDTHS, KITS
    assert sorted((tmp_path/'calls.txt').read_text().splitlines()) == sorted(
        f'{kit}-{bandwidth}' for kit in KITS for bandwidth in BANDWIDTHS)
