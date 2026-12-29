# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run one kit's hfmodem staged pipe from the selected checkout, without devices.

The pipe is its module's main(argv) speaking staged-sample/1 on stdin and stdout.
The station stands between that stream and the bench and drives each burst at setup's fixed gain."""
import importlib
import inspect
import os
from pathlib import Path
import struct
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from interop_kit import selected_commit, validate_kestrel_imports
from single_impl.hfmodem import Kit, release_commit


class StationError(Exception):
    pass


def frame(events, pcm=b''):
    text = ''.join(line+'\n' for line in events).encode()
    return struct.pack('<I', len(text))+text+pcm


def tx_samples(request):
    fields = request.split()
    return int(fields[2]) if fields[:1] == [b'TX'] and len(fields) == 3 else 0


def drive(gains, bandwidth):
    """The gain for one width from the argv table WIDTH=GAIN,...; None for native, setup's drive contact."""
    if gains == 'native':
        return None
    table = dict(entry.partition('=')[::2] for entry in gains.split(','))
    try:
        return float(table[bandwidth])
    except (KeyError, ValueError):
        raise StationError(f'no fixed drive gain for {bandwidth} Hz in {gains}; rerun setup') from None


class Burst:
    def __init__(self, start):
        self.start, self.samples, self.peak, self.energy, self.active = start, 0, 0., 0., 0

    def add(self, native):
        self.samples += len(native)
        if len(native):
            self.peak = max(self.peak, float(np.max(np.abs(native))))
        active = native[native != 0]
        self.energy += float(np.sum(active**2))
        self.active += len(active)

    def event(self, gain):
        rms = (self.energy/self.active)**.5 if self.active else 0.
        drive = 1. if gain is None else gain
        return f'TX-LEVEL {self.start} {self.samples} {self.peak!r} {rms!r} {drive!r} {rms*drive!r}'


class Station:
    """The pipe's stdin and stdout: bench requests in, replies out with TX PCM at a fixed gain.

    One gain per width, measured at setup, holds for every burst. TX-LEVEL follows each
    burst with what it had natively and after the gain. Frames go only to out, a copy of
    the bench's stdout; fd 1 itself points at stderr, so stray writes cannot break framing."""
    def __init__(self, gain, out):
        self.buffer = self
        self.pending = self.unread = self.request = b''
        self.reply = bytearray()
        self.gain, self.out = gain, out
        self.burst = None

    def fill(self, count=None):
        while (b'\n' not in self.pending) if count is None else len(self.pending) < count:
            part = os.read(0, 65536)
            if not part:
                return False
            self.pending += part
        return True

    # stdin, as main(argv) reads it.
    def readline(self, limit=-1):
        self.forward()
        if not self.fill():
            self.request = b''
            if self.burst is not None:
                self.send([self.burst.event(self.gain)])
                self.burst = None
            return b''
        line, _, self.pending = self.pending.partition(b'\n')
        fields = line.split()
        rx = 8*int(fields[3]) if fields[:1] == [b'STAGE'] and len(fields) == 4 and fields[2] == b'RX' else 0
        if not self.fill(rx):
            raise StationError(f'stdin ended inside the RX PCM of {line.decode(errors="replace")}')
        self.unread, self.pending = self.pending[:rx], self.pending[rx:]
        self.request = line
        return line+b'\n'

    def read(self, count):
        out, self.unread = self.unread[:count], self.unread[count:]
        return out

    # stdout, as main(argv) writes it.
    def write(self, data):
        if isinstance(data, str):
            raise StationError('the pipe wrote text to stdout, which carries staged-sample/1 frames')
        self.reply += data
        return len(data)

    def flush(self):
        self.forward()

    def forward(self):
        """Forward the reply once it is whole: length, event lines, then the TX request's PCM."""
        if len(self.reply) < 4:
            return
        size, = struct.unpack('<I', self.reply[:4])
        end = 4+size+8*tx_samples(self.request)
        if len(self.reply) < end:
            return
        reply = bytes(self.reply[:end])
        del self.reply[:end]
        native = np.frombuffer(reply[4+size:], '<f8')
        lines, unheard = [], True
        for event in reply[4:4+size].decode().splitlines():
            if event == 'PTT ON' and self.burst is not None:
                lines.append(self.burst.event(self.gain))
            lines.append(event)
            if event == 'PTT ON':
                self.burst = Burst(int(self.request.split()[1]))
            elif event == 'PTT OFF' and self.burst is not None:
                self.burst.add(native)
                unheard = False
                lines.append(self.burst.event(self.gain))
                self.burst = None
        if self.burst is not None and unheard:
            self.burst.add(native)
        self.send(lines, (native if self.gain is None else native*self.gain).astype('<f8').tobytes())

    def send(self, lines, pcm=b''):
        out = frame(lines, pcm)
        while out:
            out = out[os.write(self.out, out):]


def main(argv):
    name, gains, *arguments = argv
    out = os.dup(1)
    os.dup2(2, 1)
    selected_commit(release_commit)
    validate_kestrel_imports()
    pipe = importlib.import_module(Kit(name).seam())
    if arguments == ['--launchable']:
        try:
            inspect.signature(pipe.main).bind([])
        except (AttributeError, TypeError, ValueError):
            print(f'{Kit(name).seam()} has no main(argv)', file=sys.stderr)
            return 2
        return 0
    try:
        station = Station(drive(gains, arguments[0]), out)
        sys.stdin = sys.stdout = station
        code = pipe.main(arguments)
        station.forward()
        return code
    except StationError as error:
        print(f'hfmodem_station.py: {error}', file=sys.stderr)
        return 2
    finally:
        sys.stdin, sys.stdout = sys.__stdin__, sys.__stdout__


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
