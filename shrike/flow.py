# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Read-only original-byte credit; an escape crossing the frame belongs to ARQ."""
from types import FunctionType


def original_prefix(spans, wire_count):
    result = 0
    for span in spans:
        if wire_count <= 0:
            break
        take = min(wire_count, span.remaining)
        result += len(span.original) if span.atomic else take
        wire_count -= take
    if wire_count:
        raise ValueError('native wire frontier exceeds its provenance ledger')
    return result


def retained_bytes(*roots):
    seen = set()
    def size(value):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        if isinstance(value, (bytes, bytearray, memoryview)):
            return len(value)
        if hasattr(value, 'nbytes'):
            return value.nbytes
        if isinstance(value, dict):
            return sum(size(v) for v in value.values())
        if isinstance(value, tuple):
            total = 0
            for item in value:
                if type(item) is bytes:
                    key = id(item)
                    if key not in seen:
                        seen.add(key)
                        total += len(item)
                else:
                    total += size(item)
            return total
        if isinstance(value, list):
            return sum(map(size, value))
        if isinstance(value, FunctionType):
            return sum(size(c.cell_contents) for c in value.__closure__ or ())
        if hasattr(value, '_callbacks'):
            return size(value._callbacks)
        return 0
    return sum(map(size, roots))


class NativeFlow:
    def __init__(self):
        self.ledger = None
        self.framed = 0

    def snapshot(self, runtime, transmissions):
        if runtime.ptc.settings['MODE'] != '0':
            raise ValueError('throughput requires native MODE 0')
        f = runtime.flow()
        ledger = runtime.ptc.arq.payload_ledger
        if ledger is not self.ledger:
            self.ledger, self.framed = ledger, 0
        frontier = original_prefix(ledger.spans, ledger.wire_pending - f.queued_wire)
        retired = ledger.confirmed + ledger.discarded
        self.framed = max(self.framed, retired + frontier)
        arq = min(ledger.pending, max(0, self.framed - retired))
        reserved = f.host_pending_original
        pending = reserved + ledger.pending - arq
        storage = pending + arq
        if not 0 <= storage <= runtime.native_capacity:
            raise ValueError('native original storage exceeds bound')
        encoded = retained_bytes(runtime.ptc.arq._outbuf, runtime._buffer,
            tuple(span.original for span in ledger.spans),
            tuple(arg for _, command, arg in runtime._host_queue if command == 'data'),
            tuple(tx.pcm for tx in transmissions), runtime._pending,
            None if runtime._pending is None else runtime._pending[0].pcm,
            None if runtime._held is None else runtime._held.reply.audio,
            getattr(runtime, '_p4_cache', None), tuple(getattr(runtime, '_p4_cache', {})))
        encoded += f.inflight_wire
        if encoded > 67108864:
            raise ValueError('native encoded storage exceeds bound')
        return dict(sample=runtime.sample, host_pending=pending, native_arq=arq,
                    native_free=runtime.native_capacity-storage, admitted=f.accepted_original,
                    encoded_storage=encoded, host_reserved=reserved, confirmed=f.confirmed_original)
