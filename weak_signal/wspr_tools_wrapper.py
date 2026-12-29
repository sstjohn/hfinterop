# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run WSJT-X's wsprsim and wsprd through the kit's encode and decode commands."""
from pathlib import Path
import re
import shutil
import sys

sys.path.insert(1, str(Path(__file__).resolve().parent.parent))
from weak_signal import sources, wrapping

CENTRE_HZ, BASEBAND_HZ, UPSAMPLE, HALF = 1500, 375, 32, 12
HEADER_BYTES, SAMPLES = 26, 45000
LINE = re.compile(r'\S+ \S+ +(\S+) +(\S+) +(\S+)  (.{22}) +-?\d+ +\S+ +\d+ +\d+ +-?\d+ +(\d) .*')


def audio(baseband):
    """12 kHz audio around 1500 Hz from complex samples at 375 Hz."""
    import numpy as np
    at = np.arange(-HALF * UPSAMPLE, HALF * UPSAMPLE + 1)
    taps = np.sinc(at / UPSAMPLE) * np.kaiser(at.size, 8)
    padded = np.concatenate((np.zeros(HALF), baseband, np.zeros(HALF)))
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * HALF + 1)
    raised = np.zeros(baseband.size * UPSAMPLE, complex)
    for phase in range(UPSAMPLE):
        kernel = np.zeros(2 * HALF + 1)
        kernel[phase > 0:] = taps[phase + 2 * HALF * UPSAMPLE - (UPSAMPLE if phase else 0)::-UPSAMPLE]
        raised[phase::UPSAMPLE] = windows @ kernel
    carrier = 2 * np.pi * CENTRE_HZ / (BASEBAND_HZ * UPSAMPLE) * np.arange(raised.size)
    return raised.real * np.cos(carrier) - raised.imag * np.sin(carrier)


def encode(message, freq_hz, offset_s, out, scratch):
    import numpy as np
    from weak_signal import waveform
    name = '000000_0001.c2'
    done = wrapping.tool([sources.product('wsjtx', 'wsprsim'), '-f', freq_hz - CENTRE_HZ, '-o', name, message], scratch)
    try:
        data = (scratch / name).read_bytes()
    except OSError:
        data = b''
    if len(data) != HEADER_BYTES + 8 * SAMPLES:
        raise RuntimeError(f'wsprsim exited with status {done.returncode}: {done.stdout}{done.stderr}')
    pairs = np.frombuffer(data[HEADER_BYTES:], '<f4').reshape(-1, 2).astype(float)
    waveform.write(out, waveform.shift(audio(pairs[:, 0] - 1j * pairs[:, 1]) / 2, offset_s))


def decode(wav, scratch):
    log = scratch / 'bits'
    log.touch()
    shutil.copyfile(wav, scratch / '000000_0001.wav')
    done = wrapping.tool([sources.product('wsjtx', 'wsprd'), '-a', scratch, '000000_0001.wav'], scratch,
                         WEAK_SIGNAL_BITS=str(log))
    if done.returncode or '<DecodeFinished>' not in done.stdout:
        raise RuntimeError(f'wsprd exited with status {done.returncode}: {done.stdout}{done.stderr}')
    messages = {}
    for line in log.read_text().splitlines():
        bits, hidden, text = line.split(' ', 2)
        if hidden == '0':
            messages.setdefault(text.strip(), set()).add(wrapping.bit_string(bits, 50))
    found = []
    for line in (scratch / 'ALL_WSPR.TXT').read_text().splitlines():
        parts = LINE.fullmatch(line)
        if not parts:
            raise RuntimeError(f'wsprd wrote a line this wrapper cannot read: {line}')
        bits = messages[parts[4].strip()]
        found.append(dict(bits=next(iter(bits)) if len(bits) == 1 else None, text=parts[4].strip(),
                          freq_hz=round(float(parts[3]) * 1e6, 1), dt_s=float(parts[2]), snr_db=float(parts[1]),
                          sure=parts[5] == '0'))
    return found


if __name__ == '__main__':
    raise SystemExit(wrapping.main(encode, decode))
