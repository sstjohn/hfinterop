# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Receipt binding and worker boundary checks (no upstream workers)."""
from pathlib import Path
import json
import sys
import wave

import numpy as np
import pytest

import interop_receipts as r
import portable


def test_peer_free_default_schedule_repeats_every_bandwidth_and_level(monkeypatch):
    from collections import Counter
    from receipt_producers import schedule
    from interop_tables import LADDER
    monkeypatch.setenv('HFINTEROP_FRAMES_PER_LEVEL', '4')
    counts = Counter(schedule())
    assert set(counts) == {(bw, level) for bw, top in LADDER.items() for level in range(1, top + 1)}
    assert min(counts.values()) >= 4


@pytest.mark.parametrize('producer', ['kestrel', 'all'])
@pytest.mark.parametrize('qualified', [False, True])
def test_peer_free_defaults_retains_scores_and_both_analyzers(tmp_path, monkeypatch, producer, qualified):
    import interop_defaults as d
    calls = []
    monkeypatch.setattr(d, 'produce', lambda producer, name, target, **kw:
                        calls.append((producer, name, kw['frames_per_level'])))
    score = dict(complete_key_pass=qualified,
                 worker=dict(returncode=0, error=None, live_processes=0),
                 tables={'whitener': dict(status='agree' if qualified else 'unresolved')})
    def recovery(target, **kw):
        assert kw['generated_independence'] is True
        assert kw['full_scan'] is True
        return dict(cells={'hfmodem': score, 'vara-by-ear': score})
    monkeypatch.setattr(d, 'recover', recovery)
    out = tmp_path / 'defaults'
    assert d.main(['--producer', producer, '--out', str(out)]) == int(not qualified)
    expected = ('kestrel', 'xaranext', 'xara-streisand', 'xara', 'speedbird', 'opennms') if producer == 'all' else ('kestrel',)
    assert calls == [(name, 'builtin', 4) for name in expected]
    report = json.loads((out / 'result.json').read_text())
    assert set(report['producers']['kestrel']['cells']) == {'hfmodem', 'vara-by-ear'}
    assert (out / 'summary.md').read_text().count('match' if qualified else 'unqualified') == 2 * len(expected)


def test_peer_free_defaults_requires_settling_corpus(tmp_path):
    from interop_defaults import main
    with pytest.raises(SystemExit):
        main(['--producer', 'all', '--frames-per-level', '1', '--out', str(tmp_path / 'unused')])
    assert not (tmp_path / 'unused').exists()


def test_peer_free_default_lesson_producer_has_no_builtin_selection(tmp_path, monkeypatch):
    import interop_defaults as d
    def unexpected(*args, **kwargs):
        pytest.fail('a generator requiring supplied states cannot emit defaults')
    monkeypatch.setattr(d, 'produce', unexpected)
    out = tmp_path / 'defaults'
    assert d.main(['--producer', 'vara-by-ear', '--out', str(out)]) == 2
    result = json.loads((out / 'result.json').read_text())
    assert result['producers']['vara-by-ear']['status'] == 'not-applicable'


def test_peer_free_default_speedbird_generation_keeps_jit_cache_outside_sources(tmp_path, monkeypatch):
    import receipt_producers as producers
    from types import SimpleNamespace
    kit = SimpleNamespace(PYTHON=Path(sys.executable), CACHE=tmp_path / 'cache', validate=lambda: None)
    monkeypatch.setattr(producers, 'load_kit', lambda name: kit)
    environments = []
    def run(command, directory, **kwargs):
        environments.append(kwargs['env'])
        (directory / 'worker.log').write_text('')
        return dict(returncode=0, error=None, live_processes=0)
    monkeypatch.setattr(producers, 'run_process', run)
    producers.produce('speedbird', 'builtin', tmp_path)
    assert environments[0]['NUMBA_CACHE_DIR'] == str(kit.CACHE / 'numba')


@pytest.fixture(autouse=True)
def small_profile(monkeypatch):
    monkeypatch.setattr(r, 'declared_profile', lambda: {'whitener':[2]})


def answer(tmp_path):
    with wave.open(str(tmp_path / 'audio.wav'), 'wb') as wav:
        wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        wav.writeframes(b'\0\0' * 100)
    arrays = {'whitener': np.array([0, 1], dtype=np.int8)}
    metadata = dict(profile=dict(name='hf-0.1.1-163', bandwidths=[500], tables={
        'whitener': dict(shape=[2], required=[True, True])}))
    r.export_answer(tmp_path, arrays, metadata, [('audio.wav', 'a-to-b')])
    return r.bind(tmp_path)


