# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import json
import os
import re
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace as NS

import pytest

import portable

ROOT = Path(__file__).resolve().parents[1]
windows = pytest.mark.skipif(os.name != 'nt', reason='Windows process, console and handle behaviour')


def child(code, **kwargs):
    return portable.spawn([sys.executable, '-c', code], **kwargs)


@pytest.mark.parametrize('code,sent,status', [
    (9, set(), 9), (15, set(), 15), (9, {9}, -9), (15, {15}, -15),
    (0xC000013A, set(), -signal.SIGINT), (0xC000013A, {signal.SIGTERM}, -signal.SIGTERM), (0, {9}, 0),
])
def test_windows_exit_codes_are_signals_only_when_the_bench_sent_them(monkeypatch, code, sent, status):
    monkeypatch.setattr(portable, 'WINDOWS', True)
    assert portable.exit_status(NS(pid=7, returncode=code, _job=NS(sent={7: sent}))) == status
    # A signal sent to another member of the job says nothing about this process's exit.
    assert portable.exit_status(NS(pid=7, returncode=code, _job=NS(sent={8: sent}))) == (
        -signal.SIGINT if code == 0xC000013A else code)


def test_posix_exit_status_is_the_returncode(monkeypatch):
    monkeypatch.setattr(portable, 'WINDOWS', False)
    assert portable.exit_status(NS(pid=7, returncode=-9, _job=NS(sent={}))) == -9
    assert portable.exit_status(NS(returncode=9)) == 9


def test_ardop_request_survives_a_full_pipe(monkeypatch):
    import struct
    from ardop import ipc
    parent = ipc.Process.__new__(ipc.Process)
    parent.timeout, parent.request_limit, parent.write_chunk = 1, 1 << 20, None
    parent.p = NS(stdin=NS(fileno=lambda: 0))
    parent.close = lambda: None
    written, full = [], []
    def write(fd, data):
        if not full:
            full.append(True)
            raise BlockingIOError
        written.append(bytes(data))
        return len(data)
    reply = json.dumps(dict(barrier_complete=True)).encode()
    replies = [struct.pack('<I', len(reply)), reply]
    parent.read = lambda n, deadline: replies.pop(0)
    monkeypatch.setattr(ipc.portable, 'writable', lambda *args: True)
    monkeypatch.setattr(ipc.portable, 'pipe_full', lambda: full.append(False))
    monkeypatch.setattr(ipc.os, 'write', write)
    assert parent.request(dict(op='flow', at=0)) == (dict(barrier_complete=True), b'')
    assert full == [True, False] and b''.join(written).endswith(b'\n')


SLOW_STATION = r'''
import json, os, struct, sys, time
time.sleep(.5)
got = b''
while b'\n' not in got or len(got.split(b'\n', 1)[1]) < 3840:
    got += os.read(0, 4096)
    time.sleep(.001)
reply = json.dumps(dict(barrier_complete=True, line=got.index(b'\n'))).encode()
sys.stdout.buffer.write(struct.pack('<I', len(reply)) + reply)
sys.stdout.buffer.flush()
sys.stdin.buffer.read()
'''


def test_ardop_request_drains_into_a_slow_reader(tmp_path):
    from ardop import ipc
    station = ipc.Process([sys.executable, '-c', SLOW_STATION], tmp_path/'station.log', timeout=30)
    station.request_limit = 1 << 20
    try:
        # Far past a Windows pipe buffer, so the writer meets a full pipe many times.
        reply, audio = station.request(dict(op='flow', at=0, pad='x'*200_000), b'\0'*3840)
        assert reply['barrier_complete'] and reply['line'] > 200_000 and audio == b''
    finally:
        station.close()
    assert station.cleanup_status == 'ok'


