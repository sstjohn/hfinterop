# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded ARDOP host-wire framing; command interpretation stays in the native parser."""
class Commands:
    def __init__(self, limit=1024): self.buffer, self.limit = bytearray(), limit
    def feed(self, data):
        result = []
        for b in data:
            if b == 13:
                result.append(self.buffer.decode('ascii')); self.buffer.clear()
            elif b < 32 or b > 126: raise ValueError('invalid command character')
            else:
                self.buffer.append(b)
                if len(self.buffer) > self.limit: raise ValueError('command too long')
        return result
    def eof(self):
        if self.buffer: raise ValueError('truncated command')


class Data:
    def __init__(self, direction, limit=65535):
        if direction not in ('to-modem', 'from-modem'): raise ValueError('invalid data direction')
        self.direction, self.limit, self.buffer = direction, limit, bytearray()
    def feed(self, data):
        result = []
        # Permit coalescing without permitting an unbounded retained tail.
        for b in data:
            self.buffer.append(b)
            if len(self.buffer) < 2: continue
            n = int.from_bytes(self.buffer[:2], 'big')
            if n > self.limit or (self.direction == 'from-modem' and n < 3): raise ValueError('invalid data length')
            if len(self.buffer) == n + 2:
                blob = bytes(self.buffer[2:]); self.buffer.clear()
                tag = None
                if self.direction == 'from-modem':
                    tag, blob = blob[:3].decode('ascii'), blob[3:]
                    if tag not in ('ARQ', 'FEC', 'ERR', 'IDF'): raise ValueError('unknown data tag')
                result.append((tag, blob))
        return result
    def eof(self):
        if self.buffer: raise ValueError('truncated data frame')


def encode_data(data, direction, tag='ARQ'):
    if direction == 'from-modem': data = tag.encode('ascii') + data
    elif direction != 'to-modem': raise ValueError('invalid direction')
    if len(data) > 65535: raise ValueError('data too long')
    return len(data).to_bytes(2, 'big') + data
