# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free selftests of the shared air, cases and paths; every kit's selftest runs them."""
import os
from pathlib import Path

import numpy as np
import pytest

from check_signals import blocked, sigterm_main_thread
import interop_kit as k
import interop_sessions as s

posix_shell = pytest.mark.skipif(os.name == 'nt', reason='check.sh is the POSIX entry; Windows runs the hfinterop command')


@pytest.fixture(params=['main-thread', 'process-with-background-thread', 'background-thread'])
def send_sigterm(request):
    """Deliver SIGTERM even when the main thread has it blocked."""
    import os, select, signal, socket, threading
    if request.param == 'main-thread':
        yield sigterm_main_thread
        return
    if not hasattr(signal, 'pthread_sigmask'):
        pytest.skip('Windows has no thread signal masks; its handlers run only in the main thread')
    ready, stop = threading.Event(), threading.Event()

    def background():
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
        ready.set()
        stop.wait()

    thread = threading.Thread(target=background, daemon=True)
    thread.start()
    taken, wakeup = socket.socketpair()
    taken.setblocking(False)
    wakeup.setblocking(False)

    def send():
        # Blocking only the main thread cannot defer the Python handler
        # scheduled by delivery to this existing unmasked thread.
        while select.select([taken], [], [], 0)[0]:
            taken.recv(64)
        if request.param == 'process-with-background-thread':
            os.kill(os.getpid(), signal.SIGTERM)
        else:
            signal.pthread_kill(thread.ident, signal.SIGTERM)
        # Once a C handler has taken it, the main thread runs the Python
        # handler at its next bytecode boundary, as the caller expects.
        while True:
            assert select.select([taken], [], [], 30)[0], 'SIGTERM was never taken'
            if signal.SIGTERM in taken.recv(64):
                return

    previous = signal.set_wakeup_fd(wakeup.fileno(), warn_on_full_buffer=False)
    try:
        assert ready.wait(2)
        yield send
    finally:
        signal.set_wakeup_fd(previous)
        taken.close()
        wakeup.close()
        stop.set()
        thread.join(2)
        assert not thread.is_alive()


def test_peer_free_one_shot_worker_requires_verified_retirement(tmp_path):
    import sys
    from interop_ipc import run_command
    child = ('import signal,time; from pathlib import Path; '
             'signal.signal(signal.SIGTERM,signal.SIG_IGN); '
             'signal.signal(getattr(signal,"SIGBREAK",signal.SIGTERM),signal.SIG_IGN); '
             f'Path({str(tmp_path/"ready")!r}).touch(); time.sleep(60)')
    script = ('import subprocess,sys,time; from pathlib import Path; '
              f'subprocess.Popen([sys.executable,"-I","-c",{child!r}]); '
              f'\nwhile not Path({str(tmp_path/"ready")!r}).exists(): time.sleep(.01)\n'
              'print("complete")')
    with pytest.raises(RuntimeError, match='cleanup failed'):
        run_command([sys.executable, '-I', '-c', script], capture_output=True, text=True)


def test_peer_free_one_shot_captures_output_and_checks_exit():
    import subprocess, sys
    from interop_ipc import run_command
    row = run_command([sys.executable, '-I', '-c', 'import sys; print("out"); print("err",file=sys.stderr)'],
                      check=True, capture_output=True, text=True)
    assert row.stdout == 'out\n' and row.stderr == 'err\n'
    assert row.returncode == 0 and not row.cleanup['live_processes']
    with pytest.raises(subprocess.CalledProcessError) as raised:
        run_command([sys.executable, '-I', '-c', 'raise SystemExit(7)'], check=True)
    assert raised.value.returncode == 7


@pytest.mark.parametrize('interface', ['native', 'host'])
def test_peer_free_public_pair_controller_sigterm_finalizes_and_retires(tmp_path, interface):
    import json, sys, time
    import portable
    from interop_ipc import retire_process, wait_unreaped, live_group_members
    worker = tmp_path/'station.py'
    worker.write_text(f'''#!{sys.executable}
import os,sys,time
import os
from pathlib import Path
root=Path({str(tmp_path)!r})
call=sys.argv[3]
temporary=root/(call+'.tmp'); temporary.write_text(str(os.getpid())); temporary.replace(root/(call+'.pid'))
if sys.stdin.buffer.readline():
    (root/'busy').touch()
    deadline=time.monotonic()+60
    while not (root/'stop').exists() and time.monotonic()<deadline: time.sleep(.01)
''')
    worker.chmod(0o755)
    controller = tmp_path/'controller.py'
    controller.write_text('''import sys
import os
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,sys.argv[1])
import interop_sessions as s, interop_pair as pair
pair.load_kit=lambda _:SimpleNamespace(PROBE=sys.argv[2])
if sys.argv[4]=='native':
    _,station=pair.xara('xaranext')
else:
    kit=SimpleNamespace(station_argv=lambda bw,call,registered:[sys.argv[2],'station',str(bw),call])
    station=s.peer_station('Host','host',kit)
args=SimpleNamespace(out=Path(sys.argv[3]), registered=False,compression='OFF',bytes=64,
    call_a='N0CALL',call_b='N1CALL',dial=None,idle=0,application_gap=0,record_audio=False)
row=s.run_case(args,500,'a',station,station)
raise SystemExit(int(not row['ok']))
''')
    with (tmp_path/'controller.log').open('wb') as log:
        process = portable.spawn([sys.executable, controller, k.INTEROP, worker, tmp_path/'run', interface],
                                 stdout=log, stderr=log)
        try:
            end=time.monotonic()+10
            while not (tmp_path/'busy').exists() and time.monotonic()<end: time.sleep(.02)
            assert (tmp_path/'busy').exists()
            portable.terminate(process)  # Controller only; endpoints own separate groups.
            assert wait_unreaped(process.pid, 10)
            retire_process(process)
            rows=list((tmp_path/'run').glob('*/result.json'))
            assert len(rows)==1
            row=json.loads(rows[0].read_text())
            assert process.returncode == 1 and not row['ok'] and row['outcome'] != 'pass'
            assert row['cancelled']
            assert len(row['workers'])==(2 if interface=='native' else 0)
            assert all(w['returncode'] is not None and not w['live_processes'] for w in row['workers'].values())
            assert all(not live_group_members(int(path.read_text())) for path in tmp_path.glob('*.pid'))
        finally:
            (tmp_path/'stop').touch()
            retire_process(process)