def test_realtime_records_rss_as_unmeasured_without_ru_maxrss(monkeypatch):
    import realtime
    seam = realtime.Seam.__new__(realtime.Seam)
    seam.faults = seam.rigs = seam.stations = {}
    seam.config, seam.samples, seam.kernel, seam.paced, seam.bench_service = dict(block_ms=10), 48000, None, False, 0
    monkeypatch.setattr(realtime, 'endpoint_receipt', lambda *a: dict(seconds=.5, reason=None))
    usage = dict(A=NS(ru_utime=0, ru_stime=0, ru_maxrss=None, peak_commit_bytes=4096),
                 B=NS(ru_utime=0, ru_stime=0, ru_maxrss=3))
    endpoints = {side: NS(process=NS(_cpu_usage=u)) for side, u in usage.items()}
    cell = dict(resolved=dict(endpoints=[{}, {}]), a='a', b='b')
    stations = seam.receipt(endpoints, cell, None)['realtime']['endpoints']
    a, b = stations['A'], stations['B']
    assert a['max_process_peak_rss_bytes'] is None and a['max_process_peak_commit_bytes'] == 4096
    assert a['max_process_peak_rss_reason'] == 'not measured on this platform'
    assert b['max_process_peak_rss_bytes'] == 3*(1 if sys.platform == 'darwin' else 1024)
    assert 'max_process_peak_rss_reason' not in b and 'max_process_peak_commit_bytes' not in b


@windows
def test_job_exit_codes_tell_kills_from_exits():
    exited = child('import sys; sys.exit(9)')
    assert exited.wait() == 9 and portable.exit_status(exited) == 9
    killed = child('import time; time.sleep(60)')
    portable.signal_group(killed.pid, portable.SIGKILL)
    killed.wait()
    assert portable.exit_status(killed) == -portable.SIGKILL
    stopped = child('import time; time.sleep(60)', own_group=False)
    portable.terminate(stopped)
    stopped.wait()
    assert portable.exit_status(stopped) == -signal.SIGTERM


@windows
def test_a_gentle_signal_lets_a_nested_child_exit_by_itself():
    process = child('import time; time.sleep(.1)', own_group=False)
    portable.signal_process(process, signal.SIGTERM)
    assert process.wait() == 0 and portable.exit_status(process) == 0 and not process._job.sent


@windows
def test_job_usage_reports_commit_not_rss():
    process = child('b = bytearray(64 << 20)')
    process.wait()
    portable.reaped(process)
    usage = process._cpu_usage
    assert usage.ru_maxrss is None and usage.peak_commit_bytes >= 64 << 20


@windows
def test_directory_flush_reaches_the_drive_root(tmp_path):
    from interop_sweep import durable_mkdir
    portable.fsync_directory(Path(tmp_path.anchor))
    durable_mkdir(tmp_path/'a'/'b')
    assert (tmp_path/'a'/'b').is_dir()


WRAPPER = '''
import sys
sys.path.insert(0, sys.argv[1])
import portable
sys.exit(portable.call([sys.executable, '-c', sys.argv[2]]))
'''


@windows
def test_call_child_dies_with_a_terminated_wrapper(tmp_path):
    pid = tmp_path/'pid'
    code = f'import os, pathlib, time; pathlib.Path({pid.as_posix()!r}).write_text(str(os.getpid())); time.sleep(60)'
    wrapper = subprocess.Popen([sys.executable, '-c', WRAPPER, str(ROOT), code])
    deadline = time.monotonic()+10
    while not pid.exists() and time.monotonic() < deadline:
        time.sleep(.05)
    wrapper.kill()
    wrapper.wait()
    deadline = time.monotonic()+5
    while portable.alive(int(pid.read_text())) and time.monotonic() < deadline:
        time.sleep(.05)
    assert not portable.alive(int(pid.read_text()))


