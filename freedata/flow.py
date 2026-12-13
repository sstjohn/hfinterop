# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded stream-to-object ownership for native FreeDATA admission.

This helper does not drive the native scheduler. The sample owner must
confirm admission, framing, and release from native state before transitioning
an object. A host acknowledgement or remote receive event is never credit.
"""
from collections import deque

from throughput_workload import CHUNK, HIGH


class ObjectQueue:
    """Keep ordered host reservations separate from admitted and ARQ bytes.

    ``next_object`` returns a stable (token, bytes) reservation until ``admit``.
    Full objects are emitted normally; ``flush=True`` emits a final short object.
    ``frame`` transfers a whole admitted object to retained ARQ storage. Only
    explicit native ``release`` frees that storage, including on native failure.
    No retry, acknowledgement, or delivery callback implicitly retires bytes.
    All object payloads, including the partial tail, count toward both bounds.
    Calls must be serialized by the owner.
    """

    def __init__(self, *, object_size=4096, storage_bound=65536, max_objects=16):
        if (not all(isinstance(n, int) and not isinstance(n, bool)
                    for n in (object_size, storage_bound, max_objects))
                or not CHUNK <= object_size <= HIGH
                or object_size % CHUNK or storage_bound < object_size
                or max_objects <= 0):
            raise ValueError('invalid object queue bounds')
        self.object_size = object_size
        self.storage_bound = storage_bound
        self.max_objects = max_objects
        self._objects = deque()
        self._tail = bytearray()
        self._next_token = 0
        self._admitted = 0

    def _pending(self):
        return len(self._tail) + sum(len(o[1]) for o in self._objects
                                     if o[2] != 'arq')

    def _storage(self):
        return len(self._tail) + sum(len(o[1]) for o in self._objects)

    def offer(self, data):
        """Reserve one complete <=256-byte offer, or return zero unchanged."""
        if not isinstance(data, bytes) or not 0 < len(data) <= CHUNK:
            raise ValueError('offer must contain 1..256 bytes')
        pending = self._pending()
        if (pending + len(data) > HIGH
                or self._storage() + len(data) > self.storage_bound
                or (not self._tail and len(self._objects) >= self.max_objects)):
            return 0
        # A partial offer may complete a tail and leave a new partial object.
        room = self.object_size - len(self._tail)
        if len(data) > room and len(self._objects) + 2 > self.max_objects:
            return 0
        self._tail.extend(data[:room])
        if len(self._tail) == self.object_size:
            self._seal()
        self._tail.extend(data[room:])
        return len(data)

    def _seal(self):
        self._objects.append([self._next_token, bytes(self._tail), 'reserved'])
        self._next_token += 1
        self._tail.clear()

    def next_object(self, *, flush=False):
        """Return the oldest reservation; repeated reads do not admit it."""
        if flush and self._tail:
            self._seal()
        for token, data, state in self._objects:
            if state == 'reserved':
                return token, data
        return None

    def _transition(self, token, before, after):
        for obj in self._objects:
            if obj[0] == token:
                if obj[2] != before:
                    raise ValueError('invalid object transition')
                obj[2] = after
                return obj
        raise ValueError('unknown object token')

    def admit(self, token):
        """Record native whole-object admission, once and in stream order."""
        if self.next_object() is None or self.next_object()[0] != token:
            raise ValueError('out-of-order native admission')
        obj = self._transition(token, 'reserved', 'admitted')
        self._admitted += len(obj[1])

    def frame(self, token):
        """Record native framing without releasing retained storage."""
        self._transition(token, 'admitted', 'arq')

    def release(self, token):
        """Record explicit native ARQ retirement; never infer from delivery."""
        obj = self._transition(token, 'arq', 'released')
        self._objects.remove(obj)

    def snapshot(self):
        reserved = len(self._tail) + sum(len(o[1]) for o in self._objects
                                         if o[2] == 'reserved')
        return dict(host_pending=self._pending(), host_reserved=reserved,
                    native_arq=sum(len(o[1]) for o in self._objects if o[2] == 'arq'),
                    admitted=self._admitted, storage_bytes=self._storage(),
                    storage_bound=self.storage_bound,
                    objects=len(self._objects) + bool(self._tail),
                    max_objects=self.max_objects)
