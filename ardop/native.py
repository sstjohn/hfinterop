# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native libraries loaded only in isolated selected-kit worker processes."""

import ctypes as C
import numpy as np
from ardop.audio import pcm16
from ardop.limits import COMMAND_BYTES
from ardop.m0lte_capacity import CAPACITY as M0LTE_CAPACITY


def command_capacity(lib):
    lib.bench_command_capacity.argtypes = []
    lib.bench_command_capacity.restype = C.c_size_t
    capacity = int(lib.bench_command_capacity())
    if capacity < 1:
        raise ValueError("invalid native command capacity")
    return capacity


class ArdopB:
    surface = "native-host-parser"

    def __init__(self, library):
        self.lib = C.CDLL(str(library))
        # The bridge capacity includes its NUL; host framing consumes the CR.
        self.command_limit = (command_capacity(self.lib) - 1
                              if hasattr(self.lib, "bench_command_capacity") else COMMAND_BYTES)
        signatures = {
            "bench_init": ([], C.c_int),
            "bench_events": ([], C.c_char_p),
            "bench_clear": ([], None),
            "bench_host": ([C.c_char_p, C.c_uint64], None),
            "bench_data": ([C.c_void_p, C.c_size_t, C.c_uint64], None),
            "bench_rx": ([C.c_void_p, C.c_size_t, C.c_uint64], None),
            "bench_complete": ([C.c_uint64], None),
            "bench_timer": ([C.c_uint64], None),
            "bench_tx": ([C.c_void_p, C.c_size_t], C.c_size_t),
            "bench_due": ([], C.c_uint64),
            "bench_frame_type": ([], C.c_int),
        }
        if hasattr(self.lib, "bench_ready"):
            signatures["bench_ready"] = ([], C.c_int)
        if hasattr(self.lib, "bench_flow"):
            signatures["bench_flow"] = ([C.c_int], C.c_size_t)
        if hasattr(self.lib, "bench_admitted"):
            signatures["bench_admitted"] = ([], C.c_size_t)
        for name, (arguments, returns) in signatures.items():
            function = getattr(self.lib, name)
            function.argtypes, function.restype = arguments, returns
        self.clips = 0
        if self.lib.bench_init():
            raise RuntimeError("native initialization failed")

    def flow(self):
        if not hasattr(self.lib, "bench_flow"):
            return None
        state = dict(zip(("host_pending", "native_arq", "native_free", "encoded_storage"),
                         (int(self.lib.bench_flow(i)) for i in range(4))))
        if hasattr(self.lib, "bench_admitted"):
            state["admitted"] = int(self.lib.bench_admitted())
        return state

    def next_event(self):
        due = self.lib.bench_due()
        return None if due == 2**64 - 1 else int(due) * 4

    def frame_type(self):
        return self.lib.bench_frame_type()

    def ready(self):
        return (
            bool(self.lib.bench_ready()) if hasattr(self.lib, "bench_ready") else True
        )

    def events(self):
        data = self.lib.bench_events().decode("ascii").splitlines()
        self.lib.bench_clear()
        return data

    def host(self, command, at):
        self.lib.bench_host(command.encode("ascii"), at // 4)

    def data(self, data, at):
        self.lib.bench_data(data, len(data), at // 4)

    def rx(self, samples, at):
        samples, clips = pcm16(samples)
        self.clips += clips
        self.lib.bench_rx(samples.ctypes.data, len(samples), at // 4)

    def timer(self, at):
        self.lib.bench_timer(at // 4)

    def complete(self, at):
        self.lib.bench_complete(at // 4)

    def output(self, n):
        samples = np.zeros(n, dtype="<i2")
        self.lib.bench_tx(samples.ctypes.data, n)
        return samples.astype(float) / 32768


class M0LTE:
    combined_step = True
    capacity = M0LTE_CAPACITY
    request_limit = 32*capacity+4096
    surface = "native-host-parser"

    def __init__(self, artifact):
        from ardop.ipc import Process
        from ardop.sources import cache
        from pathlib import Path
        import os

        self.process = Process(
            [
                os.environ.get(
                    "HFINTEROP_DOTNET", str(cache() / "dotnet-10.0.107/dotnet")
                ),
                str(artifact),
            ],
            Path.cwd() / "managed.log",
            own_group=False,
            request_limit=self.request_limit,
        )
        self.at = 0
        self.previous = 0
        self.samples = np.array([])
        self.hosts = []
        self.staged_bytes = 0
        self.lines = []
        self.clips = 0
        self.due = None
        self.ft = 0
        self.native_flow = dict(host_pending=0, native_arq=0, native_free=self.capacity,
                                admitted=0, encoded_storage=0)
        try:
            reply, _ = self.process.request(dict(op='limits'))
            if reply['events'] != [f'CAPACITY {self.capacity}']:
                raise ValueError('compiled M0LTE bench capacity differs')
        except BaseException:
            self.process.close_checked()
            raise

    def flow(self):
        state = dict(self.native_flow)
        state["host_pending"] += self.staged_bytes
        state["native_free"] -= self.staged_bytes
        return state

    def fixture(self, frame, blob):
        reply, _ = self.process.request(dict(op='admit-fixture', frame=frame, hex=blob.hex()))
        self.lines.extend(reply['events'])
        self.ft = frame
        return int(next(e[8:] for e in reply['events'] if e.startswith('FIXTURE ')))

    def complete(self, at):
        self.at = at

    def rx(self, samples, at):
        self.samples = np.asarray(samples, float)

    def host(self, command, at):
        if len(command) > COMMAND_BYTES:
            raise ValueError('command too long')
        if len(self.hosts) >= self.capacity + 4096:
            raise ValueError('oversized request')
        self.hosts.append(dict(kind="command", hex=command.encode().hex()))

    def data(self, data, at):
        if len(data) > self.native_flow['native_free'] - self.staged_bytes:
            raise ValueError('native ARQ capacity exceeded')
        if len(self.hosts) >= self.capacity + 4096:
            raise ValueError('oversized request')
        self.hosts.append(dict(kind="data", hex=data.hex()))
        self.staged_bytes += len(data)

    def timer(self, at):
        n = at - self.previous
        if n < 0 or n > 480 or n % 4:
            raise ValueError('invalid interval')
        raw = np.zeros(n, dtype="<f8")
        raw[: len(self.samples)] = self.samples
        reply, _ = self.process.request(
            dict(op="barrier", at=at, n=n, host=self.hosts), raw.tobytes()
        )
        offered = sum(len(bytes.fromhex(h["hex"])) for h in self.hosts if h["kind"] == "data")
        if reply['flow']['admitted'] - self.native_flow['admitted'] != offered:
            raise ValueError("combined native parser admission differs")
        self.native_flow = reply['flow']
        self.due = reply.get("next_boundary")
        self.lines.extend(reply["events"])
        self.previous = at
        self.samples = np.array([])
        self.hosts = []
        self.staged_bytes = 0
        for line in reply["events"]:
            if line.startswith("TXBEGIN "):
                self.ft = int(line[8:], 16)

    def output(self, n):
        reply, pcm = self.process.request(dict(op="pull", n=n * 4), size=n * 8)
        self.lines.extend(reply["events"])
        return np.frombuffer(pcm, "<f8")

    def events(self):
        lines, self.lines = self.lines, []
        return lines

    def next_event(self):
        return self.due

    def frame_type(self):
        return self.ft
