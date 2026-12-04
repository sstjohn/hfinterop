# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Read native OFF-mode queues without dispatching work or inferring delivery."""

from types import FunctionType


class NativeFlow:
    def __init__(self):
        self.ledger = None
        self.framed_end = 0

    def observe(self, runtime):
        station = runtime.station
        ledger = station.payload_ledger
        if ledger is not self.ledger:
            self.ledger, self.framed_end = ledger, 0
        # Native TX completion removes a successfully keyed prefix from _txq.
        # A smaller retry can put its suffix back there. Preserve the furthest
        # original-byte boundary until native ACK/discard retires those bytes.
        self.framed_end = max(self.framed_end,
                              ledger.accepted - sum(map(len, station._txq)))

    def snapshot(self, runtime, transmissions):
        station, modem = runtime.station, runtime.modem
        if station.session_compression != 'OFF':
            raise ValueError('native flow observations require compression OFF')
        self.observe(runtime)
        ledger = self.ledger
        deferred = sum(len(arg) for _, args in runtime._host for arg in args
                       if isinstance(arg, bytes))
        arq = min(ledger.pending, max(0, self.framed_end-ledger.confirmed-ledger.discarded))
        pending = deferred + modem._queued_original + ledger.pending-arq
        storage = pending+arq
        if not 0 <= storage <= ledger.limit:
            raise ValueError('native original payload storage bound exceeded')
        # Count retained byte/PCM representations once by identity, including
        # the native staged host queue and modem commands awaiting dispatch.
        # Pending completion closures also retain the original rendered PCM.
        # Follow only closures/containers, never arbitrary station/table objects.
        seen = set()
        def size(value):
            if id(value) in seen:
                return 0
            seen.add(id(value))
            if isinstance(value, (bytes, bytearray)):
                return len(value)
            if hasattr(value, 'nbytes'):
                return value.nbytes
            if isinstance(value, (tuple, list)):
                return sum(map(size, value))
            if isinstance(value, dict):
                return sum(map(size, value.values()))
            if isinstance(value, FunctionType):
                total = 0
                for cell in value.__closure__ or ():
                    try:
                        retained = cell.cell_contents
                    except ValueError:  # an unbound generated continuation local
                        continue
                    total += size(retained)
                return total
            if hasattr(value, '_callbacks') and hasattr(value, 'done'):
                return size(value._callbacks)
            return 0
        encoded = size(station._txq) + size(station._tx_pending) + size(station._tx_pair)
        encoded += size(station._preconnect_writes) + size(ledger.last_unconfirmed)
        encoded += sum(size(span.original) for span in ledger.spans)
        encoded += sum(size(args) for _, args in runtime._host)
        encoded += sum(size(event) for event in modem._events.queue)
        encoded += sum(size(tx.pcm) for tx in transmissions)
        if runtime._tx is not None:
            encoded += size(runtime._tx[0].pcm) + size(runtime._tx[1])
        return dict(sample=runtime.sample, host_pending=pending, native_arq=arq,
                    native_free=0 if modem._admission_closing else ledger.limit-storage,
                    admitted=modem._accepted+deferred, encoded_storage=encoded)
