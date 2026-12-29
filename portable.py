# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Windows equivalents of the POSIX process, lock, durability and pipe primitives the bench relies on.

A process group is a Job Object: its live members are the job's processes, a
forced kill terminates the job, and closing the last handle kills what is left,
so an abrupt parent exit takes the group with it. SIGTERM is CTRL_BREAK_EVENT to
the child's console process group, which Python delivers as SIGBREAK.
"""
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
import threading
import time
import weakref

WINDOWS = os.name == 'nt'
SIGKILL = getattr(signal, 'SIGKILL', 9)
# Signals that cancel a run; Windows delivers a supervisor's CTRL_BREAK_EVENT as SIGBREAK.
TERMINATION = (signal.SIGTERM, signal.SIGBREAK) if WINDOWS else (signal.SIGTERM,)
# The exit code of a process a console break ended.
CONTROL_C_EXIT = 0xC000013A
# FSIZE has no Windows equivalent; records say so rather than imply a bound.
FILE_SIZE_LIMIT = not WINDOWS

if WINDOWS:
    import _winapi
    import ctypes
    from ctypes import wintypes as W
    import msvcrt
    from types import SimpleNamespace

    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    ntdll = ctypes.WinDLL('ntdll')
    for name, argtypes, restype in (
            ('CreateJobObjectW', [ctypes.c_void_p, W.LPCWSTR], W.HANDLE),
            ('SetInformationJobObject', [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD], W.BOOL),
            ('QueryInformationJobObject', [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.c_void_p], W.BOOL),
            ('AssignProcessToJobObject', [W.HANDLE, W.HANDLE], W.BOOL),
            ('TerminateJobObject', [W.HANDLE, W.UINT], W.BOOL),
            ('OpenProcess', [W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
            ('CloseHandle', [W.HANDLE], W.BOOL),
            ('WaitForSingleObject', [W.HANDLE, W.DWORD], W.DWORD),
            ('GetProcessTimes', [W.HANDLE] + [ctypes.POINTER(W.FILETIME)]*4, W.BOOL),
            ('PeekNamedPipe', [W.HANDLE, ctypes.c_void_p, W.DWORD, ctypes.c_void_p, ctypes.POINTER(W.DWORD), ctypes.c_void_p], W.BOOL),
            ('CreateFileW', [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE], W.HANDLE),
            ('FlushFileBuffers', [W.HANDLE], W.BOOL),
            ('OpenThread', [W.DWORD, W.BOOL, W.DWORD], W.HANDLE),
            ('CancelSynchronousIo', [W.HANDLE], W.BOOL)):
        function = getattr(k32, name)
        function.argtypes, function.restype = argtypes, restype
    ntdll.NtResumeProcess.argtypes = [W.HANDLE]

    SYNCHRONIZE, QUERY = 0x100000, 0x1000
    INVALID = W.HANDLE(-1).value

    class Basic(ctypes.Structure):
        _fields_ = [('PerProcessUserTimeLimit', ctypes.c_int64), ('PerJobUserTimeLimit', ctypes.c_int64),
                    ('LimitFlags', W.DWORD), ('MinimumWorkingSetSize', ctypes.c_size_t),
                    ('MaximumWorkingSetSize', ctypes.c_size_t), ('ActiveProcessLimit', W.DWORD),
                    ('Affinity', ctypes.c_size_t), ('PriorityClass', W.DWORD), ('SchedulingClass', W.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [('Basic', Basic), ('Io', ctypes.c_ulonglong*6), ('ProcessMemoryLimit', ctypes.c_size_t),
                    ('JobMemoryLimit', ctypes.c_size_t), ('PeakProcessMemoryUsed', ctypes.c_size_t),
                    ('PeakJobMemoryUsed', ctypes.c_size_t)]

    class Accounting(ctypes.Structure):
        _fields_ = [('TotalUserTime', ctypes.c_int64), ('TotalKernelTime', ctypes.c_int64),
                    ('ThisPeriodTotalUserTime', ctypes.c_int64), ('ThisPeriodTotalKernelTime', ctypes.c_int64),
                    ('TotalPageFaultCount', W.DWORD), ('TotalProcesses', W.DWORD),
                    ('ActiveProcesses', W.DWORD), ('TotalTerminatedProcesses', W.DWORD)]

    class Members(ctypes.Structure):
        _fields_ = [('Assigned', W.DWORD), ('Listed', W.DWORD), ('Ids', ctypes.c_size_t*4096)]

    def check(ok, what):
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error(), what)
        return ok

    class Job:
        """A process group; KILL_ON_JOB_CLOSE makes the owner's exit the group's."""
        def __init__(self, kill_on_close, memory=None):
            self.handle = check(k32.CreateJobObjectW(None, None), 'CreateJobObject')
            limits = Extended()
            limits.Basic.LimitFlags = (0x2000 if kill_on_close else 0) | (0x100 if memory else 0)
            limits.ProcessMemoryLimit = memory or 0
            check(k32.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)), 'SetInformationJobObject')
            # Signals the bench delivered, by process: a Windows exit code alone cannot tell a kill from exit(9).
            self.sent = {}

        def record(self, sig, pids):
            for pid in pids:
                self.sent.setdefault(pid, set()).add(sig)

        def members(self):
            listed = Members()
            check(k32.QueryInformationJobObject(self.handle, 3, ctypes.byref(listed), ctypes.sizeof(listed), None), 'job members')
            return [int(pid) for pid in listed.Ids[:listed.Listed]]

        def usage(self):
            total, peak = Accounting(), Extended()
            check(k32.QueryInformationJobObject(self.handle, 1, ctypes.byref(total), ctypes.sizeof(total), None), 'job accounting')
            check(k32.QueryInformationJobObject(self.handle, 9, ctypes.byref(peak), ctypes.sizeof(peak), None), 'job limits')
            # Windows keeps no peak resident set for a job; its nearest figure is peak private commit.
            return SimpleNamespace(ru_utime=total.TotalUserTime/1e7, ru_stime=total.TotalKernelTime/1e7,
                                   ru_maxrss=None, peak_commit_bytes=peak.PeakProcessMemoryUsed)

        def start(self, argv, flags, **kwargs):
            """Popen suspended, so the job holds the child before it can run or spawn."""
            process = subprocess.Popen(argv, creationflags=flags | 0x4, **kwargs)
            try:
                check(k32.AssignProcessToJobObject(self.handle, int(process._handle)), 'AssignProcessToJobObject')
                if process.stdin is not None:
                    # Only a suspended child is sure not to be waiting on the pipe, as a mode switch requires.
                    os.set_blocking(process.stdin.fileno(), False)
                status = ntdll.NtResumeProcess(int(process._handle))
                if status:
                    raise OSError(f'NtResumeProcess failed with status {status & 0xFFFFFFFF:#x}')
            except BaseException:
                process.kill()
                process.wait()
                self.close()
                raise
            process._job = self
            return process

        def kill(self):
            check(k32.TerminateJobObject(self.handle, SIGKILL), 'TerminateJobObject')

        # Bound here: at interpreter exit __del__ may run after the module globals are gone.
        def close(self, release=k32.CloseHandle):
            if self.handle:
                release(self.handle)
                self.handle = None

        __del__ = close

    jobs = {}

    def open_process(pid, access):
        handle = k32.OpenProcess(access, False, pid)
        if not handle:
            raise ProcessLookupError(ctypes.get_last_error(), f'no process {pid}')
        return handle
else:
    import fcntl
    import resource


def spawn(argv, *, own_group=True, prepare=None, **kwargs):
    """Popen in its own process group, or, nested, in the caller's.

    Windows has no preexec hook: the job's kill-on-close stands in for the
    parent-death signal, and a Windows child takes default signal handling."""
    if not WINDOWS:
        return subprocess.Popen(argv, start_new_session=own_group, preexec_fn=prepare, **kwargs)
    if str(argv[0]).lower().endswith('.py'):
        # Windows cannot execute a script; run it as its shebang would.
        argv = [sys.executable, *argv]
    job = Job(kill_on_close=own_group)
    flags = kwargs.pop('creationflags', 0) | (subprocess.CREATE_NEW_PROCESS_GROUP if own_group else 0)
    process = job.start(argv, flags, **kwargs)
    process._own_group = own_group
    if own_group:
        jobs[process.pid] = job
    return process


def call(argv):
    """Windows stand-in for execv: run argv as this process, returning its exit code.

    The child shares this console, so Ctrl-C and Ctrl-Break reach it, and this
    wrapper ignores both: it returns only once the child has finished. A job
    that kills on close takes the child down if the wrapper is terminated."""
    for number in (signal.SIGINT, signal.SIGBREAK):
        signal.signal(number, signal.SIG_IGN)
    return wait(Job(kill_on_close=True).start(argv, 0))


def wait(process):
    """Popen.wait; on Windows in slices, so the main thread still runs signal handlers."""
    if WINDOWS:
        while not wait_exit(process.pid, 1):
            pass
    return process.wait()


def group_members(pgid):
    """Live members of a process group; Windows knows its own jobs, and otherwise only the leader."""
    if not WINDOWS:
        rows = subprocess.check_output(['ps', '-axo', 'pid=,pgid=,stat='], text=True).splitlines()
        return [int(pid) for row in rows if row.strip() for pid, group, state in (row.split(),)
                if int(group) == pgid and not state.startswith('Z')]
    if pgid in jobs:
        return jobs[pgid].members()
    return [pgid] if alive(pgid) else []


def signal_group(pgid, sig):
    if not WINDOWS:
        os.killpg(pgid, sig)
        return
    job = jobs.get(pgid)
    if job is None:
        raise ProcessLookupError(f'no owned process group {pgid}')
    # Only the members alive now receive it; an earlier exit keeps its own code.
    members = job.members()
    if sig == SIGKILL:
        job.record(sig, members)
        job.kill()
        return
    try:
        os.kill(pgid, signal.CTRL_BREAK_EVENT)
    except OSError:
        # Windows may refuse a break once the leader has exited; the members that
        # outlive this request are left for the caller's SIGKILL, as on POSIX.
        return
    job.record(sig, members)


# How long a Windows child outside its own group has to exit by itself before a
# gentle signal, which Windows cannot deliver to it alone, becomes TerminateProcess.
GRACE = .5


def signal_process(process, sig):
    """os.kill for one child; Windows records the signal so exit_status can report it."""
    if not WINDOWS:
        os.kill(process.pid, sig)
        return
    if sig != SIGKILL and wait_exit(process.pid, GRACE):
        return
    if hasattr(process, '_job'):
        process._job.record(sig, [process.pid])
    try:
        _winapi.TerminateProcess(int(process._handle), sig)
    except PermissionError:
        if process.poll() is None:
            raise


def terminate(process):
    """SIGTERM a child without polling it, so its exit status stays unreaped."""
    if not WINDOWS:
        os.kill(process.pid, signal.SIGTERM)
    elif getattr(process, '_own_group', False):
        signal_group(process.pid, signal.SIGTERM)
    else:
        signal_process(process, signal.SIGTERM)


def forward(process, number):
    """Pass a received SIGINT or SIGTERM on to a child that has its own group."""
    if WINDOWS:
        terminate(process)
    else:
        process.send_signal(number)


def group_alive(pgid):
    if not WINDOWS:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return False
        return True
    return bool(group_members(pgid))


def process_group(pid):
    """Windows: a group is identified by its leader, as with setsid()."""
    return pid if WINDOWS else os.getpgid(pid)


def alive(pid):
    if not WINDOWS:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    try:
        handle = open_process(pid, SYNCHRONIZE)
    except ProcessLookupError:
        return False
    try:
        return k32.WaitForSingleObject(handle, 0) != 0
    finally:
        k32.CloseHandle(handle)


def wait_exit(pid, timeout):
    """Wait for a child to exit without reaping it; a Windows PID stays reserved while Popen holds its handle."""
    try:
        handle = open_process(pid, SYNCHRONIZE)
    except ProcessLookupError as error:
        raise ChildProcessError(str(error)) from None
    try:
        # In slices, so the main thread still runs signal handlers while it waits.
        deadline = time.monotonic()+timeout
        while k32.WaitForSingleObject(handle, int(min(.05, max(0, deadline-time.monotonic()))*1000)):
            if time.monotonic() >= deadline:
                return False
        return True
    finally:
        k32.CloseHandle(handle)


def exit_status(process):
    """A reaped child's returncode with signal deaths negative, as POSIX reports them.

    Windows has only exit codes. A kill the bench made leaves the signal number
    as the code, which counts as that signal only if the bench sent it; an
    unhandled console break leaves STATUS_CONTROL_C_EXIT."""
    return signalled(process, process.returncode) if WINDOWS else process.returncode


def signalled(process, code):
    if code is None:
        return None
    sent = getattr(getattr(process, '_job', None), 'sent', {}).get(process.pid, ())
    if code == CONTROL_C_EXIT:
        return -signal.SIGTERM if signal.SIGTERM in sent else -signal.SIGINT
    return -code if code in sent else code


def unreaped_status(process):
    """exit_status of an exited child, leaving it unreaped for retirement."""
    if WINDOWS:
        # Not poll(): a returncode would mark the child reaped before its group is retired.
        code = _winapi.GetExitCodeProcess(int(process._handle))
        return None if code == _winapi.STILL_ACTIVE else signalled(process, code)
    end = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
    return -end.si_status if end and end.si_code == os.CLD_KILLED else None


def cpu_method():
    """How a reaped child's CPU receipt is taken, or None where it cannot be."""
    return 'wait4' if hasattr(os, 'wait4') else 'job-accounting' if WINDOWS else None