def session_fixture(tmp_path, *, exitcode=0, report=None, caller='a'):
    """Real owned workers with synthetic audio/application behavior."""
    import sys
    from types import SimpleNamespace
    from interop_pair import Xara
    peers = []
    class Peer(Xara):
        def __init__(self, args, bw, trace, call, remote, log):
            s.Pipe.__init__(self, [sys.executable, '-I', '-c',
                ('import sys,time; sys.stdin.buffer.read(); time.sleep(60)' if exitcode is None else
                 f'import sys; sys.stdin.buffer.read(); sys.exit({exitcode})')], log)
            self.trace = trace
            peers.append(self)
        def exchange(self, heard, now):
            return np.zeros(s.BLOCK)
        def command(self, line):
            if line == 'CONNECT':
                event = report or ('CONNECTED N0CALL N1CALL 500' if caller == 'a' else 'CONNECTED N1CALL N0CALL 500')
                for peer in peers: peer.event(event)
            elif line.startswith('SEND '):
                peers[1-peers.index(self)].got.extend(bytes.fromhex(line[5:]))
            elif line == 'DISCONNECT':
                for peer in peers: peer.event('DISCONNECTED')
    def opened(args, bw, trace, call, remote, log, resources):
        peer = Peer(args, bw, trace, call, remote, log)
        resources.callback(peer.close)
        return peer
    args = SimpleNamespace(out=tmp_path, registered=False, compression='OFF', bytes=64,
        call_a='N0CALL', call_b='N1CALL', dial=None, idle=0, application_gap=0, record_audio=False)
    return args, s.Station('A', 'a', opened), s.Station('B', 'b', opened), peers


def test_peer_free_pair_command_publishes_success(tmp_path, monkeypatch):
    import json
    import interop_pair as pair
    _, a, b, _ = session_fixture(tmp_path)
    stations = dict(xaranext=s.Station(a.name, 'xaranext', a.open),
                    xara=s.Station(b.name, 'xara', b.open))
    monkeypatch.setattr(pair, 'station', lambda label: (None, stations[label]))
    monkeypatch.setattr(s, 'start', lambda args, kits: setattr(args, 'provenance', {}))
    assert pair.main(['pair', '--a', 'xaranext', '--b', 'xara', '--bw', '500',
                      '--caller', 'xaranext', '--out', str(tmp_path)]) == 0
    report = json.loads((tmp_path / 'result.json').read_text())
    assert report['complete'] and report['ok'] and len(report['cases']) == 1
    assert report['cases'][0]['outcome'] == 'pass'


@pytest.mark.parametrize('caller', ['a', 'b'])
@pytest.mark.parametrize('report', [
    'CONNECTED WRONG OTHER 5000', 'CONNECTED N0CALL N1CALL 5000',
    'CONNECTED N0CALL N1CALL', 'CONNECTED N0CALL N1CALL 500 extra',
    'Host(Connected { peer: "N1CALL" })', 'CONNECTED',
])
def test_peer_free_shared_pair_rejects_wrong_connection(tmp_path, caller, report):
    args, a, b, _ = session_fixture(tmp_path, report=report, caller=caller)
    row = s.run_case(args, 500, caller, a, b)
    assert not row['ok'] and row['outcome'] != 'pass', row


@pytest.mark.parametrize('caller', ['a', 'b'])
@pytest.mark.parametrize('native', [True, False])
def test_peer_free_shared_pair_keeps_exact_connection(tmp_path, caller, native):
    calling, answering = ('N0CALL', 'N1CALL') if caller == 'a' else ('N1CALL', 'N0CALL')
    report = (f'Host(Connected {{ caller: "{calling}", answerer: "{answering}", vias: [], bw: Hf(Hz500) }})'
              if native else f'CONNECTED {calling} {answering} 500')
    args, a, b, _ = session_fixture(tmp_path, report=report, caller=caller)
    row = s.run_case(args, 500, caller, a, b)
    assert row['ok'], row
    assert row['connection']['a']['reports'] == [dict(caller=calling, answerer=answering, bandwidth_hz=500)]


