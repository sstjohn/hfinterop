# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Kestrel native queue credit, including retained bytes after downsizing."""
from collections import deque
from types import SimpleNamespace as NS

import pytest


def test_peer_free_kestrel_throughput_capability(monkeypatch):
    from interop_kit import load_kit
    from sweep_backends import resolve, saturation_capability
    kit = load_kit('kestrel')
    monkeypatch.setattr(kit, 'validate', lambda: None)
    monkeypatch.setattr(kit, 'selection', lambda: {'source_pin': kit.PIN})
    descriptor = resolve('vara', 'kestrel', 'adapter-default')
    assert descriptor['status'] == 'ready'
    assert descriptor['worker']['host_stage']
    contract = saturation_capability('vara', 'kestrel', descriptor)
    assert contract['semantics'] == 'aggregate-host-pending-excludes-arq/1'
    assert kit.PIN == '25afb703399a4584da47f91bdf4524eda72ac887'


def native():
    ledger = NS(accepted=1000, confirmed=0, discarded=0, pending=1000,
                limit=65536, spans=[], last_unconfirmed=b'')
    station = NS(payload_ledger=ledger, _txq=[b'x'*800], _tx_pending=None,
                 _tx_pair=None, _preconnect_writes=[], session_compression='OFF')
    modem = NS(station=station, _queued_original=256, _accepted=1256,
               _admission_closing=False, _events=NS(queue=[]))
    return NS(modem=modem, station=station, _host=deque(), sample=137, _tx=None)


def test_peer_free_retained_arq_never_reclaims_host_credit():
    from kestrel.flow import NativeFlow
    runtime = native()
    flow = NativeFlow()
    first = flow.snapshot(runtime, [])
    assert (first['host_pending'], first['native_arq']) == (1056, 200)
    # Downsized retry moves 120 formerly framed bytes back to native _txq.
    runtime.station._txq = [b'x'*920]
    retry = flow.snapshot(runtime, [])
    assert {k:v for k,v in retry.items() if k != 'encoded_storage'} == {
        k:v for k,v in first.items() if k != 'encoded_storage'}
    # ACK only 80 bytes; the retained 120 remain ARQ even while queued.
    ledger = runtime.station.payload_ledger
    ledger.confirmed, ledger.pending = 80, 920
    settled = flow.snapshot(runtime, [])
    assert (settled['host_pending'], settled['native_arq']) == (1056, 120)
    assert settled['native_free'] == 65536-1176
    assert settled['admitted'] == 1256


def test_peer_free_deferred_native_host_payload_and_epoch_reset():
    from kestrel.flow import NativeFlow
    runtime = native()
    runtime._host.append((lambda blob: None, (b'd'*256,)))
    flow = NativeFlow()
    state = flow.snapshot(runtime, [])
    assert state['host_pending'] == 1312 and state['admitted'] == 1512
    runtime.modem._accepted += 256
    runtime.modem._queued_original += 256
    runtime._host.clear()
    after = flow.snapshot(runtime, [])
    assert all(after[k] == state[k] for k in state if k != 'encoded_storage')
    replacement = native().station
    replacement._txq = [b'x'*1000]
    runtime.station = runtime.modem.station = replacement
    assert flow.snapshot(runtime, [])['native_arq'] == 0


def test_peer_free_flow_rejects_compressed_units():
    from kestrel.flow import NativeFlow
    runtime = native()
    runtime.station.session_compression = 'TEXT'
    with pytest.raises(ValueError, match='compression OFF'):
        NativeFlow().snapshot(runtime, [])


def test_native_downsized_retry_retains_original_arq_credit():
    import os
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('set HFINTEROP_TEST_NATIVE_FLOW=1 with prepared Kestrel')
    from interop_kit import load_kit, validate_kestrel_imports
    load_kit('kestrel').validate()
    validate_kestrel_imports()
    from hfmodem.kestrel.vara import vara_arq as va
    from kestrel.flow import NativeFlow

    class IO(va.VaraIO):
        def tx(self, samples): pass
        def key(self, on): pass
        def log(self, message): pass

    station = va.VaraStationHandshake(['N0CALL'], IO(), bw='2300')
    station.role, station.called, station.caller = 'initiator', 'N1CALL', 'N0CALL'
    station.state, station.step = va.VaraState.CONNECTED, va._I_CONNECTED
    station.turn = va._TURN_OURS
    station.send(bytes(i % 251 for i in range(256)))
    runtime = NS(station=station, sample=0, _host=[], _tx=None,
                 modem=NS(_queued_original=0, _accepted=256,
                          _admission_closing=False, _events=NS(queue=[])))
    observer = NativeFlow()
    first = observer.snapshot(runtime, [])
    assert first['native_arq'] > 0
    queued = sum(map(len, station._txq))
    level = station._tx_pending[2]
    station._retry_data_over()
    station._took_responder_nak()
    assert station._tx_pending[2] < level
    assert sum(map(len, station._txq)) > queued
    retry = observer.snapshot(runtime, [])
    assert all(retry[k] == first[k] for k in ('host_pending', 'native_arq', 'native_free', 'admitted'))


def test_peer_free_encoded_storage_includes_suspended_native_pcm():
    import numpy as np
    from kestrel.flow import NativeFlow
    runtime = native()
    runtime.station._txq = [b'x'*1000]
    base = NativeFlow().snapshot(runtime, [])['encoded_storage']
    original, frozen, calibrated = (np.ones(32) for _ in range(3))
    def resume():
        return original
    completion = NS(done=False, _callbacks=[resume])
    runtime._tx = (NS(pcm=frozen), completion)
    assert NativeFlow().snapshot(runtime, [NS(pcm=calibrated)])['encoded_storage'] == base+3*32*8