def reaped(process):
    """After a Windows wait, the job's accounting is the wait4 receipt: the process and every descendant."""
    job = getattr(process, '_job', None)
    if job is not None:
        process._cpu_usage = job.usage()
        jobs.pop(process.pid, None)
        job.close()


def start_identity(pid):
    """A start time that tells a PID's owner from a later reuse of the number."""
    if not WINDOWS:
        return subprocess.check_output(['ps', '-p', str(pid), '-o', 'lstart='], text=True).strip()
    try:
        handle = open_process(pid, QUERY)
    except ProcessLookupError:
        return None
    try:
        times = [W.FILETIME() for _ in range(4)]
        check(k32.GetProcessTimes(handle, *map(ctypes.byref, times)), 'GetProcessTimes')
        return str(times[0].dwHighDateTime << 32 | times[0].dwLowDateTime)
    finally:
        k32.CloseHandle(handle)


def try_lock(file):
    """Hold an exclusive lock for the life of the open file, or raise BlockingIOError.

    Both locks die with their holder. msvcrt locks are mandatory, so Windows
    locks a byte far past any content the file will ever have."""
    if not WINDOWS:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    fd = file.fileno()
    position = os.lseek(fd, 0, os.SEEK_CUR)
    os.lseek(fd, 1 << 30, os.SEEK_SET)
    try:
        # Windows releases a dead holder's lock a moment after its exit.
        for attempt in range(10):
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return
            except OSError as error:
                if attempt == 9:
                    raise BlockingIOError(error.errno, 'file is locked') from None
                time.sleep(.1)
    finally:
        os.lseek(fd, position, os.SEEK_SET)


