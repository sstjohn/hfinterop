# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded private-pipe IPC and owned process-group cleanup."""

import json
import os
from pathlib import Path
import select
import signal
import struct
import subprocess
import time
from ardop.limits import REQUEST_LINE_BYTES, RESPONSE_BYTES, PCM_BLOCK_BYTES, json_bytes
from interop_ipc import (
    retire_process,
    parent_death,
    wait_unreaped,
    defer_termination,
    child_signals,
)


class Process:
    def __init__(self, argv, log, *, env=None, cwd=None, timeout=60, own_group=None,
                 request_limit=REQUEST_LINE_BYTES):
        self.request_limit = request_limit
        self.timeout = timeout
        self.closed = False
        self.cleanup_result = None
        self.cleanup_status = "unknown"
        self.cleanup_error = None
        own_group = os.environ.get('HFINTEROP_GROUP_WORKER') != '1' if own_group is None else own_group
        self.own_group = own_group
        self.write_chunk = None
        parent = os.getpid()
        self.p = None
        try:
            with defer_termination() as previous:

                def prepare_child():
                    parent_death(parent)
                    child_signals(previous)

                with open(log, "wb") as stderr:
                    self.p = subprocess.Popen(
                        argv,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=stderr,
                        env=env,
                        cwd=cwd,
                        close_fds=True,
                        start_new_session=own_group,
                        bufsize=0,
                        preexec_fn=prepare_child,
                    )
                os.set_blocking(self.p.stdin.fileno(), False)
                os.set_blocking(self.p.stdout.fileno(), False)
        except BaseException as exc:
            if self.p is not None:
                try:
                    self.close()
                    exc.cleanup_status = "ok"
                except Exception as cleanup:
                    exc.cleanup_status = "failed"
                    exc.add_note(f"constructor cleanup failed: {cleanup}")
            raise

    def request(self, request, pcm=b"", size=0):
        deadline = time.monotonic() + self.timeout
        try:
            if len(pcm) > PCM_BLOCK_BYTES:
                raise ValueError('invalid interval' if request['op'] == 'barrier' else 'invalid input')
            if not 0 <= size <= PCM_BLOCK_BYTES:
                raise ValueError('invalid pull')
            line = json_bytes(request, self.request_limit - 1, 'oversized request')
            out = memoryview(line + b'\n' + pcm)
            while out:
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([], [self.p.stdin], [], left)[1]:
                    raise TimeoutError("IPC write stall")
                n = os.write(
                    self.p.stdin.fileno(),
                    out[: self.write_chunk] if self.write_chunk else out,
                )
                out = out[n:]
            n = struct.unpack("<I", self.read(4, deadline))[0]
            if n > RESPONSE_BYTES:
                raise ValueError("oversized station response")
            reply = json.loads(self.read(n, deadline))
            audio = self.read(size, deadline) if size else b""
            if not reply.get("barrier_complete"):
                raise RuntimeError("station barrier incomplete")
            return reply, audio
        except BaseException as exc:
            try:
                self.close()
            except Exception as cleanup:
                exc.add_note(f"IPC cleanup failed: {cleanup}")
            exc.cleanup_status = self.cleanup_status
            exc.cleanup_result = self.cleanup_result
            raise

    def read(self, n, deadline):
        out = bytearray()
        while len(out) < n:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([self.p.stdout], [], [], left)[0]:
                raise TimeoutError("IPC read stall")
            b = os.read(self.p.stdout.fileno(), n - len(out))
            if not b:
                raise EOFError("station process exited")
            out.extend(b)
        return bytes(out)

    @defer_termination()
    def close(self):
        if not self.closed:
            self.closed = True
            errors = []
            cleanup = dict(error=None, live_processes=1)
            try:
                try:
                    self.p.stdin.close()
                except OSError as exc:
                    errors.append(str(exc))
                if self.p.returncode is None:
                    wait_unreaped(self.p.pid, 5)
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(str(exc))
            try:
                cleanup = retire_process(self.p, own_group=self.own_group)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                errors.append(str(exc))
            finally:
                for stream in (self.p.stdin, self.p.stdout):
                    try:
                        stream.close()
                    except OSError as exc:
                        errors.append(str(exc))
            if cleanup['error']:
                errors.append(cleanup['error'])
            if cleanup['live_processes']:
                errors.append('worker process survived cleanup')
            self.cleanup_result = dict(cleanup, returncode=self.p.returncode, error='; '.join(errors) or None)
            self.cleanup_status = 'failed' if errors else 'ok'
            if errors:
                self.cleanup_error = RuntimeError(self.cleanup_result['error'])
                self.cleanup_error.cleanup_status = self.cleanup_status
                self.cleanup_error.cleanup_result = self.cleanup_result
        if self.cleanup_error is not None:
            raise self.cleanup_error
        return self.cleanup_result

    def close_checked(self):
        """Use at qualification boundaries after the protocol observation."""
        self.close()
        if self.p.returncode != 0:
            raise RuntimeError(f'worker exited with status {self.p.returncode}')
