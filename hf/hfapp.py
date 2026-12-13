# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""hfkernel's PF_UNIX hfapp protocol, plus the sample-clock STEP, CLOCK and TX frames.

Frames are three network-order uint32 (type, length, err) and a payload
padded to four bytes. PCM is native-endian int16 at 8 kHz.
"""
import socket
import struct
import subprocess
import time
import numpy as np

DATA_TRANSMIT, DATA_SEND, DATA_RECEIVE, DATA_MONITOR, DATA_STATUS = 1, 3, 4, 5, 6
DATA_SEND_EOF = 20
SET_FSKPAR = 150
MODE_QRT, MODE_IRS, MODE_ISS, MODE_SPEEDUP = 300, 301, 302, 303
START_PACTOR_STANDBY = 401
START_PACTOR_ARQ, START_PACTOR_FEQ, SET_PACTORPAR = 500, 501, 510
STEP, CLOCK, TX = 9001, 9002, 9003
FRAGMENT = 64

NAMES = {
    1: 'DATA_TRANSMIT', 3: 'DATA_SEND', 4: 'DATA_RECEIVE', 5: 'DATA_MONITOR',
    6: 'DATA_STATUS', 20: 'DATA_SEND_EOF', 200: 'KEEPALIVE', 310: 'STATE_QRT',
    450: 'STATE_STANDBY', 451: 'STATE_PACTOR_STANDBY',
    550: 'PACTOR_ARQ_CALLER_CONNECT', 551: 'PACTOR_ARQ_ANSWERER_CONNECT',
    552: 'PACTOR_ARQ_DISCONNECT', 553: 'PACTOR_FEC_CONNECT',
    555: 'PACTOR_ISS', 556: 'PACTOR_IRS', 557: 'PACTOR_SPEED100', 558: 'PACTOR_SPEED200',
}
ERRORS = {0: 'NOERR', 1: 'TOOBIG', 2: 'RESOURCE', 3: 'TIMEOUT'}


def frame(kind, payload=b''):
    return struct.pack('>III', kind, len(payload), 0) + payload + bytes(-len(payload) % 4)


class Kernel:
    """One hfkernel process on its own socket, stepped by the caller's clock.

    Upstream frames arrive stamped with the native sample index at which the
    kernel produced them; they collect in `events` as (sample, type, err, payload).
    `ahead` holds the next fragment's fixed TX as (keyed, microseconds to the
    next TX slot, PCM).
    """
    def __init__(self, binary, path, log):
        self.proc = subprocess.Popen([binary, '-c', str(path)], stdin=subprocess.DEVNULL,
                                     stdout=log, stderr=log)
        for _ in range(500):
            try:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(str(path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                self.sock.close()
                if self.proc.poll() is not None:
                    raise RuntimeError(f'hfkernel exited with {self.proc.returncode}')
                time.sleep(.01)
        else:
            raise TimeoutError(f'no hfkernel socket at {path}')
        self.rfile = self.sock.makefile('rb')
        self.clock = 0
        self.events = []
        self.ahead = (False, None, np.zeros(FRAGMENT, dtype=np.int16))

    def send(self, kind, payload=b''):
        self.sock.sendall(frame(kind, payload))

    def _read(self):
        kind, length, err = struct.unpack('>III', self.rfile.read(12))
        payload = self.rfile.read(length + (-length % 4))[:length]
        return kind, err, payload

    def step(self, rx):
        rx = np.ascontiguousarray(rx, dtype=np.int16)
        self.send(STEP, rx.tobytes())
        while True:
            kind, err, payload = self._read()
            if kind == STEP:
                return np.frombuffer(payload, dtype=np.int16)
            if kind == CLOCK:
                self.clock, = struct.unpack('>I', payload)
            elif kind == TX:
                keyed, after = struct.unpack('>ii', payload[:8])
                self.ahead = (bool(keyed), None if after == 2**31 - 1 else after,
                              np.frombuffer(payload[8:], dtype=np.int16))
            else:
                self.events.append((self.clock, kind, err, payload))

    def set_fsk(self, space, mark):
        self.send(SET_FSKPAR, struct.pack('>HH', space, mark))

    def set_pactor(self, destcall, mycall, txdelay_ms=0, retry=30, longpath=False,
                   crc=(0xffff, 0xffff, 0xffff, 0xffff)):
        self.send(SET_PACTORPAR, struct.pack('>8s8sHHBx4H', destcall.encode(), mycall.encode(),
                                             txdelay_ms, retry, longpath, *crc))

    def pactor_standby(self): self.send(START_PACTOR_STANDBY)
    def pactor_arq(self): self.send(START_PACTOR_ARQ)
    def pactor_fec(self): self.send(START_PACTOR_FEQ)
    def qrt(self): self.send(MODE_QRT)
    def iss(self): self.send(MODE_ISS)
    def irs(self): self.send(MODE_IRS)
    def speedup(self): self.send(MODE_SPEEDUP)

    def transmit(self, data):
        for i in range(0, len(data), 256):
            self.send(DATA_TRANSMIT, data[i:i + 256])

    def received(self):
        return b''.join(p for _, kind, _, p in self.events if kind == DATA_RECEIVE)

    def close(self):
        self.rfile.close()
        self.sock.close()
        return self.proc.wait(timeout=10)
