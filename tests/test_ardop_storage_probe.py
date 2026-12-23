# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pure parser storage regressions; no process qualification claims."""
from types import SimpleNamespace

import pytest

from ardop.host import Data, PENDING_ITEM_CHARGE, PENDING_LIMIT, pending_charge
from ardop_admit.storage_probe import worker_classes


def waiting_worker():
    station = SimpleNamespace(ready=lambda: False, clips=0, events=lambda: [], next_event=lambda: 48000,
        flow=lambda: dict(host_pending=0, native_arq=0, native_free=99999, admitted=0, encoded_storage=2882400))
    return worker_classes()(station, 'ardopcf')


def test_zero_length_frame_survives_fragmentation():
    parser = Data('to-modem')
    assert parser.feed(b'\0') == []
    assert parser.feed(b'\0') == [(None, b'')]
    assert not parser.buffer


@pytest.mark.parametrize('kind,frame,size', [('data', '0000', 0), ('data', '0100' + '00'*256, 256),
                                           ('command', '0d', 0), ('command', '4d5943414c4c0d', 6)])
def test_pending_item_and_byte_bound(kind, frame, size):
    worker = waiting_worker()
    count = PENDING_LIMIT // (PENDING_ITEM_CHARGE + size)
    worker.host([dict(at=0, seq=i, kind=kind, hex=frame) for i in range(count)], [])
    reply, _ = worker.request(dict(op='flow', at=0))
    reserved = count * (PENDING_ITEM_CHARGE + size)
    assert reply['pending_host'] == count
    assert reply['flow']['host_memory_reserved'] == reserved
    assert reply['flow']['host_reserved'] == reply['flow']['host_pending'] == count * (size if kind == 'data' else 0)
    assert reply['flow']['native_free'] == max(0, 99999-count * (size if kind == 'data' else 0))
    assert reply['flow']['admitted'] == 0
    with pytest.raises(RuntimeError, match='pending native host admission exceeds bound'):
        worker.host([dict(at=0, seq=count, kind=kind, hex=frame)], [])
    assert len(worker.pending) == count
    assert worker.pending_bytes == reserved <= PENDING_LIMIT
    assert sum(map(pending_charge, worker.pending)) == reserved


def test_empty_frames_keep_admission_semantics_and_release_charge():
    worker = waiting_worker()
    worker.host([dict(at=0, seq=0, kind='data', hex='00000000')], [])
    calls, journal = [], []
    worker.station.ready = lambda: True
    worker.station.data = lambda blob, at: calls.append((blob, at))
    worker.host([], journal)
    assert calls == [(b'', 0), (b'', 0)]
    assert journal == [dict(at=0, submitted_at=0, seq=0, kind='data', bytes=0)] * 2
    assert not worker.pending and worker.pending_bytes == 0
    reply, _ = worker.request(dict(op='flow', at=0))
    assert reply['flow']['host_reserved'] == reply['flow']['admitted'] == 0


def test_fragment_reservation_and_combined_step_release():
    worker = waiting_worker()
    worker.station.combined_step = True
    worker.station.ready = lambda: True
    worker.station.data = lambda blob, at: None
    worker.host([dict(at=0, seq=0, kind='data', hex='000261')], [])
    reply, _ = worker.request(dict(op='flow', at=0))
    assert reply['flow']['host_reserved'] == 1
    worker.host([dict(at=0, seq=1, kind='data', hex='62')], [])
    reply, _ = worker.request(dict(op='flow', at=0))
    assert reply['flow']['host_reserved'] == 2
    assert reply['flow']['host_memory_reserved'] == PENDING_ITEM_CHARGE + 2
    journal = []
    worker.host([], journal, dispatch=True)
    assert worker.pending_bytes == 0 and journal[0]['bytes'] == 2


def test_ipc_audit_bounds_prevalidation_allocation_counterexamples():
    from ardop_admit.storage_audit import counterexamples
    result = counterexamples()
    assert [r['offered_bytes'] for r in result['request_lines']] == [131073, 262145, 1048577]
    assert [r['line_bytes'][0] for r in result['request_lines']] == [131073] * 3
    assert [r['raw_bytes_before_rejection'] for r in result['pcm']] == [0] * 3
    assert all(r['native_calls'] == 0 for rows in result.values() for r in rows)


@pytest.mark.parametrize('n', [-4, 1, 484, 122880])
def test_stage_pcm_rejected_before_read(n):
    worker = waiting_worker()
    worker.station.complete = lambda at: None
    worker.request(dict(op='stage', stage='COMPLETE', at=0))
    worker.request(dict(op='stage', stage='TX-COMPLETE', at=0))
    with pytest.raises(ValueError, match='^invalid input$'):
        worker.input_size(dict(op='stage', stage='RX', at=0, n=n))


def test_stage_order_error_precedes_pcm_error():
    worker = waiting_worker()
    with pytest.raises(ValueError, match='^missing preceding stage$'):
        worker.input_size(dict(op='stage', stage='RX', at=0, n=122880))


def test_command_limit_checks_before_append():
    from ardop.host import Commands
    parser = Commands()
    parser.feed(b'A'*1024)
    with pytest.raises(ValueError, match='^command too long$'):
        parser.feed(b'B'*100000)
    assert parser.buffer == b'A'*1024
