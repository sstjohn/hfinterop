# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run ft8_lib's gen_ft8 and decode_ft8 through the kit's encode and decode commands."""
from pathlib import Path
import re
import shutil
import sys

sys.path.insert(1, str(Path(__file__).resolve().parent.parent))
from weak_signal import sources, wrapping

LINE = re.compile(r'\d{6} ([+-][\d.]+) ([+-][\d.]+) +(\d+) ~  (.*)')


def encode(message, freq_hz, offset_s, out, scratch):
    done = wrapping.tool([sources.product('ft8_lib', 'gen_ft8'), message, scratch / 'sent.wav', freq_hz], scratch)
    if 'Cannot parse message' in done.stdout:
        raise wrapping.Refused(' '.join(done.stdout.split()))
    if done.returncode:
        raise RuntimeError(f'gen_ft8 exited with status {done.returncode}: {done.stderr}')
    if offset_s:
        from weak_signal import waveform
        waveform.write(out, waveform.shift(waveform.load(scratch / 'sent.wav'), offset_s))
    else:
        shutil.copyfile(scratch / 'sent.wav', out)


def decode(wav, scratch):
    log = scratch / 'bits'
    log.touch()
    done = wrapping.tool([sources.product('ft8_lib', 'decode_ft8'), wav], scratch, WEAK_SIGNAL_BITS=str(log))
    lines = [LINE.fullmatch(line) for line in done.stdout.splitlines()]
    messages = log.read_text().splitlines()
    if done.returncode or not all(lines) or len(lines) != len(messages):
        raise RuntimeError(f'decode_ft8 exited with status {done.returncode}: {done.stdout}{done.stderr}')
    return [dict(bits=wrapping.bit_string(message.split()[0], 77), text=line[4].strip(), freq_hz=float(line[3]),
                 dt_s=float(line[2]), snr_db=float(line[1])) for line, message in zip(lines, messages)]


if __name__ == '__main__':
    raise SystemExit(wrapping.main(encode, decode))