def limit_file_size(bound):
    resource.setrlimit(resource.RLIMIT_FSIZE, (bound, bound))


def limit_self(*, memory, file_size):
    """Bound this process's memory and file size, returning what the receipt should add.

    Windows bounds committed memory with a job; it has no file-size limit, so the
    receipt says that limit is not enforced. POSIX receipts are unchanged."""
    if not WINDOWS:
        if memory:
            resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        resource.setrlimit(resource.RLIMIT_FSIZE, (file_size, file_size))
        return {}
    if memory:
        # The limit binds the process, not the handle, so the job can close at once.
        job = Job(kill_on_close=False, memory=memory)
        try:
            check(k32.AssignProcessToJobObject(job.handle, _winapi.GetCurrentProcess()), 'AssignProcessToJobObject')
        finally:
            job.close()
    return dict(resource_limits=dict(
        memory=dict(bytes=memory, enforced=True, method='job process commit limit') if memory else None,
        file_size=dict(bytes=file_size, enforced=False, reason='not enforced on this platform')))


def replay(sig):
    """Deliver a deferred signal to this process.

    Windows raise() under SIG_DFL exits with code 3; a break left to the console's
    default handler ends the process with STATUS_CONTROL_C_EXIT, which the bench
    reads as the termination it requested."""
    if WINDOWS and sig in TERMINATION and signal.getsignal(sig) == signal.SIG_DFL:
        # os._exit takes a C int; the code is a DWORD.
        os._exit(CONTROL_C_EXIT - (1 << 32))
    signal.raise_signal(sig)