@pytest.mark.parametrize('exitcode', [0, 7])
def test_peer_free_sessions_gate_worker_exit(tmp_path, exitcode):
    args, a, b, peers = session_fixture(tmp_path, exitcode=exitcode)
    row = s.run_case(args, 500, 'a', a, b)
    assert row['ok'] == (exitcode == 0), row
    assert (row['outcome'] == 'pass') == row['ok']
    assert row['workers']['a']['returncode'] == exitcode
    assert all(p.process.returncode == exitcode for p in peers)


@pytest.mark.parametrize('when', ['cleanup', 'publication'])
@pytest.mark.parametrize('cases', [1, 2])
def test_peer_free_session_cleanup_sigterm_publishes_and_aggregates(tmp_path, monkeypatch, when, cases):
    import json
    import interop_ipc as ipc
    args, a, b, peers = session_fixture(tmp_path)
    args.bw, args.caller, args.keep_going, args.provenance = [500], ['a', 'b'][:cases], True, {}
    sent = False
    def terminate():
        nonlocal sent
        if not sent:
            sent = True
            sigterm_main_thread()
    original_wait = ipc.wait_unreaped
    def wait(pid, timeout):
        if timeout == .5 and when == 'cleanup': terminate()
        return original_wait(pid, timeout)
    monkeypatch.setattr(ipc, 'wait_unreaped', wait)
    original_evidence = s.worker_evidence
    def evidence(endpoint):
        if when == 'publication': terminate()
        return original_evidence(endpoint)
    monkeypatch.setattr(s, 'worker_evidence', evidence)
    assert not s.session_cases(args, 'pair', a, b)
    result = json.loads((tmp_path / 'result.json').read_text())
    row = result['cases'][0]
    assert sent and result['complete'] == (cases == 1)
    assert result['cancelled'] and not result['ok'] and len(result['cases']) == 1
    assert row['ok'] and row['outcome'] == 'pass' and row['cancelled_during_finalization']
    assert json.loads(next(tmp_path.glob('bw*/result.json')).read_text()) == row
    assert len(row['workers']) == 2
    assert all(w['returncode'] == 0 and w['cleanup_status'] == 'ok' and not w['live_processes']
               for w in row['workers'].values())
    assert all(p.process.returncode == 0 and not ipc.live_group_members(p.process.pid) for p in peers)


def test_peer_free_pipe_retires_descendants_and_retains_failure(tmp_path):
    import sys
    from interop_ipc import live_group_members
    ready = tmp_path/'ready'
    script = ('import subprocess,sys; '
        'subprocess.Popen([sys.executable,"-I","-c","import pathlib,signal,time; '
        'signal.signal(signal.SIGTERM,signal.SIG_IGN); '
        'signal.signal(getattr(signal,\'SIGBREAK\',signal.SIGTERM),signal.SIG_IGN); '
        f'pathlib.Path({ready.as_posix()!r}).touch(); time.sleep(60)"], stdin=subprocess.DEVNULL); '
        'sys.stdin.buffer.read()')
    peer = s.Pipe([sys.executable, '-I', '-c', script], tmp_path/'worker.log')
    # The descendant must be ignoring SIGTERM before the leader's input closes. It
    # leaves stdin alone: Windows stalls its startup while the leader reads that pipe.
    import time
    deadline = time.monotonic()+5
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(.02)
    peer.close()
    first = peer.cleanup_result.copy()
    peer.close()
    assert peer.cleanup_status == 'failed' and first == peer.cleanup_result
    assert not live_group_members(peer.process.pid)


def test_peer_free_host_commands_gate_worker_exit(tmp_path):
    args, a, b, _ = session_fixture(tmp_path, exitcode=7)
    row = s.host_case(args, 500, (a, b))
    assert all(command['agree'] for command in row['commands'])
    assert not row['ok'] and all(w['returncode'] == 7 for w in row['workers'].values())


@pytest.mark.parametrize('when', ['cleanup', 'evidence', 'publication', 'summary'])
def test_peer_free_host_sigterm_finalization_publishes(tmp_path, monkeypatch, when, send_sigterm):
    import json, signal
    import interop_ipc as ipc
    args, a, b, peers = session_fixture(tmp_path)
    sent = False
    def terminate():
        nonlocal sent
        if not sent:
            sent = True
            send_sigterm()
    original_wait, original_evidence = ipc.wait_unreaped, s.worker_evidence
    original_write = Path.write_text
    def wait(pid, timeout):
        if when == 'cleanup' and timeout == .5: terminate()
        return original_wait(pid, timeout)
    def evidence(endpoint):
        if when == 'evidence': terminate()
        return original_evidence(endpoint)
    def write(path, value, *args, **kwargs):
        if when == 'publication' and path.name in ('result.json', 'result.tmp'): terminate()
        if when == 'summary' and path.name == 'summary.txt': terminate()
        return original_write(path, value, *args, **kwargs)
    monkeypatch.setattr(ipc, 'wait_unreaped', wait)
    monkeypatch.setattr(s, 'worker_evidence', evidence)
    monkeypatch.setattr(Path, 'write_text', write)
    previous = signal.getsignal(signal.SIGTERM)
    try:
        row = s.host_case(args, 500, (a, b))
    except KeyboardInterrupt:
        pytest.fail('SIGTERM escaped before the host result was published')
    assert sent and row['ok'] and row['cancelled_during_finalization'] and row['cancelled']
    directory = next(tmp_path.glob('host-*'))
    assert row == json.loads((directory / 'result.json').read_text())
    assert (directory / 'summary.txt').read_text().count('agree') == len(s.HOST_COMMANDS)
    assert len(row['workers']) == 2
    assert all(w['returncode'] == 0 and w['cleanup_status'] == 'ok' and not w['live_processes']
               for w in row['workers'].values())
    assert all(p.process.returncode == 0 and not ipc.live_group_members(p.process.pid) for p in peers)
    assert signal.getsignal(signal.SIGTERM) == previous