def test_peer_free_binding_complete_bytes_and_canonical_json(tmp_path):
    doc, receipt = answer(tmp_path)
    r.recheck(tmp_path, receipt)
    assert receipt['answer_sha256'] == r.digest(doc)
    with (tmp_path / 'audio.wav').open('ab') as stream:
        stream.write(b'changed trailing bytes')
    with pytest.raises(ValueError, match='mismatch'):
        r.recheck(tmp_path, receipt)


@pytest.mark.parametrize('mutate', ['missing', 'npz', 'json'])
def test_peer_free_changed_input_refused(tmp_path, mutate):
    _, receipt = answer(tmp_path)
    if mutate == 'missing':
        (tmp_path / 'answer.npz').unlink()
    elif mutate == 'npz':
        np.savez(tmp_path / 'answer.npz', whitener=np.array([1, 1]))
    else:
        (tmp_path / 'answer.json').write_text('{}')
    with pytest.raises((OSError, ValueError)):
        r.recheck(tmp_path, receipt)


def test_peer_free_pins_exact_set_duplicate_and_malformed(tmp_path):
    answer(tmp_path)
    j, n, a = [tmp_path / name for name in ('answer.json', 'answer.npz', 'audio.wav')]
    pin = f'{a}={r.file_hash(a)}'
    good = (j, n, [a], r.file_hash(j), r.file_hash(n))
    assert r.external_pins(*good, [pin])['audio'][str(a)] == r.file_hash(a)
    for pins in ([], [pin, pin], [f'{a}=x'], [f'{a}=not-a-pin']):
        with pytest.raises(ValueError):
            r.external_pins(*good, pins)


def test_peer_free_missing_pins_never_start_workers(tmp_path, monkeypatch):
    answer(tmp_path)
    monkeypatch.setattr(r, 'run_process', lambda *a, **k: pytest.fail('worker started'))
    out = tmp_path / 'run'
    assert r.main(['--out', str(out), '--answer-json', str(tmp_path / 'answer.json'),
                   '--answer-npz', str(tmp_path / 'answer.npz'), '--audio', str(tmp_path / 'audio.wav')]) == 2
    assert not out.exists()


def test_peer_free_worker_only_audio_geometry_and_model_coverage(tmp_path, monkeypatch):
    answer(tmp_path)
    def worker(command, directory, **kwargs):
        files = {p.name for p in Path(directory).iterdir()}
        assert files == {'audio-000.wav', 'inputs.json'}
        manifest = json.loads((Path(directory) / 'inputs.json').read_text())
        assert not {'key', 'name', 'seed', 'profile', 'producer', 'answer'} & manifest.keys()
        np.savez(Path(directory) / 'tables.npz', whitener=np.array([0, 1]))
        r.write_json(Path(directory) / 'recovery.json', dict(unresolved={}, assumptions={}))
        return dict(returncode=0, error=None)
    monkeypatch.setattr(r, 'run_process', worker)
    result = r.recover(tmp_path, ['hfmodem'])['cells']['hfmodem']
    assert result['complete_key_pass']
    assert not result['observed_recovery_pass']


def test_peer_free_worker_failure_cannot_pass(tmp_path, monkeypatch):
    answer(tmp_path)
    monkeypatch.setattr(r, 'run_process', lambda *a, **k: dict(returncode=1, error='failed'))
    result = r.recover(tmp_path, ['hfmodem'])['cells']['hfmodem']
    assert not result['complete_key_pass']
    assert result['tables']['whitener']['status'] == 'unresolved'


def test_peer_free_bounded_worker_reaped(tmp_path):
    result = r.run_process([sys.executable, '-c', 'import time; time.sleep(20)'], tmp_path, timeout=.05)
    assert result['error']
    assert not portable.alive(result['pid'])


@pytest.mark.skipif(sys.platform == 'win32', reason='checks POSIX process-group identity; Windows nests jobs')
def test_peer_free_outer_worker_keeps_nested_station_in_owned_group(tmp_path):
    import interop_kit
    from interop_ipc import live_group_members
    script = tmp_path/'nested.py'
    script.write_text('''import os,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from interop_sessions import Pipe
p=Pipe([sys.executable,'-I','-c','import time; time.sleep(60)'], 'endpoint.log')
Path('groups.json').write_text(__import__('json').dumps([os.getpgrp(),os.getpgid(p.process.pid)]))
os._exit(7)
''')
    row = r.run_process([sys.executable, script, interop_kit.INTEROP], tmp_path,
                        env=r.source_environment(), timeout=10)
    assert row['returncode'] == 7 and not row['live_processes']
    assert json.loads((tmp_path/'groups.json').read_text()) == [row['pid'], row['pid']]
    assert not live_group_members(row['pid'])