def fsync_file(path):
    """fsync a file by path. Windows flushes only through a writable handle, so a
    read-only file is made writable for the flush and then restored."""
    if not WINDOWS:
        with open(path, 'rb') as stream:
            os.fsync(stream.fileno())
        return
    mode = os.stat(path).st_mode
    if not mode & stat.S_IWRITE:
        os.chmod(path, mode | stat.S_IWRITE)
    try:
        with open(path, 'ab') as stream:
            os.fsync(stream.fileno())
    finally:
        if not mode & stat.S_IWRITE:
            os.chmod(path, mode)


def fsync_directory(path):
    """Commit a directory's entries; Windows flushes a directory through a backup-semantics handle.

    FILE_APPEND_DATA (add-subdirectory, on a directory) is enough to flush, and
    unlike GENERIC_WRITE a standard user holds it on a drive root."""
    if not WINDOWS:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        return
    handle = k32.CreateFileW(str(path), 0x4, 7, None, 3, 0x02000000, None)
    if handle == INVALID:
        raise ctypes.WinError(ctypes.get_last_error(), f'open directory {path}')
    try:
        check(k32.FlushFileBuffers(handle), f'flush directory {path}')
    finally:
        k32.CloseHandle(handle)


def unblock(stream):
    """Make a child's stdin non-blocking. Windows refuses to switch a pipe while its reader waits,
    so spawn switched it before the child ran, and a second request must not ask again."""
    if os.get_blocking(stream.fileno()):
        os.set_blocking(stream.fileno(), False)


