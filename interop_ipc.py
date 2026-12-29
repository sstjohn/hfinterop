# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded pipe I/O and process ownership, independent of station protocols."""
from contextlib import contextmanager, nullcontext
from contextlib import ExitStack
import os
import signal
import subprocess
import time
import threading
import tempfile

import portable
from portable import SIGKILL, TERMINATION, WINDOWS


# Far beyond any scheduling delay, far short of a laptop's sleep.
SUSPENSION_SECONDS = 10


class HostSuspended(TimeoutError):
    """A watchdog that fired because the host stopped running this process, as a sleeping laptop freezes its VM."""


def clock_offset():
    return time.time() - time.monotonic()


def suspension(offset, deadline=None):
    """Why the host evidently stopped this process during a wait begun at clock
    `offset`, or None.

    Resuming corrects the guest's wall clock, moving it apart from the monotonic
    one. A select-timed `deadline` also counts when it passed long before this
    process ran again; elsewhere a late check is only a slow step."""
    drift = abs(clock_offset() - offset)
    late = 0 if deadline is None else time.monotonic() - deadline
    if late > SUSPENSION_SECONDS:
        return f'host suspension: deadline passed {late:.0f} s before this process ran'
    if drift > SUSPENSION_SECONDS:
        return f'host suspension: wall clock moved {drift:.0f} s apart from monotonic'
    return None


def watchdog(reason, offset, deadline=None):
    found = suspension(offset, deadline)
    return HostSuspended(f'{reason} across a {found}') if found else TimeoutError(reason)


def live_group_members(pgid):
    """Live members only: an unreaped leader reserves the group identity."""
    return portable.group_members(pgid)


def wait_unreaped(pid, timeout):
    if WINDOWS:
        return portable.wait_exit(pid, timeout)
    deadline = time.monotonic() + timeout
    while True:
        event = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if event is not None and event.si_pid:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(.02, remaining))


def reap_worker(process, *, timeout):
    if not hasattr(os, 'wait4'):
        process.wait(timeout=timeout)
        portable.reaped(process)
        return
    if not wait_unreaped(process.pid, timeout):
        raise subprocess.TimeoutExpired(process.args, timeout)
    _, status, usage = os.wait4(process.pid, 0)
    process.returncode = os.waitstatus_to_exitcode(status)
    process._cpu_usage = usage


@contextmanager
def defer_termination():
    """Defer cancellation until a bounded ownership/publication section exits.

    A thread mask alone cannot protect the main thread's Python execution:
    an unmasked background thread can receive a process-directed signal and
    schedule its Python handler in the main thread. Record signals there,
    including in nested sections, and replay them after restoring the policy.
    Worker-thread sections retain local masking; process-wide protection must
    be entered by the main thread around cleanup and publication.
    """
    # Windows has no signal masks; its handlers always run in the main thread.
    masked = not WINDOWS
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, set()) if masked else set()
    pending = set()

    def record(signum, frame):
        pending.add(signum)

    try:
        with ExitStack() as restore:
            # Register restoration before blocking: even interrupted entry must
            # restore the mask. Restore every handler even if a signal interrupts
            # one of the restoration callbacks.
            if masked:
                restore.callback(signal.pthread_sigmask, signal.SIG_SETMASK, previous)
                signal.pthread_sigmask(signal.SIG_BLOCK, {*TERMINATION, signal.SIGINT})
            if threading.current_thread() is threading.main_thread():
                for sig in (*TERMINATION, signal.SIGINT):
                    restore.callback(signal.signal, sig, signal.getsignal(sig))
                    signal.signal(sig, record)
            # New threads inherit the blocked mask; existing unmasked threads
            # can only schedule the recording handler in the main thread.
            yield previous
    finally:
        for sig in sorted(pending):
            portable.replay(sig)