@windows
def test_call_outlasts_ctrl_break_until_the_child_finishes(tmp_path):
    ready, done = tmp_path/'ready', tmp_path/'done'
    code = ('import pathlib, signal, sys, time\n'
            f'def stop(*a): time.sleep(1); pathlib.Path({done.as_posix()!r}).touch(); sys.exit(3)\n'
            'signal.signal(signal.SIGBREAK, stop)\n'
            f'pathlib.Path({ready.as_posix()!r}).touch()\n'
            # Short sleeps: a Windows sleep defers every handler but SIGINT's until it ends.
            'while True: time.sleep(.05)\n')
    wrapper = subprocess.Popen([sys.executable, '-c', WRAPPER, str(ROOT), code],
                               creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    deadline = time.monotonic()+10
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(.05)
    os.kill(wrapper.pid, signal.CTRL_BREAK_EVENT)
    assert wrapper.wait(timeout=20) == 3 and done.exists()


REPORTER = '''
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
import modem_report
modem_report.entry = lambda argv: argv
code, received = modem_report.call(['-c', sys.argv[2]], Path(sys.argv[3]), Path(sys.argv[3])/'tool.log')
Path(sys.argv[3], 'result').write_text(f'{code} {received}')
'''


@windows
def test_report_forwards_a_console_break_to_its_tool(tmp_path):
    ready, forwarded = tmp_path/'ready', tmp_path/'forwarded'
    code = ('import pathlib, signal, sys, time\n'
            f'def stop(*a): pathlib.Path({forwarded.as_posix()!r}).touch(); sys.exit(4)\n'
            'signal.signal(signal.SIGBREAK, stop)\n'
            f'pathlib.Path({ready.as_posix()!r}).touch()\n'
            # Short sleeps: a Windows sleep defers every handler but SIGINT's until it ends.
            'while True: time.sleep(.05)\n')
    reporter = subprocess.Popen([sys.executable, '-c', REPORTER, str(ROOT), code, str(tmp_path)],
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    deadline = time.monotonic()+10
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(.05)
    os.kill(reporter.pid, signal.CTRL_BREAK_EVENT)
    reporter.wait(timeout=20)
    assert forwarded.exists() and (tmp_path/'result').read_text() == '4 True'


POSIX_ONLY = re.compile(r'\bos\.nice\(|\bos\.getpriority\(|^\s*import resource\b|\bpreexec_fn\b', re.M)
# Kept on purpose: descriptor cleanup in a forked Linux child, reached only without /dev/fd.
ALLOWED = {('ardop/besra_demand_capture.py', 'import resource')}


def test_posix_only_process_calls_go_through_portable():
    found = set()
    for path in ROOT.rglob('*.py'):
        relative = path.relative_to(ROOT)
        if (any(part.startswith('.') or part in ('tests', '__pycache__', 'build') for part in relative.parts)
                or relative.name in ('portable.py', 'interop_kit.py')):
            continue
        found.update((relative.as_posix(), match.group().strip()) for match in POSIX_ONLY.finditer(path.read_text()))
    assert found == ALLOWED


LIMITED = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
import portable
receipt = portable.limit_self(memory=int(sys.argv[2]) or None, file_size=1 << 20)
if os.name != 'nt':
    import resource
    receipt['fsize'] = resource.getrlimit(resource.RLIMIT_FSIZE)[0]
try:
    blob = bytearray(int(sys.argv[3]))
    receipt['allocated'] = True
except MemoryError:
    receipt['allocated'] = False
print(json.dumps(receipt))
"""


def limited(memory, allocate):
    out = subprocess.run([sys.executable, '-c', LIMITED, str(ROOT), str(memory), str(allocate)],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(os.name == 'nt', reason='POSIX resource limits')
def test_posix_limits_leave_the_receipt_unchanged():
    assert limited(0, 1) == dict(fsize=1 << 20, allocated=True)


@windows
def test_windows_limits_bound_memory_and_record_file_size_as_unenforced():
    receipt = limited(256 << 20, 512 << 20)
    assert receipt['allocated'] is False
    limits = receipt['resource_limits']
    assert limits['memory']['bytes'] == 256 << 20 and limits['memory']['enforced']
    assert limits['file_size'] == dict(bytes=1 << 20, enforced=False, reason='not enforced on this platform')


@windows
def test_unreaped_status_leaves_the_child_for_retirement():
    import interop_ipc
    process = child('import sys; sys.exit(9)')
    assert portable.wait_exit(process.pid, 10)
    assert portable.unreaped_status(process) == 9 and process.returncode is None
    assert interop_ipc.retire_process(process)['error'] is None and process.returncode == 9


@windows
def test_a_voluntary_exit_keeps_its_code_when_the_bench_kills_the_rest_of_the_job():
    process = child('import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); '
                    'time.sleep(1); sys.exit(9)')
    assert portable.wait_exit(process.pid, 10)
    portable.signal_group(process.pid, portable.SIGKILL)
    process.wait()
    assert portable.exit_status(process) == 9


@pytest.mark.parametrize('handler,exits', [(signal.SIG_DFL, True), (lambda *a: None, False)])
def test_a_deferred_termination_replays_as_the_console_would(monkeypatch, handler, exits):
    monkeypatch.setattr(portable, 'WINDOWS', True)
    monkeypatch.setattr(portable, 'TERMINATION', (signal.SIGTERM,))
    events = []
    monkeypatch.setattr(portable.os, '_exit', lambda code: events.append(('exit', code)))
    monkeypatch.setattr(portable.signal, 'raise_signal', lambda sig: events.append(('raise', sig)))
    monkeypatch.setattr(portable.signal, 'getsignal', lambda sig: handler)
    portable.replay(signal.SIGTERM)
    assert events[0] == (('exit', portable.CONTROL_C_EXIT - (1 << 32)) if exits else ('raise', signal.SIGTERM))


DEFERRED = """
import pathlib, sys, time
sys.path.insert(0, sys.argv[1])
from interop_ipc import defer_termination
with defer_termination():
    pathlib.Path(sys.argv[2]).touch()
    time.sleep(2)
sys.exit(0)
"""


@windows
def test_a_deferred_bench_sigterm_reads_as_sigterm(tmp_path):
    ready = tmp_path/'ready'
    process = portable.spawn([sys.executable, '-c', DEFERRED, str(ROOT), str(ready)])
    deadline = time.monotonic()+10
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(.05)
    portable.terminate(process)
    process.wait(timeout=20)
    assert portable.exit_status(process) == -signal.SIGTERM


def test_receipt_workers_inherit_systemroot(tmp_path, monkeypatch):
    import interop_receipts
    monkeypatch.setenv('SYSTEMROOT', os.environ.get('SYSTEMROOT', 'C:\\Windows'))
    seen = tmp_path/'seen'
    result = interop_receipts.run_process(
        [sys.executable, '-c', f'import os, pathlib; pathlib.Path({seen.as_posix()!r}).write_text(os.environ["SYSTEMROOT"])'],
        tmp_path, timeout=30)
    assert result['returncode'] == 0 and seen.read_text() == os.environ['SYSTEMROOT']


def test_campaign_cells_get_their_own_group_only_on_windows():
    import throughput_campaign
    assert throughput_campaign.CELL.func is portable.spawn
    assert throughput_campaign.CELL.keywords == dict(own_group=portable.WINDOWS)


def test_hashed_sources_check_out_with_lf_everywhere():
    # Plans hash these files, so a CRLF checkout (core.autocrlf on Windows) would change every plan hash.
    import interop_sweep
    names = [*interop_sweep.harness_identity(), 'channel_access.py', 'winlink/plan.py', 'channel_filters.hex']
    try:
        out = subprocess.run(['git', '-C', str(ROOT), 'check-attr', 'eol', '--', *names],
                             check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip('no git checkout')
    assert out.splitlines() == [f'{n}: eol: lf' for n in names]


@pytest.mark.parametrize('pumped', [True, False])
def test_pipe_reads_time_out_split_and_end(pumped):
    read, write = os.pipe()
    with open(read, 'rb') as stream:
        take = portable.Pump(read).take if pumped else lambda count, timeout: portable.read_some(stream, count, timeout)
        start = time.monotonic()
        assert take(4, .05) is None and .04 <= time.monotonic()-start < 1
        os.write(write, b'abc')
        assert take(2, 1) == b'ab'
        assert take(4, 1) == b'c'
        os.write(write, b'de')
        os.close(write)
        got = b''
        while chunk := take(1, 1):
            got += chunk
        assert got == b'de' and take(1, .01) == b''


@windows
def test_a_stopped_pump_ends_while_a_writer_holds_the_pipe():
    read, write = os.pipe()
    try:
        pump = portable.Pump(read)
        os.write(write, b'held')
        assert pump.take(4, 1) == b'held'
        os.write(write, b'dropped')
        pump.stop()
        assert not pump.thread.is_alive() and pump.take(4, .01) == b''
    finally:
        os.close(read)
        os.close(write)
