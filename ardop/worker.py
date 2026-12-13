# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fresh private-pipe station; only PCM and sample-stamped host input cross it."""

import json
from enum import IntEnum
import os
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from interop_kit import CAPS

for cap in CAPS:
    os.environ[cap] = "1"
if os.getpriority(os.PRIO_PROCESS, 0) < 19:
    os.nice(19 - os.getpriority(os.PRIO_PROCESS, 0))
import faulthandler

faulthandler.enable()
import numpy as np
from ardop.audio import Convert
from ardop.host import Commands, Data
from ardop.native import ArdopB
from ardop.isolation import install_linux, audit, forbidden_command


def exact(n):
    out = bytearray()
    while len(out) < n:
        part = sys.stdin.buffer.read(n - len(out))
        if not part:
            raise EOFError("incomplete request")
        out.extend(part)
    return bytes(out)


def main():
    if len(sys.argv) != 3:
        raise ValueError("worker requires kit and prepared artifact")
    kit, artifact = sys.argv[1:]
    install_linux()
    audit()
    if kit in ("ardopb", "ardopcf"):
        station = ArdopB(artifact)
    elif kit == "besra":
        from ardop.besra import Besra

        station = Besra(artifact)
    elif kit == "m0lte":
        from ardop.native import M0LTE

        station = M0LTE(artifact)
    else:
        raise ValueError("unknown worker")
    try:
        levels = (
            json.loads(Path(os.environ["HFINTEROP_ARDOP_LEVELS"]).read_text())
            if "HFINTEROP_ARDOP_LEVELS" in os.environ
            else None
        )
        if kit == "besra":
            station.levels = levels
        worker = BoundaryWorker(station, kit, levels)
        for line in sys.stdin.buffer:
            if len(line) > 131072:
                raise ValueError("oversized request")
            req = json.loads(line)
            if req["op"] == "stop":
                break
            n = req.get("n", 0)
            heard = (
                exact(n * 8)
                if req["op"] == "barrier" or (req["op"] == "stage" and req["stage"] == "RX")
                else b""
            )
            response, pcm = worker.request(req, heard)
            blob = json.dumps(response, separators=(",", ":")).encode()
            sys.stdout.buffer.write(struct.pack("<I", len(blob)) + blob + pcm)
            sys.stdout.buffer.flush()
    finally:
        if hasattr(station, 'process'):
            station.process.close_checked()


class Stage(IntEnum):
    INITIAL = -1
    COMPLETE = 0
    TX_COMPLETE = 1
    RX = 2
    TIMERS = 3
    FROZEN = 4