@defer_termination()
def retire_process(process, *, own_group=True, grace=2, reap=None):
    """Complete signals and membership checks before releasing the leader PID."""
    portable.release(getattr(process, 'stdout', None))
    if hasattr(process, '_retirement_result'):
        return process._retirement_result
    if process.returncode is not None:
        result = dict(error='worker reaped before group retirement; ownership cannot be verified', live_processes=1)
        process._retirement_result = result
        return result
    error = None
    survivors = True
    try:
        # A non-reaping check establishes that this child still reserves its PID.
        wait_unreaped(process.pid, 0)
    except ChildProcessError:
        result = dict(error='worker reaped unexpectedly; ownership cannot be verified', live_processes=1)
        process._retirement_result = result
        return result
    def members():
        if own_group:
            return live_group_members(process.pid)
        return [] if wait_unreaped(process.pid, 0) else [process.pid]
    def send(sig):
        nonlocal error
        try:
            if own_group:
                portable.signal_group(process.pid, sig)
            else:
                portable.signal_process(process, sig)
        except ProcessLookupError:
            pass
        except PermissionError as exc:
            # macOS can return EPERM when the last eligible member exits
            # between enumeration and killpg. Verify while the leader PID is reserved.
            if not (wait_unreaped(process.pid, 0) and not members()):
                error = f'process signal denied: {exc}'
    try:
        remaining = members()
        for sig, budget in ((signal.SIGTERM, grace), (SIGKILL, 5)):
            if not remaining:
                break
            if sig == SIGKILL:
                error = error or 'worker left a live process group'
            send(sig)
            deadline = time.monotonic()+budget
            while remaining and time.monotonic() < deadline:
                time.sleep(.02)
                remaining = members()
        survivors = bool(remaining)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        error = f'process cleanup could not be verified: {exc}'
        send(SIGKILL)
    finally:
        # No PID or process-group operations after this reap.
        try:
            (reap or reap_worker)(process, timeout=5)
        except subprocess.TimeoutExpired:
            survivors = True
            error = error or 'worker still running after cleanup'
    process._retirement_result = dict(error=error, live_processes=int(survivors))
    return process._retirement_result


class OwnedPipes:
    """Own an adapter from spawn through bounded, repeatable group retirement.

    Callers defer termination through construction and ExitStack registration,
    and keep cancellation active until every registered owner has closed.
    """
    eof_grace = .5

    def __init__(self, argv, log, *, env=None, cwd=None, timeout=30):
        self.timeout, self._closed = timeout, False
        self.own_group = os.environ.get('HFINTEROP_GROUP_WORKER') != '1'
        self.cleanup_status, self.cleanup_result = 'unknown', None
        self.process = None
        parent = os.getpid()
        try:
            with defer_termination() as previous:
                def prepare():
                    parent_death(parent)
                    child_signals(previous)
                with (nullcontext(log) if hasattr(log, 'write') else open(log, 'wb')) as console:
                    self.process = portable.spawn(list(map(str, argv)), stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=console, bufsize=0, env=env, cwd=cwd,
                        own_group=self.own_group, prepare=prepare)
        except BaseException:
            if self.process is not None:
                self.close()
            raise

    @defer_termination()
    def close(self):
        if self._closed:
            return self.cleanup_result
        self._closed = True
        errors = []
        try:
            try:
                self.process.stdin.close()
            except OSError as exc:
                errors.append(str(exc))
            if self.process.returncode is None:
                wait_unreaped(self.process.pid, getattr(self, 'eof_grace', .5))
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(str(exc))
        try:
            cleanup = retire_process(self.process, own_group=self.own_group)
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            cleanup = dict(error=str(exc), live_processes=1)
        for stream in (self.process.stdin, self.process.stdout):
            try:
                stream.close()
            except OSError as exc:
                errors.append(str(exc))
        errors.extend(filter(None, (cleanup['error'], 'worker process survived cleanup' if cleanup['live_processes'] else None)))
        self.cleanup_result = dict(cleanup, returncode=self.process.returncode, error='; '.join(errors) or None)
        self.cleanup_status = 'failed' if errors else 'ok'
        return self.cleanup_result


def worker_evidence(endpoint):
    """Qualification requires both successful retirement and successful exit."""
    return dict(endpoint.cleanup_result or {}, cleanup_status=endpoint.cleanup_status,
                returncode=endpoint.process.returncode)


def worker_ok(worker):
    return (worker.get('returncode') == 0 and not worker.get('error')
            and not worker.get('live_processes') and worker.get('cleanup_status', 'ok') == 'ok')


