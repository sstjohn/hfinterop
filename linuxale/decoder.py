# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Feed audio to LinuxALE and score the words it prints."""
import ctypes
from itertools import combinations
import re
import subprocess
import wave

import numpy as np
from hfmodem.bateleur.ale import golay, words as W

RATE = 8000
SYMBOL = 64
LABELS = ('DATA', 'THRU', 'TO', 'TWS', 'FROM', 'TIS', 'CMD', 'REP')
HEADER_BYTES, READ_BYTES = 44, 400
LINE = re.compile(rb'\[\d\d:\d\d:\d\d\] \[([A-Z]+)\] (.*?)\n(?=\[\d\d:\d\d:\d\d\] \[|\Z)', re.DOTALL)


def shown(word):
    """What LinuxALE prints for a word, or None for one it reads but hides."""
    text = W.chars_of(word)
    if W.preamble_of(word) != W.CMD and not set(text) <= W.BASIC38:
        return None
    return LABELS[W.preamble_of(word)], text.split('\0')[0]


def parse(output):
    return [(label.decode(), text.decode('latin-1')) for label, text in LINE.findall(output)]


def padded(samples):
    size = len(samples) + RATE
    block = READ_BYTES // 2
    size += -(size + HEADER_BYTES // 2) % block
    return np.concatenate([samples, np.zeros(size - len(samples))])


def write_wav(path, samples):
    pcm = np.rint(np.clip(samples, -1, 1) * 32767).astype('<i2')
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(pcm.tobytes())


def decode(binary, path):
    """What LinuxALE printed, and how it ended if not with status 255 and nothing on stderr."""
    argv = [str(binary), '-f', str(path)]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=600)
    except subprocess.TimeoutExpired as expired:
        return expired.stdout or b'', 'still running after 600 s'
    if done.returncode != 255 or done.stderr:
        return done.stdout, f'status {done.returncode}, {done.stderr!r}'
    return done.stdout, None


def in_order(read, sent):
    remaining = iter(sent)
    return all(word in remaining for word in read)


def score(readings, words):
    """Judge one decoder's readings of a transmission.

    LinuxALE prints any command it thinks it hears, so commands that were not
    sent are counted apart from wrong addresses."""
    sent = [item for item in map(shown, words) if item]
    known = set(sent)
    kept = [[item for item in reading if item in known or item[0] != 'CMD'] for reading in readings]
    seen = {item for reading in kept for item in reading}
    return dict(sent_words=len(words), printable_words=len(sent),
                hidden=[W.describe(w) for w in words if shown(w) is None],
                missing=[list(item) for item in dict.fromkeys(sent) if item not in seen],
                false_commands=sum(map(len, readings)) - sum(map(len, kept)),
                wrong_readings=sum(not in_order(reading, sent) for reading in kept),
                complete_readings=sum(reading == sent for reading in kept),
                readings=len(readings), most_words=max(map(len, kept), default=0),
                mean_words=float(np.mean([len(reading) for reading in kept])) if kept else 0.)


def acceptable(variant, judged):
    if judged['wrong_readings'] or not judged['printable_words']:
        return False
    return variant == 'stock' or 2 * judged['complete_readings'] > judged['readings']


def tables(library):
    """Compare LinuxALE's Golay encoder and corrector with hfmodem's."""
    peer = ctypes.CDLL(str(library))
    peer.golay_encode.argtypes, peer.golay_encode.restype = [ctypes.c_uint], ctypes.c_ulong
    peer.golay_decode.argtypes = [ctypes.c_ulong, ctypes.POINTER(ctypes.c_int)]
    peer.golay_decode.restype = ctypes.c_uint
    encode = [data for data in range(4096) if peer.golay_encode(data) != golay.encode(data)]
    errors, corrected, patterns = ctypes.c_int(), [], 0
    for weight in range(4):
        for bits in combinations(range(24), weight):
            data = patterns * 1597 % 4096
            word = golay.encode(data) ^ sum(1 << bit for bit in bits)
            theirs = peer.golay_decode(word, ctypes.byref(errors)), errors.value
            if theirs != (data, weight) or golay.decode(word) != (data, weight):
                corrected.append([data, list(bits), list(theirs)])
            patterns += 1
    return dict(codewords=4096, codeword_differences=encode, error_patterns=patterns,
                correction_differences=corrected, agree=not encode and not corrected)
