# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""A failed or retired worker must not leave its owned child running."""
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ardop.ipc import Process
from check_signals import sigterm_main_thread
from interop_checks import send_sigterm


@pytest.fixture
def synthetic_capabilities(tmp_path, monkeypatch):
    import json
    import platform
    from ardop import pair
    # These workers exercise ownership and publication without native kits.
    (tmp_path/'capabilities.json').write_text(json.dumps(dict(kits=dict(
        ardopcf=dict(targets=[f'{sys.platform}-{platform.machine()}'])))))
    monkeypatch.setattr(pair, 'HERE', tmp_path)


def test_peer_free_ardop_pair_gates_nonzero_shutdown(tmp_path, monkeypatch, synthetic_capabilities):
    from contextlib import ExitStack
    from types import SimpleNamespace
    from ardop import pair
    from ardop.contracts import matrix
    class Completed:
        def __init__(self, row, records, directory):
            self.resources = ExitStack()
            p = Process([sys.executable, '-I', '-c', 'import sys; sys.stdin.buffer.read(); sys.exit(7)'], directory/'worker.log')
            self.resources.callback(p.close)
            self.ends = dict(A=SimpleNamespace(process=p, evidence=lambda: dict(cleanup=p.cleanup_result)))
            self.measurements=[]; self.coverage=[]; self.at=0; self.phase='close'
        def execute(self): return 'complete'
    monkeypatch.setattr(pair, 'Pair', Completed)
    row = matrix(kits=('ardopcf',), bandwidths=(200,), callers=('A',))[0]
    value = pair.run_cell(row, tmp_path/'cell', records=dict(A={}, B={}))
    assert value['status'] == 'harness-error'
    assert value['endpoints']['A']['cleanup']['returncode'] == 7

def test_peer_free_owned_process_group_cleanup(tmp_path):
    script='''import json,struct,subprocess,sys,time
child=subprocess.Popen([sys.executable,'-I','-c','import time; time.sleep(30)'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
sys.stdin.readline()
blob=json.dumps(dict(barrier_complete=True,child=child.pid)).encode()
sys.stdout.buffer.write(struct.pack('<I',len(blob))+blob);sys.stdout.buffer.flush()
time.sleep(30)
'''
    p=Process([sys.executable,'-I','-c',script],tmp_path/'worker.log')
    child=None
    try:
        reply,_=p.request({'op':'probe'});child=reply['child'];p.close()
        end=time.monotonic()+2
        while time.monotonic()<end:
            state=subprocess.run(['ps','-p',str(child),'-o','state='],capture_output=True,text=True).stdout.strip()
            if not state or state.startswith('Z'):break
            time.sleep(.01)
        assert not state or state.startswith('Z')
        assert p.p.poll() is not None
    finally:
        p.close()

def test_peer_free_cancellation_retains_outcome_and_cleanup(tmp_path,monkeypatch,synthetic_capabilities):
    from contextlib import ExitStack
    import json
    from ardop import pair
    from ardop.contracts import matrix
    closed=[]
    class Interrupted:
        def __init__(self,*args):
            self.resources=ExitStack();self.resources.callback(lambda:closed.append(True))
            self.ends={};self.measurements=[];self.coverage=[];self.at=0;self.phase='setup'
        def execute(self):raise KeyboardInterrupt
    monkeypatch.setattr(pair,'Pair',Interrupted)
    row=matrix(kits=('ardopcf',),bandwidths=(200,),callers=('A',))[0]
    try:pair.run_cell(row,tmp_path/'cell',records={'A':{},'B':{}})
    except KeyboardInterrupt:pass
    assert closed==[True]
    value=json.loads((tmp_path/'cell/result.json').read_text())
    assert value['cancelled'] and value['failure_class']=='harness'
    assert value['cleanup']=='owned process groups retired'