def run_command(argv, *, check=False, capture_output=False, text=False, timeout=600,
                stdout=None, stderr=None, input=None, env=None, cwd=None, **kwargs):
    """Run a one-shot worker without reaping its leader before group retirement.

    Temporary files drain captured output without communicate()/poll() releasing
    the ownership reservation. Nested commands remain in their supervisor group.
    """
    command = list(map(str, argv))
    own_group = os.environ.get('HFINTEROP_GROUP_WORKER') != '1'
    environment = dict(os.environ if env is None else env)
    environment.update({name: '1' for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS',
        'MKL_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS', 'BLIS_NUM_THREADS',
        'NUMBA_NUM_THREADS', 'RAYON_NUM_THREADS')})
    environment['HFINTEROP_GROUP_WORKER'] = '1'
    process = None
    with cancellation(), ExitStack() as resources:
        if capture_output:
            if stdout is not None or stderr is not None:
                raise ValueError('capture_output conflicts with stdout/stderr')
            stdout = stderr = subprocess.PIPE
        captures = {}
        outputs = dict(stdout=stdout, stderr=stderr)
        for name, stream in outputs.items():
            if stream == subprocess.PIPE:
                captures[name] = resources.enter_context(tempfile.TemporaryFile(dir=cwd))
                outputs[name] = captures[name]
        parent = os.getpid()
        timed_out = False
        try:
            with defer_termination() as previous:
                def prepare():
                    parent_death(parent)
                    child_signals(previous)
                process = portable.spawn(command, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                    env=environment, cwd=cwd, own_group=own_group, prepare=prepare,
                    **outputs, **kwargs)
            if input is not None:
                blob = input.encode() if isinstance(input, str) else input
                write_all(process.stdin, blob, timeout=timeout)
                process.stdin.close()
            timed_out = not wait_unreaped(process.pid, timeout)
        finally:
            if process is not None:
                cleanup = retire_process(process, own_group=own_group)
                if process.stdin is not None:
                    process.stdin.close()
        captured = {}
        for name, stream in captures.items():
            stream.seek(0)
            value = stream.read()
            # As text=True would: Windows children end lines with os.linesep.
            captured[name] = value.decode().replace(os.linesep, '\n') if text else value
        result = subprocess.CompletedProcess(command, process.returncode,
            captured.get('stdout'), captured.get('stderr'))
        result.cleanup = cleanup
        if cleanup['error'] or cleanup['live_processes']:
            error = RuntimeError(f'worker cleanup failed: {cleanup}')
            error.cleanup_result = cleanup
            raise error
        if timed_out:
            raise subprocess.TimeoutExpired(command, timeout, output=result.stdout, stderr=result.stderr)
        if check:
            result.check_returncode()
        return result



def parent_death(expected_parent):
    """Linux kills the worker after abrupt parent loss, including the spawn race."""
    import sys
    if sys.platform != 'linux':
        return
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(1, SIGKILL, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'cannot set worker parent-death signal')
    if os.getppid() != expected_parent:
        os._exit(125)


def read_exact(pipe, n, timeout=30, *, deadline=None):
    end, chunks, offset = deadline if deadline is not None else time.monotonic() + timeout, [], clock_offset()
    while n:
        left = end - time.monotonic()
        chunk = portable.read_some(pipe, n, left) if left > 0 else None
        if chunk is None:
            raise watchdog('adapter did not reply', offset, end)
        if not chunk:
            raise EOFError('adapter exited mid-response')
        chunks.append(chunk)
        n -= len(chunk)
    return b''.join(chunks)


def write_all(pipe, blob, timeout=30, *, deadline=None):
    """Bound the complete write when an implementation stops reading stdin."""
    end, offset = deadline if deadline is not None else time.monotonic() + timeout, clock_offset()
    fd = pipe.fileno()
    # Windows refuses to switch a pipe while its reader waits, so switch only a blocking one.
    blocking = os.get_blocking(fd)
    if blocking:
        os.set_blocking(fd, False)
    try:
        remaining = memoryview(blob)
        while remaining:
            left = end - time.monotonic()
            if left <= 0 or not portable.writable(pipe, max(0, left)):
                raise watchdog('adapter did not consume its request', offset, end)
            try:
                written = os.write(fd, remaining)
            except BlockingIOError:
                portable.pipe_full()
                continue
            if not written:
                if portable.pipe_full():
                    continue
                raise EOFError('adapter stopped consuming its request')
            remaining = remaining[written:]
    finally:
        if blocking:
            os.set_blocking(fd, True)




def child_signals(previous):
    """Workers have their own signal policy and must remain terminable."""
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_SETMASK, set(previous)-{signal.SIGTERM, signal.SIGINT})


@contextmanager
def cancellation():
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = {sig: signal.getsignal(sig) for sig in TERMINATION}
    cancelled = False
    def terminate(signum, frame):
        nonlocal cancelled
        if not cancelled:
            cancelled = True
            raise KeyboardInterrupt
    for sig in TERMINATION:
        signal.signal(sig, terminate)
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)

