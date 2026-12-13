# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""JHOST4 framing; errors are evidence, never retransmitted by the kit."""
import struct


def crc(data):
    value = 0xffff
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ (0x8408 if value & 1 else 0)
    return value ^ 0xffff


def frame(channel, command, toggle, payload):
    if not 1 <= len(payload) <= 256:
        raise ValueError('JHOST4 payload must contain 1..256 bytes')
    body = bytes((channel, int(command) | (toggle << 7), len(payload) - 1)) + payload
    body += struct.pack('<H', crc(body))
    return b'\xaa\xaa' + body.replace(b'\xaa', b'\xaa\x00')


def response(raw):
    if not raw.startswith(b'\xaa\xaa') or raw == b'\xaa\xaa\xaa\x55':
        raise ValueError('invalid JHOST4 reply or native resend request: ' + raw.hex())
    body = bytearray()
    i = 2
    while i < len(raw):
        byte = raw[i]
        i += 1
        if byte == 0xaa:
            if i == len(raw) or raw[i] != 0:
                raise ValueError('invalid JHOST4 stuffing: ' + raw.hex())
            i += 1
        body.append(byte)
    if len(body) < 4 or crc(body[:-2]) != int.from_bytes(body[-2:], 'little'):
        raise ValueError('invalid JHOST4 reply CRC: ' + raw.hex())
    channel, code = body[:2]
    payload = bytes(body[2:-2])
    if code == 0:
        valid = not payload
    elif code in (1, 2, 3):
        valid = bool(payload) and payload[-1] == 0
        payload = payload[:-1]
    elif code == 7:
        valid = bool(payload) and len(payload) == payload[0] + 2
        payload = payload[1:]
    else:
        valid = False
    if not valid:
        raise ValueError('invalid JHOST4 reply length/code: ' + raw.hex())
    return channel, code, payload