@pytest.mark.parametrize('when', ['cleanup', 'evidence', 'publication'])
def test_peer_free_pair_sigterm_finalization_publishes_and_restores_handler(tmp_path, monkeypatch, when, send_sigterm, synthetic_capabilities):
    from contextlib import ExitStack
    import json
    from types import SimpleNamespace
    from ardop import pair
    from ardop.contracts import matrix
    closed = []
    sent = False
    def terminate():
        nonlocal sent
        if not sent:
            sent = True
            send_sigterm()
    class Completed:
        def __init__(self, row, records, directory):
            self.resources = ExitStack()
            def close():
                if when == 'cleanup': terminate()
                closed.append(True)
            self.resources.callback(close)
            def evidence():
                if when == 'evidence': terminate()
                return dict(cleanup='ok')
            self.ends = dict(A=SimpleNamespace(process=SimpleNamespace(p=SimpleNamespace(returncode=0)), evidence=evidence))
            self.measurements=[]; self.coverage=[]; self.at=0; self.phase='close'
        def execute(self): return 'complete'
    monkeypatch.setattr(pair, 'Pair', Completed)
    write = Path.write_text
    def publish(path, *args, **kwargs):
        if when == 'publication' and path.name == 'result.json': terminate()
        return write(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', publish)
    previous = signal.getsignal(signal.SIGTERM)
    row = matrix(kits=('ardopcf',), bandwidths=(200,), callers=('A',))[0]
    value = pair.run_cell(row, tmp_path/'cell', records=dict(A={}, B={}))
    assert sent and closed == [True]
    assert value['status'] == 'pass' and value['cancelled'] and value['cancelled_during_finalization']
    assert value == json.loads((tmp_path/'cell/result.json').read_text())
    assert signal.getsignal(signal.SIGTERM) == previous


def test_peer_free_pair_publication_failure_restores_handler(tmp_path, monkeypatch):
    from ardop import pair
    from ardop.contracts import matrix
    write = Path.write_text
    def fail(path, *args, **kwargs):
        if path.name == 'result.json': raise OSError('injected publication failure')
        return write(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', fail)
    previous = signal.getsignal(signal.SIGTERM)
    row = matrix(kits=('ardopcf',), bandwidths=(200,), callers=('A',), surface='tcp-host')[0]
    with pytest.raises(OSError, match='injected publication failure'):
        pair.run_cell(row, tmp_path/'cell')
    assert signal.getsignal(signal.SIGTERM) == previous


def test_peer_free_pair_retains_cleanup_after_ipc_closed_worker(tmp_path, monkeypatch, synthetic_capabilities):
    from contextlib import ExitStack
    from ardop import pair
    from ardop.contracts import matrix
    import ardop.ipc as ipc
    retire = ipc.retire_process
    def failed(*args, **kwargs):
        return dict(retire(*args, **kwargs), error='injected retirement failure')
    monkeypatch.setattr(ipc, 'retire_process', failed)
    class FailedPair:
        def __init__(self, row, records, directory):
            self.resources = ExitStack()
            self.process = Process([sys.executable, '-I', '-c', 'import sys; sys.stdin.buffer.read()'], directory/'worker.log', timeout=.05)
            self.resources.callback(self.process.close)
            self.ends = {}; self.measurements = []; self.coverage = []; self.at = 0; self.phase = 'setup'
        def execute(self):
            self.process.request(dict(op='probe'))
    monkeypatch.setattr(pair, 'Pair', FailedPair)
    row = matrix(kits=('ardopcf',), bandwidths=(200,), callers=('A',))[0]
    value = pair.run_cell(row, tmp_path/'cell', records={'A':{}, 'B':{}})
    assert value['cleanup'] == 'cleanup failed: injected retirement failure'
    assert 'TimeoutError: IPC read stall' in value['prior_outcome']['reason']


def test_peer_free_no_group_operations_after_reap(tmp_path,monkeypatch):
    import interop_ipc as ipc
    p=Process([sys.executable,'-I','-c','import time; time.sleep(60)'],tmp_path/'worker.log')
    reap=ipc.reap_worker; killpg=ipc.os.killpg; reaped=[]
    def wait(*args,**kwargs):
        result=reap(*args,**kwargs); reaped.append(True); return result
    def signal_reserved(pid,sig):
        assert not reaped, 'group operation after reap'
        return killpg(pid,sig)
    monkeypatch.setattr(ipc,'reap_worker',wait); monkeypatch.setattr(ipc.os,'killpg',signal_reserved)
    try:p.close()
    finally:
        if p.p.poll() is None:p.p.kill();p.p.wait()
    assert reaped
    if hasattr(os,'wait4'):assert p.p._cpu_usage.ru_utime+p.p._cpu_usage.ru_stime>0


@pytest.mark.parametrize('own_group',[True,False])
def test_peer_free_exited_worker_permission_race_is_verified_before_reap(tmp_path,monkeypatch,own_group):
    import interop_ipc as ipc
    process=subprocess.Popen([sys.executable,'-I','-c','import time; time.sleep(60)'],start_new_session=own_group)
    kill=os.kill
    def exited_before_signal(pid,sig):
        kill(pid,sig)
        assert ipc.wait_unreaped(pid,2)
        raise PermissionError('group exited before signal')
    monkeypatch.setattr(ipc.os,'killpg' if own_group else 'kill',exited_before_signal)
    try:
        record=ipc.retire_process(process,own_group=own_group)
        assert record==dict(error=None,live_processes=0)
        assert process.returncode is not None
    finally:
        if process.poll() is None:kill(process.pid,signal.SIGKILL);process.wait()


def test_peer_free_owned_worker_gets_bounded_eof_grace(tmp_path):
    marker=tmp_path/'flushed'
    script='''import json,struct,sys,time
from pathlib import Path
sys.stdin.readline()
b=json.dumps(dict(barrier_complete=True)).encode()
sys.stdout.buffer.write(struct.pack('<I',len(b))+b);sys.stdout.buffer.flush()
sys.stdin.buffer.read()
time.sleep(.05)
Path(sys.argv[1]).write_text('flushed')
'''
    process=Process([sys.executable,'-I','-c',script,str(marker)],tmp_path/'worker.log')
    try:
        process.request({'op':'probe'});process.close()
        assert process.p.returncode==0 and marker.read_text()=='flushed'
    finally:process.close()


@pytest.mark.parametrize('kind',['sweep','ardop'])
def test_peer_free_cancellation_cannot_interrupt_spawn_ownership(tmp_path,monkeypatch,kind):
    import sweep_runner as runner
    from sweep_checks import plan
    from interop_sweep import expand
    from interop_ipc import retire_process
    original=subprocess.Popen; launched=[]
    def spawn(argv,*args,**kwargs):
        process=original(argv,*args,**kwargs)
        if str(argv[0])==sys.executable:
            launched.append(process)
            sigterm_main_thread()
        return process
    monkeypatch.setattr(subprocess,'Popen',spawn)
    try:
        with runner.cancellation():
            with pytest.raises(KeyboardInterrupt):
                argv=[sys.executable,'-I','-c','import time; time.sleep(60)']
                if kind=='sweep':
                    runner.ProcessEndpoint(dict(worker=dict(kind='staged-pipe',argv=argv)),expand(plan())['cells'][0],'A',tmp_path,lambda _:None)
                else:Process(argv,tmp_path/'worker.log')
        assert launched and all(p.returncode is not None and p.stdin.closed and p.stdout.closed for p in launched)
    finally:
        for process in launched:
            if process.returncode is None:retire_process(process)
            process.stdin.close();process.stdout.close()


def test_peer_free_spawned_worker_does_not_inherit_deferred_termination(tmp_path):
    from interop_ipc import defer_termination
    script='''import json,signal,struct,sys
sys.stdin.readline()
b=json.dumps(dict(barrier_complete=True,blocked=signal.SIGTERM in signal.pthread_sigmask(signal.SIG_BLOCK,set()))).encode()
sys.stdout.buffer.write(struct.pack('<I',len(b))+b);sys.stdout.buffer.flush()
sys.stdin.buffer.read()
'''
    with defer_termination():
        process=Process([sys.executable,'-I','-c',script],tmp_path/'worker.log')
        try:
            reply,_=process.request({'op':'probe'})
            assert not reply['blocked']
        finally:process.close()


def test_peer_free_signal_deferral_restores_mask_if_entry_is_interrupted(monkeypatch):
    from interop_ipc import defer_termination
    original=signal.pthread_sigmask
    before=original(signal.SIG_BLOCK,set())
    def interrupted(how,mask):
        previous=original(how,mask)
        if how==signal.SIG_BLOCK and signal.SIGTERM in mask:raise KeyboardInterrupt
        return previous
    monkeypatch.setattr(signal,'pthread_sigmask',interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            with defer_termination():pass
        assert original(signal.SIG_BLOCK,set())==before
    finally:original(signal.SIG_SETMASK,before)


@pytest.mark.parametrize('fail', [False, True])
def test_peer_free_signal_deferral_replays_after_outermost_exit(send_sigterm, fail):
    from contextlib import nullcontext
    import threading
    from interop_ipc import defer_termination
    events = []
    before = signal.getsignal(signal.SIGTERM)
    interrupt = signal.getsignal(signal.SIGINT)
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, set())

    def previous(signum, frame):
        assert threading.current_thread() is threading.main_thread()
        events.append('signal')

    signal.signal(signal.SIGTERM, previous)
    try:
        with pytest.raises(ValueError) if fail else nullcontext():
            with defer_termination():
                try:
                    with defer_termination():
                        send_sigterm()
                        events.append('inner')
                        if fail:
                            raise ValueError('injected finalization failure')
                finally:
                    events.append('outer')
                    assert events == ['inner', 'outer']
        assert events == ['inner', 'outer', 'signal']
        assert signal.getsignal(signal.SIGTERM) is previous
        assert signal.getsignal(signal.SIGINT) is interrupt
        assert signal.pthread_sigmask(signal.SIG_BLOCK, set()) == mask
    finally:
        signal.signal(signal.SIGTERM, before)
        signal.pthread_sigmask(signal.SIG_SETMASK, mask)


def test_peer_free_signal_deferral_new_threads_inherit_blocked_mask():
    import threading
    from interop_ipc import defer_termination
    masks = []
    with defer_termination():
        thread = threading.Thread(target=lambda: masks.append(signal.pthread_sigmask(signal.SIG_BLOCK, set())))
        thread.start()
        thread.join(2)
        assert not thread.is_alive()
    assert {signal.SIGTERM, signal.SIGINT} <= masks[0]


@pytest.mark.parametrize('policy', ['default', 'custom'])
def test_peer_free_signal_deferral_terminates_after_publication(tmp_path, policy):
    script = '''import select,signal,socket,sys,threading
from pathlib import Path
from interop_ipc import defer_termination
if sys.argv[2] == 'custom':
    signal.signal(signal.SIGTERM, lambda *args: sys.exit(73))
ready,stop=threading.Event(),threading.Event()
def background():
    signal.pthread_sigmask(signal.SIG_UNBLOCK,{signal.SIGTERM})
    ready.set()
    stop.wait()
thread=threading.Thread(target=background,daemon=True)
thread.start()
assert ready.wait(2)
taken,wakeup=socket.socketpair()
wakeup.setblocking(False)
signal.set_wakeup_fd(wakeup.fileno())
with defer_termination():
    with defer_termination():
        signal.pthread_kill(thread.ident,signal.SIGTERM)
        assert select.select([taken],[],[],30)[0]
    Path(sys.argv[1]).write_text('published')
raise AssertionError('termination was lost')
'''
    marker = tmp_path/'result'
    process = subprocess.run([sys.executable, '-c', script, str(marker), policy],
                             capture_output=True, text=True, timeout=60,
                             cwd=Path(__file__).resolve().parents[1])
    assert marker.read_text() == 'published'
    assert process.returncode == (-signal.SIGTERM if policy == 'default' else 73), process.stderr


@pytest.mark.parametrize('kind',['sweep','pair'])
def test_peer_free_cancellation_cannot_interrupt_cleanup_registration(tmp_path,monkeypatch,kind):
    from types import SimpleNamespace
    import sweep_runner as runner
    import ardop.pair as pair
    from interop_sweep import expand
    from sweep_checks import plan
    seen=[]
    argv=[sys.executable,'-I','-c','import time; time.sleep(60)']
    try:
        if kind=='sweep':
            original=runner.ProcessEndpoint
            class Interrupted(original):
                def __init__(self,*args,**kwargs):
                    super().__init__(*args,**kwargs);seen.append(self)
                    sigterm_main_thread()
            monkeypatch.setattr(runner,'ProcessEndpoint',Interrupted)
            monkeypatch.setattr(runner,'revalidate',lambda cell:None)
            cell=expand(plan())['cells'][0];cell['protocol']='vara'
            worker=dict(cell['resolved']['endpoints'][0],worker=dict(kind='staged-pipe',clock_contract='staged-sample/1',argv=argv))
            cell['resolved']['endpoints']=[worker,worker]
            with runner.cancellation():row=runner.execute(cell,tmp_path,'fixture-validation')
            assert row['infrastructure_status']=='cancelled'
            assert all(endpoint.process.returncode is not None for endpoint in seen)
        else:
            original=pair.Endpoint
            class Interrupted(original):
                def __init__(self,*args,**kwargs):
                    super().__init__(*args,**kwargs);seen.append(self)
                    sigterm_main_thread()
            monkeypatch.setattr(pair,'Endpoint',Interrupted)
            with runner.cancellation():
                with pytest.raises(KeyboardInterrupt):pair.Pair({},dict(A=dict(launch=argv),B=dict(launch=argv)),tmp_path)
            assert all(endpoint.process.p.returncode is not None for endpoint in seen)
    finally:
        for endpoint in seen:
            (endpoint.close if kind=='sweep' else endpoint.process.close)()