@pytest.mark.parametrize('phase', ['waiting', 'spawn'])
def test_peer_free_receipt_controller_sigterm_retires_owned_group(tmp_path, phase):
    import time
    from interop_ipc import live_group_members
    worker = tmp_path/'worker.py'
    worker.write_text("import os,time\nfrom pathlib import Path\nPath('pid-worker.tmp').write_text(str(os.getpid()))\nPath('pid-worker.tmp').replace('pid')\nwhile not Path('stop').exists(): time.sleep(.01)\n")
    controller = tmp_path/'controller.py'
    controller.write_text('''import json,os,signal,subprocess,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from interop_receipts import run_process
if sys.argv[3]=='spawn':
    original=subprocess.Popen
    def spawn(*args,**kwargs):
        p=original(*args,**kwargs)
        if args[0][0]==sys.executable:
            Path('pid-controller.tmp').write_text(str(p.pid))
            Path('pid-controller.tmp').replace('pid')
            signal.raise_signal(signal.SIGTERM)
        return p
    subprocess.Popen=spawn
try:
    run_process([sys.executable,sys.argv[2]],Path.cwd())
except KeyboardInterrupt:
    Path('cancelled').touch()
''')
    proc = portable.spawn([sys.executable, str(controller), str(Path(r.__file__).parent), str(worker), phase], cwd=tmp_path)
    pid = None
    try:
        deadline = time.monotonic()+10
        while not (tmp_path/'pid').exists() and time.monotonic()<deadline:
            time.sleep(.01)
        pid = int((tmp_path/'pid').read_text())
        if phase == 'waiting':
            portable.terminate(proc)
        proc.wait(timeout=15)
        assert not live_group_members(pid)
        assert (tmp_path/'cancelled').exists()
    finally:
        (tmp_path/'stop').touch()
        if proc.poll() is None:
            proc.kill(); proc.wait()
        if pid:
            deadline = time.monotonic()+5
            while live_group_members(pid) and time.monotonic()<deadline:
                time.sleep(.01)


@pytest.mark.skipif(sys.platform == 'win32', reason='checks waitid PID reservation; a Windows process handle reserves the PID')
def test_peer_free_group_cleanup_keeps_leader_reserved_until_signalling_finishes(tmp_path, monkeypatch):
    import os
    real_killpg = os.killpg
    checked = []
    def signal_reserved_group(pid, sig):
        try:
            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            pytest.fail('worker was reaped before process-group cleanup; its PID can be reused')
        checked.append(sig)
        return real_killpg(pid, sig)
    monkeypatch.setattr(r.os, 'killpg', signal_reserved_group)
    result = r.run_process([sys.executable, '-c', 'import time; time.sleep(20)'], tmp_path, timeout=.05)
    assert checked and result['returncode'] < 0 and result['live_processes'] == 0
    with pytest.raises(ChildProcessError):
        os.waitid(os.P_PID, result['pid'], os.WEXITED | os.WNOHANG | os.WNOWAIT)


def test_peer_free_cleanup_permission_error_is_recorded_without_losing_worker_result(tmp_path, monkeypatch):
    def denied(pid, sig):
        (tmp_path / 'denied').touch()
        raise PermissionError('injected group signal denial')
    monkeypatch.setattr(portable, 'signal_group', denied)
    # The worker outlives the timeout until cleanup has tried to signal it, however slow the host.
    worker = ("import time; from pathlib import Path; end = time.monotonic() + 30\n"
              "while not Path('denied').exists() and time.monotonic() < end: time.sleep(.01)")
    result = r.run_process([sys.executable, '-c', worker], tmp_path, timeout=.01)
    assert result['returncode'] == 0 and result['live_processes'] == 0
    assert 'signal' in result['error'] and 'denied' in result['error']


def test_peer_free_exited_group_never_receives_a_signal(tmp_path, monkeypatch):
    monkeypatch.setattr(portable, 'signal_group', lambda *args: pytest.fail('signalled an already-exited group'))
    result = r.run_process([sys.executable, '-c', 'pass'], tmp_path)
    assert result['returncode'] == 0 and result['error'] is None and result['live_processes'] == 0