def test_peer_free_host_publication_failure_restores_signals(tmp_path, monkeypatch):
    import signal
    import interop_ipc as ipc
    args, a, b, peers = session_fixture(tmp_path)
    original_write = Path.write_text
    def write(path, value, *args, **kwargs):
        if path.name == 'result.tmp': raise OSError('injected publication failure')
        return original_write(path, value, *args, **kwargs)
    monkeypatch.setattr(Path, 'write_text', write)
    previous = signal.getsignal(signal.SIGTERM)
    mask = blocked()
    with pytest.raises(OSError, match='injected publication failure'):
        s.host_case(args, 500, (a, b))
    assert signal.getsignal(signal.SIGTERM) == previous
    assert blocked() == mask
    assert all(p.process.returncode == 0 and not ipc.live_group_members(p.process.pid) for p in peers)


@pytest.mark.parametrize('bands', [[500], [500, 2300]])
def test_peer_free_host_cancellation_stops_and_publishes_aggregate(tmp_path, monkeypatch, bands):
    import json
    args, a, b, _ = session_fixture(tmp_path)
    args.bw, args.provenance = bands, {}
    calls = []
    def cancelled(args, bw, stations):
        calls.append(bw)
        return dict(bw=bw, ok=True, cancelled=True, cancelled_during_finalization=True)
    monkeypatch.setattr(s, 'host_case', cancelled)
    assert not s.host_cases(args, (a, b))
    report = json.loads((tmp_path / 'result.json').read_text())
    assert calls == [500] and len(report['cases']) == 1
    assert report['cancelled'] and not report['ok'] and report['complete'] == (len(bands) == 1)


@pytest.mark.parametrize('failure', ['cleanup', 'forced'])
def test_peer_free_sessions_gate_cleanup_and_forced_exit(tmp_path, monkeypatch, failure):
    import interop_ipc as ipc
    args, a, b, peers = session_fixture(tmp_path, exitcode=None if failure == 'forced' else 0)
    retire = ipc.retire_process
    def failed(process, **kwargs):
        result = retire(process, **kwargs)
        return dict(result, error='injected cleanup failure') if failure == 'cleanup' else result
    monkeypatch.setattr(ipc, 'retire_process', failed)
    row = s.run_case(args, 500, 'a', a, b)
    assert not row['ok'] and row['outcome'] == 'invalid'
    assert all(p.process.returncode is not None for p in peers)


