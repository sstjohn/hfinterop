# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""ARDOP 2 station: the unmodified program on the bench's sample clock."""
from collections import deque
import ctypes
import mmap
import os
from pathlib import Path
import select
import struct
import subprocess
import time

import numpy as np

from ardop.audio import pcm16

RATE = 48000
RING = RATE * 120
HEADER = 0x1000
MAGIC = 0x78c4020d
CLOCK_ZERO = 1000 * 10**9
COMMAND_PORT = 8515
WALL_SECONDS = 50


def nanoseconds(sample): return sample * 10**9 // RATE


def descriptors():
    """A stream pair made by the C library. The station policy permits no socket."""
    pair = (ctypes.c_int * 2)()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.socketpair(1, 1 | 0o2000000, 0, pair):
        raise OSError(ctypes.get_errno(), 'socketpair')
    return pair[0], pair[1]


class Program:
    """The process, its clock and its host descriptors."""

    def __init__(self, root, scratch, seed, *, clock='clock.so', arguments=()):
        root, scratch = Path(root), Path(scratch).resolve()
        self.air = scratch / 'air.pcm'
        self.data = scratch / 'program'; self.data.mkdir()
        self.file = self.air.open('w+b'); self.file.truncate(HEADER + 10 * RING)
        self.memory = mmap.mmap(self.file.fileno(), HEADER + 10 * RING)
        # Whole-word stores: struct writes byte by byte, and a program that runs in
        # real time could read a half-written clock and restart its audio.
        self.wide = np.frombuffer(self.memory, '<i8', HEADER // 8)
        self.words = np.frombuffer(self.memory, '<u4', HEADER // 4)
        for at, value in ((0, MAGIC), (0x68, RING), (0x10, CLOCK_ZERO)): self.wide[at // 8] = value
        self.words[0x18 // 4] = 1
        self.ring = np.frombuffer(self.memory, '<i2', RING, HEADER + 4 * RING)
        self.playback = np.frombuffer(self.memory, '<i2', RING, HEADER + 6 * RING)
        pairs = [descriptors() for _ in range(3)]
        self.control, self.command, self.stream = (pair[0] for pair in pairs)
        remote = [pair[1] for pair in pairs]
        names = ('CONTROL', 'COMMAND', 'DATA')
        env = dict(os.environ, LD_PRELOAD=str(root / clock), HFINTEROP_ARDOP2_PORT=str(COMMAND_PORT),
                   HFINTEROP_ARDOP2_SEED=str(seed),
                   **{f'HFINTEROP_ARDOP2_{name}': str(fd) for name, fd in zip(names, remote)})
        self.log = (scratch / 'program.log').open('wb')
        self.process = subprocess.Popen(
            [str(root / 'source/bin/ardop2-tnc'), '--port', str(COMMAND_PORT), '--direct-pcm', str(self.air), '--direct-side', '0',
             '--data-dir', str(self.data), '--log', str(self.data / 'host.log'), '--decode-threads', '1', *arguments],
            stdin=subprocess.DEVNULL, stdout=self.log, stderr=subprocess.STDOUT, cwd=scratch, env=env, pass_fds=remote)
        for fd in remote: os.close(fd)
        for fd in (self.command, self.stream): os.set_blocking(fd, False)

    def exact(self, count):
        out = bytearray(); deadline = time.monotonic() + WALL_SECONDS
        while len(out) < count:
            if not select.select([self.control], [], [], max(0, deadline - time.monotonic()))[0]:
                raise TimeoutError('ARDOP 2 program did not reach the sample boundary')
            part = os.read(self.control, count - len(out))
            if not part: raise EOFError(f'ARDOP 2 program exited with status {self.process.wait(5)}')
            out += part
        return bytes(out)

    def settled(self):
        """Every thread waits. Returns the program's time and its next deadline."""
        return struct.unpack('<qq', self.exact(16))

    def advance(self, moment):
        os.write(self.control, struct.pack('<q', moment))
        return self.settled()

    def hear(self, at, samples):
        """Place received samples that end at `at`, then move the air clock there."""
        start = (at - len(samples)) % RING
        head = min(len(samples), RING - start)
        self.ring[start:start + head] = samples[:head]
        self.ring[:len(samples) - head] = samples[head:]
        self.wide[0x200 // 8] = at

    def request(self, at):
        """The playback command issued since the last call: samples, or None to stop."""
        number, command, count, answered = map(int, self.words[0x100 // 4:0x110 // 4])
        if number & 1 or number == answered: return False, None
        samples = self.playback[:count].copy() if command == 1 else None
        if samples is not None: self.wide[0x210 // 8], self.wide[0x218 // 8] = at, at + count
        else: self.wide[0x218 // 8] = at
        self.words[0x10c // 4] = number
        return True, samples

    @staticmethod
    def receive(fd):
        out = bytearray()
        while True:
            try: part = os.read(fd, 65536)
            except BlockingIOError: return bytes(out)
            if not part: return bytes(out)
            out += part

    @staticmethod
    def send(fd, blob):
        if os.write(fd, blob) != len(blob): raise RuntimeError('ARDOP 2 host descriptor is full')

    def close(self):
        try: os.write(self.control, struct.pack('<q', -1))
        except OSError: pass
        try: self.process.wait(5)
        except subprocess.TimeoutExpired: self.process.kill(); self.process.wait()
        for fd in (self.control, self.command, self.stream): os.close(fd)
        self.log.close()

    def close_checked(self):
        self.close()
        if self.process.returncode: raise RuntimeError(f'ARDOP 2 program exited with status {self.process.returncode}')


class Ardop2:
    """Station interface for the ARDOP worker."""
    surface = 'native-host-parser'
    combined_step = True
    native_rate = RATE

    def __init__(self, root, scratch=None, seed=None):
        self.process = Program(root, scratch or Path.cwd(), seed or os.environ['HFINTEROP_STATION_SEED'])
        self.process.settled()
        self.at = self.clips = 0
        self.levels = None
        self.lines = []; self.partial = bytearray(); self.blob = bytearray()
        self.playing = None
        self.outgoing = deque()
        self.labels = None
        self.pending = 0

    def next_event(self):
        return self.playing[0] + len(self.playing[1]) if self.playing else None

    def events(self): lines, self.lines = self.lines, []; return lines

    def host(self, command, at): self.outgoing.append((self.process.command, command.encode('ascii') + b'\r'))

    def data(self, blob, at): self.outgoing.append((self.process.stream, len(blob).to_bytes(2, 'big') + blob))

    def complete(self, at):
        if at > self.at: self.process.advance(nanoseconds(at) - 1)
        if self.playing and at >= self.next_event():
            self.playing = None
            self.lines.append('TXFAMILY ' + self.label())
        self.at = at

    def rx(self, samples, at):
        quantized, clips = pcm16(samples); self.clips += clips
        self.process.hear(at, quantized)

    def timer(self, at):
        while self.outgoing: self.process.send(*self.outgoing.popleft())
        self.process.advance(nanoseconds(at))
        asked, samples = self.process.request(at)
        if asked:
            self.playing = None
            if samples is not None and len(samples):
                gain = self.levels['gain'] if self.levels else 1
                padded = np.concatenate((samples, np.zeros(-len(samples) % 4, '<i2')))
                self.playing = at, gain * padded.astype(float) / 32768
        self.collect()

    def label(self):
        """The program's own name for the frame it has played, from its debug log."""
        if self.labels is None:
            paths = sorted(self.process.data.glob('ARDOP_WinTNC_Debug_*.log'))
            if not paths: return 'unnamed'
            self.labels = paths[0].open(encoding='utf-8', errors='replace')
        name = 'unnamed'
        for line in self.labels:
            if '[PlaySoundStream] ' in line: name = line.split('[PlaySoundStream] ', 1)[1].strip()
        return name

    def collect(self):
        self.partial += self.process.receive(self.process.command)
        while b'\r' in self.partial:
            line, _, self.partial = self.partial.partition(b'\r')
            text = line.decode('latin1')
            if text.startswith('BUFFER '): self.pending = int(text.split()[1])
            self.lines.append('CMD ' + text)
        self.blob += self.process.receive(self.process.stream)
        while len(self.blob) >= 2:
            size = int.from_bytes(self.blob[:2], 'big')
            if len(self.blob) < 2 + size: break
            frame, self.blob = bytes(self.blob[2:2 + size]), self.blob[2 + size:]
            self.lines.append(f'DATA {frame[:3].decode("latin1")} {frame[3:].hex()}')

    def output(self, count):
        out = np.zeros(count)
        if self.playing:
            start, samples = self.playing
            part = samples[self.at - start:self.at - start + count]
            out[:len(part)] = part
        return out