class BoundaryWorker:
    """Separate sample stages for native entries that execute each verb inline.

    Native synchronous waits retain queued host offers. Parser admissions carry
    their own timestamps; acknowledging an offer never claims parser admission.
    A combined native step queues these inputs and executes once in TIMERS.
    Earlier acknowledgements confirm staging, not native parser admission.
    """

    def __init__(self, station, kit, levels=None):
        self.station, self.kit, self.levels = station, kit, levels
        self.up, self.down = Convert(), Convert()
        self.cmd, self.dat = Commands(), Data("to-modem")
        self.at = 0
        self.sequence = -1
        self.pending = []
        self.stage = Stage.INITIAL
        self.tx_end = 0
        self.rx_count = 0
        self.admitted_bytes = 0

    def host(self, items, admissions, *, dispatch=False):
        for item in items:
            if item["at"] != self.at or item["seq"] <= self.sequence:
                raise ValueError("host order differs")
            self.sequence = item["seq"]
            if item["kind"] == "command":
                for command in self.cmd.feed(bytes.fromhex(item["hex"])):
                    if forbidden_command(command):
                        raise ValueError("device/configuration command forbidden")
                    self.pending.append(
                        dict(
                            submitted_at=self.at,
                            seq=item["seq"],
                            kind="command",
                            command=command,
                        )
                    )
            elif item["kind"] == "data":
                for _, blob in self.dat.feed(bytes.fromhex(item["hex"])):
                    self.pending.append(
                        dict(
                            submitted_at=self.at,
                            seq=item["seq"],
                            kind="data",
                            blob=blob,
                        )
                    )
            else:
                raise ValueError("unsupported host event")
        if sum(len(p.get("blob", p.get("command", ""))) for p in self.pending) > 262144:
            raise RuntimeError("pending native host admission exceeds bound")
        if getattr(self.station, "combined_step", False) and not dispatch:
            return
        while self.pending and getattr(self.station, "ready", lambda: True)():
            candidate = self.pending[0]
            flow = getattr(self.station, "flow", lambda: None)()
            if candidate["kind"] == "data" and flow is not None and flow["native_free"] < len(candidate["blob"]):
                break
            item = self.pending.pop(0)
            entry = dict(
                at=self.at,
                submitted_at=item["submitted_at"],
                seq=item["seq"],
                kind=item["kind"],
            )
            if item["kind"] == "command":
                self.station.host(item["command"], self.at)
                entry["command"] = item["command"]
            else:
                self.station.data(item["blob"], self.at)
                entry["bytes"] = len(item["blob"])
                after = getattr(self.station, "flow", lambda: None)()
                accepted = (after["admitted"] - flow["admitted"]
                            if flow is not None and "admitted" in flow and not getattr(self.station, "combined_step", False) else len(item["blob"]))
                if accepted != len(item["blob"]):
                    raise ValueError("native parser admission differs from offered bytes")
                self.admitted_bytes += accepted
            admissions.append(entry)

    def request(self, req, raw=b""):
        op = req["op"]
        pcm = b""
        admissions = []
        ack = None
        if op == "flow":
            if req["at"] != self.at: raise ValueError("flow sample differs")
            ack = dict(op=op, at=self.at)
        elif op == "barrier":
            n = req["n"]
            end = req["at"]
            if end != self.at + n or n < 0 or n > 480 or n % 4:
                raise ValueError("invalid interval")
            heard = np.frombuffer(raw, "<f8")
            if len(heard) != n or not np.isfinite(heard).all():
                raise ValueError("invalid input")
            self.at = end
            self.station.complete(end)
            if n:
                self.station.rx(self.down.down(heard), end)
            self.host(req["host"], admissions, dispatch=True)
            self.station.timer(end)
        elif op == "stage":
            stage = req["stage"]
            end = req["at"]
            n = req.get("n", 0)
            index = Stage[stage.replace("-", "_")]
            if end % 4 or end < self.at or (end == self.at and index <= self.stage):
                raise ValueError("stage order differs")
            if stage == "COMPLETE":
                if (
                    end != self.tx_end
                    or end - self.at > 480
                    or self.stage not in (Stage.INITIAL, Stage.FROZEN)
                ):
                    raise ValueError("incomplete preceding barrier or consumption")
                self.rx_count = end - self.at
                self.at = end
            elif (
                end != self.at
                or (index == Stage.TIMERS and self.stage != Stage.RX)
                or (index < Stage.TIMERS and index != self.stage + 1)
            ):
                raise ValueError("missing preceding stage")
            if stage == "TX-COMPLETE":
                self.station.complete(end)
            if stage == "RX":
                heard = np.frombuffer(raw, "<f8")
                if (
                    n != self.rx_count
                    or n < 0
                    or n > 480
                    or n % 4
                    or len(heard) != n
                    or not np.isfinite(heard).all()
                ):
                    raise ValueError("invalid input")
                if n:
                    self.station.rx(self.down.down(heard), end)
            elif stage == "TIMERS":
                self.host([], admissions, dispatch=True)
                self.station.timer(end)
            self.stage = index
            ack = dict(op=op, at=end, stage=stage)
        elif op == "host":
            if self.stage != Stage.RX or req["at"] != self.at:
                raise ValueError("host outside admission stage")
            self.host(req["host"], admissions)
            ack = dict(op=op, at=self.at, seq=req["host"][0]["seq"])
        elif op == "sync":
            if req["at"] != self.at or self.stage != Stage.TIMERS:
                raise ValueError("incomplete sample stages")
            self.stage = Stage.FROZEN
            ack = dict(op=op, at=self.at)
        elif op == "pull":
            n = req["n"]
            if n <= 0 or n > 480 or n % 4:
                raise ValueError("invalid pull")
            if self.stage != Stage.INITIAL and (
                self.stage != Stage.FROZEN or self.tx_end != self.at
            ):
                raise ValueError("pull outside frozen interval")
            native = self.station.output(n // 4)
            self.tx_end = self.at + n
            if self.levels and self.kit != "besra":
                from ardop.levels import gain_for

                native = native * gain_for(self.levels, self.station.frame_type())
            pcm = np.asarray(self.up.up(native), "<f8").tobytes()
        else:
            raise ValueError("invalid operation")
        flow = getattr(self.station, "flow", lambda: None)()
        if flow is not None:
            flow.update(sample=self.at, admitted=self.admitted_bytes)
            reserved = sum(len(p.get("blob", b"")) for p in self.pending)
            # A partial wire frame owns payload credit before parser admission.
            # Its two-byte length prefix is transport overhead, not payload.
            reserved += max(0, len(self.dat.buffer)-2)
            flow["host_reserved"] = reserved
            flow["host_pending"] += reserved
            flow["native_free"] = max(0, flow["native_free"]-reserved)
        response = dict(
            at=self.at,
            flow=flow,
            events=self.station.events(),
            host_admissions=admissions,
            pending_host=len(self.pending),
            clips=self.station.clips,
            barrier_complete=True,
            next_boundary=self.station.next_event(),
            ack=ack,
        )
        return response, pcm


if __name__ == "__main__":
    main()
