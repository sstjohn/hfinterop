# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Private-pipe storage limits, shared by both ends."""
import json

from ardop.contracts import BLOCK

REQUEST_LINE_BYTES = 131072
RESPONSE_BYTES = 1048576
PCM_BLOCK_BYTES = BLOCK * 8
# Fallback for kits without a native bridge command-capacity export.
COMMAND_BYTES = 1024
DATA_BYTES = 65535


def json_bytes(value, limit, error):
    # Reject large leaves and container populations before the encoder copies them.
    remaining = limit
    active = set()

    def visit(item):
        nonlocal remaining
        if isinstance(item, int) and item.bit_length() > 4 * limit:
            raise ValueError(error)
        remaining -= len(item) if isinstance(item, str) else 1
        if remaining < 0:
            raise ValueError(error)
        if isinstance(item, (dict, list, tuple)):
            if id(item) in active:
                raise ValueError('Circular reference detected')
            active.add(id(item))
            if isinstance(item, dict):
                for key, child in item.items():
                    visit(key)
                    visit(child)
            else:
                for child in item:
                    visit(child)
            active.remove(id(item))

    visit(value)
    out = bytearray()
    for part in json.JSONEncoder(separators=(',', ':')).iterencode(value):
        if len(out) + len(part) > limit:
            raise ValueError(error)
        out.extend(part.encode('ascii'))
    return bytes(out)