@pytest.mark.parametrize('phase', ['spawn', 'registration'])
def test_peer_free_public_pair_cancellation_owns_every_spawn(tmp_path, monkeypatch, phase):
    import subprocess, sys
    from types import SimpleNamespace
    import interop_pair as pair
    from interop_ipc import live_group_members
    args, _, _, _ = session_fixture(tmp_path)
    launched = []
    spawn = subprocess.Popen
    def launch(argv, **kwargs):
        if argv[0] == 'probe':
            process = spawn([sys.executable, '-I', '-c', 'import sys; sys.stdin.buffer.read()'], **kwargs)
            launched.append(process)
            if phase == 'spawn': sigterm_main_thread()
            return process
        return spawn(argv, **kwargs)
    original = pair.Xara
    class Interrupted(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if phase == 'registration': sigterm_main_thread()
    monkeypatch.setattr(subprocess, 'Popen', launch)
    monkeypatch.setattr(pair, 'Xara', Interrupted)
    monkeypatch.setattr(pair, 'load_kit', lambda _: SimpleNamespace(PROBE='probe'))
    _, station = pair.xara('xaranext')
    row = s.run_case(args, 500, 'xaranext', station, station)
    assert not row['ok'] and row['outcome'] != 'pass'
    assert launched and all(p.returncode is not None and not live_group_members(p.pid) for p in launched)


@pytest.mark.parametrize('xdg', ['unset', 'relative', 'absolute'])
def test_peer_free_default_cache_is_external_and_namespaced(monkeypatch, tmp_path, xdg):
    monkeypatch.delenv('XDG_CACHE_HOME', raising=False)
    if xdg != 'unset':
        monkeypatch.setenv('XDG_CACHE_HOME', 'cache' if xdg == 'relative' else str(tmp_path))
    base = tmp_path if xdg == 'absolute' else Path.home() / '.cache'
    one, two = k.default_cache('peer', tmp_path / 'one'), k.default_cache('peer', tmp_path / 'two')
    assert one.parent == two.parent == base / 'hfmodem' / 'peer-interop'
    assert one != two and not one.is_relative_to(k.INTEROP)


def test_peer_free_an_explicit_cache_keeps_kits_apart(monkeypatch, tmp_path):
    monkeypatch.setenv('HFMODEM_INTEROP_CACHE', str(tmp_path))
    assert k.cache('one') == tmp_path.resolve() / 'one' != k.cache('two')


def test_peer_free_cable_delays_every_block_by_fifty_ms():
    cable, sent = s.Cable(), []
    heard = []
    for i in range(12):
        block = np.full(s.BLOCK, float(i + 1))
        sent.append(block)
        heard.append(cable.next_block())
        cable.process(block)
    assert s.CABLE == 2400 and all(not x.any() for x in heard[:5])
    assert all((x == y).all() for x, y in zip(heard[5:], sent))


def test_peer_free_timeline_transmissions_are_serial_and_keep_their_place():
    t = s.Timeline()
    t.n = 100
    t.emit(np.ones(700))
    t.emit(np.full(100, 2.))
    out = np.concatenate([t.output(0, 480), t.output(480, 480)])
    assert (out[:100] == 0).all() and (out[100:800] == 1).all() and (out[800:900] == 2).all()
    assert t.clock() == 1000 + 900 / 48000


def test_peer_free_payloads_and_prefix_checks():
    pa, pb = s.payloads(100, ('Kestrel', 'SPEEDBIRD'))
    assert len(pa) == len(pb) == 100 and pa != pb and pa.startswith(b'Hello SPEEDBIRD from Kestrel')
    s.check_prefix(bytearray(pa[:40]), pa)
    for wrong in (pa[:39] + b'?', pa + b'x'):
        with pytest.raises(s.DeliveryError):
            s.check_prefix(bytearray(wrong), pa)


def test_peer_free_classification():
    assert s.classify(None, 'post-close', True, None) == 'pass'
    assert s.classify(s.DeliveryError('x'), 'connect', False, None) == 'no-connect'
    assert s.classify(s.DeliveryError('x'), 'a-to-b', True, None) == 'transfer-timeout'
    assert s.classify(s.DeliveryError('cleanly disconnected'), 'a-to-b', True, None) == 'early-disconnect'
    assert s.classify(s.DeliveryError('x'), 'disconnect', True, None) == 'missing-orderly-close'
    assert s.classify(TimeoutError(), 'a-to-b', True, None) == 'invalid'
    assert s.classify(s.DeliveryError('x'), 'a-to-b', True, 'b') == 'corruption'


def test_peer_free_host_checks_and_levels():
    lines = ['OK', 'PENDING', 'CONNECTED N0CALL N1CALL 2300', 'BUFFER 89', 'BUFFER 0',
             'BITRATE (4)  175 bps RX', 'BITRATE (6)  363 bps RX', 'BITRATE (5)  270 bps TX', 'DISCONNECTED']
    good = s.host_checks(lines, caller='N0CALL', answerer='N1CALL', bw=2300, answering=True, sent=True)
    assert good['ok'] and all(v is not False for v in good['checks'].values())
    bad = s.host_checks(lines[2:] + ['WRONG', 'DISCONNECTED'], caller='N1CALL', answerer='N0CALL',
                        bw=2300, answering=True, sent=True)['checks']
    assert not any(bad[k] for k in ('connected_line', 'pending_before_connected', 'one_disconnected', 'no_wrong'))
    assert s.levels(lines) == {'tx': dict(highest=5, final=5), 'rx': dict(highest=6, final=6)}


def test_peer_free_an_idle_poll_without_an_answer_is_counted():
    log = '\n'.join(['    10.000   tx c50 f2 Idle', '    11.000   rx c51 f2 hits 9', '    20.000   tx c50 f2 Idle',
                     '    22.000   tx c50 f2 Idle', '    23.000   tx L3x1 Idle'])
    assert s.unanswered_idles(log) == [20.0]


def test_peer_free_callers_name_the_stations_or_their_sides():
    peer = s.Station('Peer', 'peer', None)
    assert s.callers(s.KESTREL, peer) == ('kestrel', 'peer') and s.callers(peer, peer) == ('a', 'b')


@pytest.mark.parametrize('argv', [['control', '--caller', 'kestrel'], ['session', '--caller', 'a'],
                                  ['session', '--idle', '-1'], ['session', '--application-gap', '-1'],
                                  ['session', '--bytes', '0']])
def test_peer_free_parser_rejects_invalid_cases(argv):
    kinds = {'session': ('kestrel', 'peer'), 'control': ('a', 'b'), 'host': ()}
    with pytest.raises(SystemExit):
        s.checked(s.parser('', kinds, ['kestrel', 'peer', 'a', 'b']), kinds, [*argv, '--out', '/nonexistent/x'])


@pytest.mark.parametrize('a,b', [(a, b) for a in ('kestrel', 'speedbird', 'opennms', 'xara', 'xara-streisand', 'xaranext')
                                for b in ('kestrel', 'speedbird', 'opennms', 'xara', 'xara-streisand', 'xaranext') if a != b])
def test_peer_free_every_ordered_pair_selects_only_its_stations(monkeypatch, tmp_path, a, b):
    from types import SimpleNamespace
    import interop_pair as pair

    loaded, validated, cases, factories = [], [], [], []

    def load(name):
        loaded.append(name)
        return SimpleNamespace(KIT=name, HERE=tmp_path, PROBE=tmp_path / name,
                               validate=lambda: validated.append(name),
                               validate_probe=lambda: validated.append(name),
                               station_env=lambda: {}, station_argv=lambda *args: [])

    original = s.peer_station

    def peer_station(name, label, kit, **options):
        factories.append((label, options))
        return original(name, label, kit, **options)

    def run_case(args, bw, caller, station_a, station_b):
        assert (station_a.label, station_b.label) == (a, b)
        if {'xara', 'xara-streisand', 'xaranext'} & {a, b}:
            # Exercise the Xara factory's launcher without starting a process.
            from contextlib import ExitStack
            station = station_a if a in ('xara', 'xara-streisand', 'xaranext') else station_b
            with ExitStack() as resources:
                assert station.open(args, bw, None, 'A', 'B', tmp_path / 'log', resources) is endpoint
        cases.append((bw, caller))
        return {'ok': True}

    endpoint = SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(pair, 'Xara', lambda *args: endpoint)
    monkeypatch.setattr(pair, 'load_kit', load)
    monkeypatch.setattr(s, 'peer_station', peer_station)
    monkeypatch.setattr(s, 'provenance', lambda kits: {})
    monkeypatch.setattr(s, 'run_case', run_case)
    monkeypatch.setattr(s, 'summary', lambda *args: None)
    assert pair.main(['pair', '--a', a, '--b', b, '--out', str(tmp_path / 'out')]) == 0
    expected = [a, b]
    assert loaded == validated == expected
    assert cases == [(bw, caller) for bw in (500, 2300, 2750) for caller in (a, b)]
    for label, options in factories:
        if label == 'speedbird':
            assert options['timeout'] == 600 and callable(options['env'])
        else:
            assert label == 'opennms' and options == {}


@pytest.mark.parametrize('argv', [[], ['--a', 'xara'], ['--b', 'opennms'],
                                  ['--a', 'xara', '--b', 'xara', '--caller', 'xara'],
                                  ['--a', 'unknown-peer', '--b', 'kestrel'],
                                  ['--a', 'opennms', '--b', 'xara', '--caller', 'speedbird'],
                                  ['--a', 'opennms', '--b', 'xara', '--caller', 'a'],
                                  ['--a', 'opennms', '--b', 'xara', '--bw', '100'],
                                  ['--a', 'opennms', '--b', 'xara', '--bytes', '0']])
def test_peer_free_pair_rejects_invalid_arguments(argv):
    import interop_pair as pair
    with pytest.raises(SystemExit) as error:
        pair.parse_args(['pair', *argv, '--out', '/nonexistent/pair'])
    assert error.value.code == 2


@pytest.mark.parametrize('label', ['kestrel', 'speedbird', 'opennms', 'xara', 'xara-streisand', 'xaranext', 'verityrf'])
def test_peer_free_pair_runs_every_station_against_itself(label):
    import interop_pair as pair
    args = pair.parse_args(['pair', '--with', label, '--caller', 'b', '--out', '/nonexistent/pair'], default_a=label)
    assert (args.a, args.b, args.caller) == (label, label, ['b'])


@pytest.mark.parametrize('label', ['speedbird', 'opennms'])
def test_peer_free_host_compares_only_the_stations_selected(label):
    import interop_pair as pair
    others = [h for h in pair.HOSTS if h != label]
    args = pair.host_args('', label, ['host', *(x for h in others for x in ('--with', h)), '--out', '/nonexistent/host'])
    assert args.partners == others
    assert pair.host_args('', label, ['control', '--out', '/nonexistent/control']).partners == []
    for argv in (['host'], ['host', '--with', label], ['control', '--with', others[0]]):
        with pytest.raises(SystemExit):
            pair.host_args('', label, [*argv, '--out', '/nonexistent/host'])


@pytest.mark.parametrize('a,b', [('kestrel', 'opennms'), ('speedbird', 'opennms'), ('opennms', 'xara'), ('xara', 'kestrel'), ('xara-streisand', 'xara')])
def test_peer_free_per_kit_pair_alias_and_explicit_caller(a, b):
    import interop_pair as pair
    args = pair.parse_args(['pair', '--with', b, '--caller', b, '--caller', b,
                            '--bw', '500', '--bw', '500', '--out', '/nonexistent/pair'], default_a=a)
    assert (args.a, args.b, args.caller, args.bw) == (a, b, [b], [500])


@posix_shell
@pytest.mark.parametrize('kit', ['', 'kestrel', 'speedbird', 'opennms', 'xara', 'xara-streisand'])
def test_peer_free_pair_shell_entry_delegates_before_peer_validation(kit):
    import os
    import subprocess
    import sys

    env = dict(os.environ, HFMODEM_INTEROP_PYTHON=sys.executable)
    result = subprocess.run(['bash', str(k.INTEROP / kit / 'check.sh'), 'pair', '--help'],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert '--a' in result.stdout and '--b' in result.stdout and '--with' in result.stdout
    result = subprocess.run(['bash', str(k.INTEROP / kit / 'check.sh'), 'pair', '--a', 'opennms',
                             '--b', 'xara', '--caller', 'speedbird', '--out', '/nonexistent/pair'],
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 2 and 'pair callers are opennms and xara' in result.stderr


@pytest.mark.parametrize('mismatch', [False, True])
def test_peer_free_installed_resolution_and_provenance(tmp_path, mismatch):
    import hashlib
    import json
    import os
    import subprocess
    import sys

    # An isolated install fixture must not depend on the caller's editable
    # installs or PYTHONPATH, which may refer to different checkout versions.
    for name in ('hfmodem', 'hfhost', 'creance'):
        package = tmp_path / name
        package.mkdir()
        version = '0.0.2' if mismatch and name == 'hfmodem' else '0.0.1'
        (package / '__init__.py').write_text(f'__version__ = "{version}"\n')
        metadata = tmp_path / f'{name}-0.0.1.dist-info'
        metadata.mkdir()
        (metadata / 'METADATA').write_text(f'Name: {name}\nVersion: 0.0.1\n')
    env = dict(os.environ)
    env.pop('HFMODEM_TREE', None)
    env.pop('HFMODEM_INTEROP_ROOT', None)
    script = f"""
import sys
sys.path[:0] = {[str(tmp_path), str(k.INTEROP)]!r}
import json
import interop_kit as k
k.validate_kestrel_imports()
assert k.ROOT is None
print(json.dumps(k.kestrel_provenance()))
"""
    result = subprocess.run([sys.executable, '-I', '-c', script], cwd=tmp_path,
                            env=env, capture_output=True, text=True)
    if mismatch:
        assert result.returncode != 0
        assert 'hfmodem runtime version disagrees with installed package metadata' in result.stderr
        return
    assert result.returncode == 0, result.stderr
    got = json.loads(result.stdout)
    assert got['kestrel_source_kind'] == 'installed'
    assert got['kestrel_source_root'] is got['kestrel_commit'] is None
    identity = got['kestrel_source_identity']
    assert identity['package_versions'] == dict.fromkeys(('hfmodem', 'hfhost', 'creance'), '0.0.1')
    assert len(identity['sha256']) == 64
    assert identity['files'] == {f'{name}/__init__.py': hashlib.sha256(
        (tmp_path / name / '__init__.py').read_bytes()).hexdigest() for name in identity['package_versions']}
    assert identity['package_origins'] == {name: str(tmp_path / name) for name in identity['package_versions']}


def test_peer_free_selftest_cannot_import_a_sibling_of_the_checkout(tmp_path):
    import shutil
    import subprocess
    import sys

    # pytest climbs packages only through identifier names.
    checkout = tmp_path / 'checkout'
    for name in [*(p.name for p in k.INTEROP.glob('*_checks.py')), 'winlink/checks.py', 'weak_signal/checks.py']:
        (checkout / name).parent.mkdir(parents=True, exist_ok=True)
        (checkout / name).touch()
    for name in ('__init__.py', 'winlink/__init__.py', 'weak_signal/__init__.py', 'cli.py', 'interop_kit.py'):
        shutil.copy(k.INTEROP / name, checkout / name)
    (checkout / 'pyproject.toml').write_text('[tool.pytest.ini_options]\n'
                                             'addopts = "--import-mode=importlib"\npythonpath = [".", "tests"]\n')
    (tmp_path / 'sibling_clone').mkdir()
    (checkout / 'interop_checks.py').write_text("""import importlib.util

def test_probe():
    assert importlib.util.find_spec('sibling_clone') is None
""")
    result = subprocess.run([sys.executable, str(checkout / 'cli.py'), 'selftest', '-q'],
                            cwd=checkout, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout


@posix_shell
@pytest.mark.parametrize('entry', ['', 'kestrel', 'xara', 'xara-streisand', 'xaranext', 'opennms', 'speedbird'])
@pytest.mark.parametrize('layout,override,expected', [
    ('checkout', False, 'checkout'), ('checkout', True, 'override'),
    ('no-venv', False, 'path'), ('no-packages', False, 'path'),
    ('standalone', False, 'path'), ('standalone', True, 'override'),
])
def test_peer_free_shell_selects_only_its_checkout_environment(tmp_path, entry, layout, override, expected):
    import os
    import shutil
    import subprocess

    root = tmp_path / 'checkout'
    interop = root / ('standalone' if layout == 'standalone' else 'tools/interop')
    here = interop / entry
    here.mkdir(parents=True)
    shutil.copyfile(k.INTEROP / entry / 'check.sh', here / 'check.sh')
    if layout != 'no-packages':
        package = root / 'packages/hfmodem'
        package.mkdir(parents=True)
        (package / 'pyproject.toml').write_text('[project]\nname = "hfmodem"\n')

    def interpreter(path, label):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/bin/sh\nprintf "%s\\n" "' + label + '"\n')
        path.chmod(0o755)

    if layout != 'no-venv':
        interpreter(root / '.venv/bin/python', 'checkout')
    interpreter(tmp_path / 'bin/python3', 'path')
    interpreter(tmp_path / 'override', 'override')
    env = dict(os.environ, PATH=str(tmp_path / 'bin') + os.pathsep + os.environ.get('PATH', ''))
    env.pop('HFMODEM_INTEROP_PYTHON', None)
    if override:
        env['HFMODEM_INTEROP_PYTHON'] = str(tmp_path / 'override')
    got = subprocess.run(['bash', str(here / 'check.sh'), '--help'], cwd=tmp_path,
                         env=env, capture_output=True, text=True)
    assert got.returncode == 0, got.stderr
    assert got.stdout.strip() == expected


@posix_shell
@pytest.mark.parametrize('entry', ['', 'kestrel', 'xara', 'xara-streisand', 'xaranext', 'opennms', 'speedbird'])
def test_peer_free_shell_worktree_uses_its_own_then_shared_venv(tmp_path, entry):
    import os
    import shutil
    import subprocess

    main, worktree = tmp_path / 'main', tmp_path / 'worktree'
    main.mkdir()
    def git(*args):
        subprocess.run(['git', '-C', str(main), *args], check=True, capture_output=True)
    git('init')
    git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
        'commit', '--allow-empty', '-m', 'fixture')
    git('worktree', 'add', '--detach', str(worktree))
    here = worktree / 'tools/interop' / entry
    here.mkdir(parents=True)
    shutil.copyfile(k.INTEROP / entry / 'check.sh', here / 'check.sh')
    package = worktree / 'packages/hfmodem'
    package.mkdir(parents=True)
    (package / 'pyproject.toml').write_text('[project]\nname = "hfmodem"\n')
    env = dict(os.environ)
    env.pop('HFMODEM_INTEROP_PYTHON', None)
    for root, label in ((main, 'shared'), (worktree, 'own')):
        python = root / '.venv/bin/python'
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\nprintf "%s\\n" "' + label + '"\n')
        python.chmod(0o755)
        got = subprocess.run(['bash', str(here / 'check.sh'), '--help'], cwd=tmp_path,
                             env=env, capture_output=True, text=True)
        assert got.returncode == 0, got.stderr
        assert got.stdout.strip() == label


@pytest.mark.parametrize('in_tree', [True, False])
def test_peer_free_cache_namespace_preserves_checkout_root(tmp_path, monkeypatch, in_tree):
    import hashlib
    import runpy
    import shutil

    root = tmp_path / 'checkout'
    here = root / 'tools/interop' if in_tree else root
    here.mkdir(parents=True)
    if in_tree:
        for name in ('hfmodem', 'hfhost', 'creance'):
            project = root / 'packages' / name
            project.mkdir(parents=True)
            (project / 'pyproject.toml').write_text('[project]\nversion = "0.3.2"\n')
    shutil.copyfile(k.INTEROP / 'interop_kit.py', here / 'interop_kit.py')
    shutil.copytree(k.INTEROP / 'xara', here / 'xara')
    for variable in ('HFMODEM_TREE', 'HFMODEM_INTEROP_ROOT', 'HFMODEM_INTEROP_CACHE'):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    isolated = runpy.run_path(str(here / 'interop_kit.py'))
    expected = hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    assert isolated['REPOSITORY'] == root.resolve()
    assert isolated['cache']('xara').name == expected
    assert isolated['default_cache']('xara', root).name == expected
    import os
    import subprocess
    import sys
    env = dict(os.environ, PYTHONPATH=str(here))
    got = subprocess.check_output([sys.executable, '-c', 'import paths; print(paths.CACHE)'],
                                  cwd=here / 'xara', env=env, text=True).strip()
    assert Path(got).name == expected


def test_peer_free_new_source_selector_takes_precedence(tmp_path, monkeypatch):
    import runpy
    monkeypatch.setenv('HFMODEM_TREE', str(tmp_path / 'new'))
    monkeypatch.setenv('HFMODEM_INTEROP_ROOT', str(tmp_path / 'old'))
    isolated = runpy.run_path(str(k.INTEROP / 'interop_kit.py'))
    assert isolated['ROOT'] == (tmp_path / 'new').resolve()


@pytest.mark.parametrize('extra', [[], ['-k', 'prepared']])
def test_peer_free_channel_command_defaults_to_unprepared_checks(monkeypatch, extra):
    import sys
    import interop_kit as kit
    captured=[]
    monkeypatch.setattr(sys,'argv',['cli.py','channel-selftest','-q',*extra])
    monkeypatch.setattr(pytest,'main',lambda args:captured.extend(args) or 0)
    assert kit.command_line('test',kit.INTEROP,('pair','tables'))==0
    assert captured[captured.index('-k')+1]=='peer_free'
    assert captured[-len(extra):]==extra if extra else captured[-1]=='-q'