def test_peer_free_stubborn_descendant_is_killed_before_leader_is_reaped(tmp_path):
    child = ("import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); "
             "signal.signal(getattr(signal,'SIGBREAK',signal.SIGTERM),signal.SIG_IGN); open('ready','w').write('ready'); time.sleep(30)")
    parent = (f"import subprocess,sys,time; from pathlib import Path; subprocess.Popen([sys.executable,'-c',{child!r}]); "
              "exec(\"while not Path('ready').exists(): time.sleep(.01)\")")
    result = r.run_process([sys.executable, '-c', parent], tmp_path)
    assert result['returncode'] == 0 and result['live_processes'] == 0
    assert result['error'] == 'worker left a live process group'


def test_peer_free_binding_change_during_worker_overrides_agreement(tmp_path, monkeypatch):
    answer(tmp_path)
    def worker(command, directory, **kwargs):
        np.savez(Path(directory) / 'tables.npz', whitener=np.array([0, 1]))
        r.write_json(Path(directory) / 'recovery.json', dict(unresolved={}))
        (tmp_path / 'audio.wav').write_bytes(b'changed')
        return dict(returncode=0, error=None)
    monkeypatch.setattr(r, 'run_process', worker)
    with pytest.raises(ValueError, match='mismatch'):
        r.recover(tmp_path, ['hfmodem'])
    report = json.loads((tmp_path/'result.json').read_text())
    assert not report['receipt']['binding_ok']
    assert not report['cells']['hfmodem']['complete_key_pass']
    assert report['cells']['hfmodem']['tables']['whitener']['status']=='unresolved'


@pytest.mark.parametrize('change', ['omit','mask','shape','dtype','npz-path'])
def test_peer_free_external_profile_cannot_shrink_or_retype(tmp_path, change):
    answer(tmp_path)
    path=tmp_path/'answer.json'
    doc=json.loads(path.read_text())
    if change=='omit': doc['profile']['tables']={}
    elif change=='mask': doc['profile']['tables']['whitener']['required']=[True,False]
    elif change=='shape': doc['profile']['tables']['whitener']['shape']=[1]
    elif change=='dtype': doc['arrays']['whitener']['dtype']='<f8'
    else: doc['npz']['path']='answer.json'
    r.write_json(path,doc)
    with pytest.raises(ValueError): r.bind(tmp_path)


def test_peer_free_inline_input_evidence_survives_external_transfer(tmp_path):
    doc, _ = answer(tmp_path)
    inputs = {'frames.json':[{'bw':500,'body':[1,2,3]}]}
    doc['inputs'] = inputs
    r.write_json(tmp_path/'frames.json', inputs['frames.json'])
    doc['input_hashes'] = {'frames.json':r.file_hash(tmp_path/'frames.json')}
    r.write_json(tmp_path/'answer.json',doc)
    _, receipt = r.bind(tmp_path)
    assert 'frames.json' in receipt['files']
    (tmp_path/'frames.json').unlink()
    with pytest.raises(OSError): r.recheck(tmp_path,receipt)
    # A separately admitted external answer can carry the entire input inline.
    _, external = r.bind(tmp_path, supplied={'explicit':True})
    r.recheck(tmp_path,external)
    doc['inputs']['frames.json'][0]['body'] = [2]
    r.write_json(tmp_path/'answer.json',doc)
    with pytest.raises(ValueError,match='inline input'): r.bind(tmp_path)


def test_peer_free_external_originals_remain_pinned_after_copy(tmp_path):
    import shutil
    original=tmp_path/'original'; original.mkdir()
    answer(original)
    j,n,a=[original/name for name in ('answer.json','answer.npz','audio.wav')]
    supplied=r.external_pins(j,n,[a],r.file_hash(j),r.file_hash(n),[f'{a}={r.file_hash(a)}'])
    snapshot=tmp_path/'snapshot'; snapshot.mkdir()
    for source in (j,n,a): shutil.copyfile(source,snapshot/source.name)
    _,receipt=r.bind(snapshot,supplied)
    r.recheck(snapshot,receipt)
    a.write_bytes(b'changed original')
    with pytest.raises(ValueError,match='mismatch'): r.recheck(snapshot,receipt)


def test_peer_free_selected_export_evidence_remains_bound(tmp_path):
    from receipt_producers import snapshot_selection
    doc, _ = answer(tmp_path)
    doc['selected_exports'] = snapshot_selection(tmp_path, {'whitener': np.array([0, 1])})
    r.write_json(tmp_path/'answer.json', doc)
    _, receipt = r.bind(tmp_path)
    assert 'selected.npz' in receipt['files']
    np.savez(tmp_path/'selected.npz', whitener=np.array([1, 0]))
    with pytest.raises(ValueError, match='mismatch'): r.recheck(tmp_path, receipt)
