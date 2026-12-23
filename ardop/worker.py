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
from ardop.audio import Convert, Delay
from ardop.contracts import ARDOP2_KITS, BLOCK, local_kits, local_module
from ardop.host import Commands, Data, PENDING_LIMIT, pending_charge
from ardop.native import ArdopB
from ardop.isolation import install_linux, audit, forbidden_command
from ardop.limits import COMMAND_BYTES, REQUEST_LINE_BYTES, RESPONSE_BYTES, PCM_BLOCK_BYTES, json_bytes
from ardop.pep import is_pep


OWN_LEVELS = ("besra", *ARDOP2_KITS, *local_kits())


def exact(n):
    if not 0 <= n <= PCM_BLOCK_BYTES:
        raise ValueError('invalid input')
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
    elif kit in ARDOP2_KITS:
        from ardop.ardop2 import Ardop2

        station = Ardop2(artifact)
    elif kit in local_kits():
        station = local_module(kit, "station").Station(artifact)
    else:
        raise ValueError("unknown worker")
    try:
        levels = None
        if 'HFINTEROP_ARDOP_LEVELS' in os.environ:
            with Path(os.environ['HFINTEROP_ARDOP_LEVELS']).open('rb') as source:
                raw_levels = source.read(RESPONSE_BYTES + 1)
            if len(raw_levels) > RESPONSE_BYTES:
                raise ValueError('oversized station response')
            levels = json.loads(raw_levels)
        if kit in OWN_LEVELS:
            station.levels = None if is_pep(levels) else levels
        worker = BoundaryWorker(station, kit, levels)
        while line := sys.stdin.buffer.readline(REQUEST_LINE_BYTES + 1):
            if len(line) > REQUEST_LINE_BYTES:
                raise ValueError("oversized request")
            req = json.loads(line)
            if req["op"] == "stop":
                break
            n = worker.input_size(req)
            heard = exact(n * 8) if n else b""
            response, pcm = worker.request(req, heard)
            blob = json_bytes(response, RESPONSE_BYTES, 'oversized station response')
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
        converter = Delay if getattr(station, "native_rate", 12000) == 48000 else Convert
        self.up, self.down = converter(), converter()
        self.up.max_block = self.down.max_block = BLOCK
        self.cmd = Commands(limit=getattr(station, 'command_limit', COMMAND_BYTES))
        self.dat = Data("to-modem")
        self.at = 0
        self.sequence = -1
        self.pending = []
        self.pending_bytes = 0
        self.stage = Stage.INITIAL
        self.tx_end = 0
        self.rx_count = 0
        self.admitted_bytes = 0

    def enqueue(self, item):
        charge = pending_charge(item)
        if self.pending_bytes + charge > PENDING_LIMIT:
            raise RuntimeError("pending native host admission exceeds bound")
        self.pending.append(item)
        self.pending_bytes += charge

    def input_size(self, req):
        # Rejected intervals must not reserve or consume PCM on the private pipe.
        if req['op'] == 'barrier':
            n = req['n']
            if req['at'] != self.at + n or n < 0 or n > BLOCK or n % 4:
                raise ValueError('invalid interval')
            return n
        if req['op'] == 'stage':
            stage, end = req['stage'], req['at']
            index = Stage[stage.replace('-', '_')]
            if end % 4 or end < self.at or (end == self.at and index <= self.stage):
                raise ValueError('stage order differs')
            if stage == 'COMPLETE':
                if (end != self.tx_end or end - self.at > BLOCK
                        or self.stage not in (Stage.INITIAL, Stage.FROZEN)):
                    raise ValueError('incomplete preceding barrier or consumption')
            elif (end != self.at or (index == Stage.TIMERS and self.stage != Stage.RX)
                    or (index < Stage.TIMERS and index != self.stage + 1)):
                raise ValueError('missing preceding stage')
            if stage == 'RX':
                n = req.get('n', 0)
                if n != self.rx_count or n < 0 or n > BLOCK or n % 4:
                    raise ValueError('invalid input')
                return n
        return 0

    def host(self, items, admissions, *, dispatch=False):
        for item in items:
            if item["at"] != self.at or item["seq"] <= self.sequence:
                raise ValueError("host order differs")
            self.sequence = item["seq"]
            if item["kind"] == "command":
                for command in self.cmd.feed(bytes.fromhex(item["hex"])):
                    if forbidden_command(command):
                        raise ValueError("device/configuration command forbidden")
                    self.enqueue(
                        dict(
                            submitted_at=self.at,
                            seq=item["seq"],
                            kind="command",
                            command=command,
                        )
                    )
            elif item["kind"] == "data":
                for _, blob in self.dat.feed(bytes.fromhex(item["hex"])):
                    self.enqueue(
                        dict(
                            submitted_at=self.at,
                            seq=item["seq"],
                            kind="data",
                            blob=blob,
                        )
                    )
            else:
                raise ValueError("unsupported host event")
        if getattr(self.station, "combined_step", False) and not dispatch:
            return
        while self.pending and getattr(self.station, "ready", lambda: True)():
            candidate = self.pending[0]
            flow = getattr(self.station, "flow", lambda: None)()
            if candidate["kind"] == "data" and flow is not None and flow["native_free"] < len(candidate["blob"]):
                break
            item = self.pending.pop(0)
            self.pending_bytes -= pending_charge(item)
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
        self.input_size(req)
        op = req["op"]
        pcm = b""
        admissions = []
        ack = None
        if op == 'fixture':
            if (self.kit not in ('m0lte', 'besra') or self.stage != Stage.INITIAL or self.at or self.tx_end
                    or self.pending or self.sequence != -1):
                raise ValueError('fixture requires fresh M0LTE worker' if self.kit != 'besra'
                                 else 'fixture requires fresh Besra worker')
            self.station.fixture(req['frame'], bytes.fromhex(req['hex']))
        elif op == "flow":
            if req["at"] != self.at: raise ValueError("flow sample differs")
            ack = dict(op=op, at=self.at)
        elif op == "barrier":
            n = req["n"]
            end = req["at"]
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
            if stage == "COMPLETE":
                self.rx_count = end - self.at
                self.at = end
            if stage == "TX-COMPLETE":
                self.station.complete(end)
            if stage == "RX":
                heard = np.frombuffer(raw, "<f8")
                if (
                    len(heard) != n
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
            if n <= 0 or n > BLOCK or n % 4:
                raise ValueError("invalid pull")
            if self.stage != Stage.INITIAL and (
                self.stage != Stage.FROZEN or self.tx_end != self.at
            ):
                raise ValueError("pull outside frozen interval")
            native = self.station.output(n // self.up.factor)
            self.tx_end = self.at + n
            if self.levels and not is_pep(self.levels) and self.kit not in OWN_LEVELS:
                from ardop.levels import gain_for

                native = native * gain_for(self.levels, self.station.frame_type())
            converted = self.up.up(native)
            if is_pep(self.levels):
                converted = converted * self.levels['gain']
            pcm = np.asarray(converted, "<f8").tobytes()
        else:
            raise ValueError("invalid operation")
        flow = getattr(self.station, "flow", lambda: None)()
        if flow is not None:
            flow.update(sample=self.at, admitted=self.admitted_bytes)
            reserved = sum(len(p.get('blob', b'')) for p in self.pending)
            # A partial wire frame owns payload credit before parser admission.
            # Its two-byte length prefix is transport overhead, not payload.
            reserved += max(0, len(self.dat.buffer)-2)
            flow['host_memory_reserved'] = self.pending_bytes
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