def read_some(stream, count, timeout):
    """At most count bytes from a pipe within timeout: b'' at EOF, None if nothing came.
    Windows anonymous pipes have no waitable readiness, so a Pump drains each one."""
    if not WINDOWS:
        return os.read(stream.fileno(), count) if select.select([stream], [], [], timeout)[0] else None
    with _pumps_lock:
        pump = _pumps.get(stream)
        if pump is None:
            pump = _pumps[stream] = Pump(stream.fileno())
    return pump.take(count, timeout)


def release(stream):
    """Stop a retired stream's pump, which a grandchild holding the pipe open would keep alive."""
    if not WINDOWS or stream is None:
        return
    with _pumps_lock:
        pump = _pumps.pop(stream, None)
    if pump is not None:
        pump.stop()


class Pump:
    """A daemon thread reads a pipe through its own descriptor until EOF or a broken pipe;
    readers wait on a condition, a kernel wait with an exact deadline. A read fault reaches
    the reader once the buffer is drained."""
    def __init__(self, fd):
        self.fd = os.dup(fd)
        self.buffer, self.ended, self.error, self.stopped = bytearray(), False, None, False
        self.ready = threading.Condition()
        self.thread = threading.Thread(target=self.drain, name=f'pump-{fd}', daemon=True)
        self.thread.start()

    def drain(self):
        try:
            while chunk := os.read(self.fd, 1 << 16):
                with self.ready:
                    if self.stopped:
                        break
                    self.buffer += chunk
                    self.ready.notify_all()
        except BrokenPipeError:
            pass
        except OSError as exc:
            if not self.stopped:
                self.error = exc
        finally:
            os.close(self.fd)
            with self.ready:
                self.ended = True
                self.ready.notify_all()

    def take(self, count, timeout):
        deadline = time.monotonic()+timeout
        with self.ready:
            while not (self.buffer or self.ended):
                left = deadline-time.monotonic()
                if left <= 0:
                    return None
                # A Windows lock wait ignores signals; short waits let a pending handler run.
                self.ready.wait(min(left, .05))
            if not self.buffer and self.error:
                raise self.error
            chunk = bytes(self.buffer[:count])
            del self.buffer[:count]
            return chunk

    def stop(self, timeout=1):
        """Cancel the blocked read and drop the buffer. A read may start just after a cancel, so cancel until it ends."""
        with self.ready:
            self.stopped = True
            self.buffer.clear()
        thread = k32.OpenThread(0x1, False, self.thread.native_id)
        try:
            deadline = time.monotonic()+timeout
            while self.thread.is_alive() and time.monotonic() < deadline:
                k32.CancelSynchronousIo(thread)
                self.thread.join(.01)
        finally:
            k32.CloseHandle(thread)


_pumps = weakref.WeakKeyDictionary()
_pumps_lock = threading.Lock()


def writable(stream, timeout):
    """select() for one pipe; a non-blocking Windows pipe write reports a full pipe itself."""
    if not WINDOWS:
        return bool(select.select([], [stream], [], timeout)[1])
    return True


def pipe_full():
    """A non-blocking Windows pipe write of 0 bytes means full, not closed: wait a moment."""
    if not WINDOWS:
        return False
    time.sleep(.001)
    return True


def remove(path):
    """unlink(missing_ok=True) of a published artifact; Windows refuses to delete a read-only file."""
    if WINDOWS:
        try:
            os.chmod(path, 0o644)
        except FileNotFoundError:
            return
    Path(path).unlink(missing_ok=True)
