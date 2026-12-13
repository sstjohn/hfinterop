# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from types import SimpleNamespace
import pytest


def station(accept=True):
    s = SimpleNamespace(clips=0, pending=0, admitted=0, available=False,
                        ready=lambda: s.available, events=lambda: [], next_event=lambda: None)
    s.flow = lambda: dict(host_pending=s.pending, native_arq=0, native_free=8192-s.pending,
                          admitted=s.admitted, encoded_storage=0)
    def data(blob, at):
        if accept:
            s.pending += len(blob)
            s.admitted += len(blob)
    s.data = data
    return s


@pytest.mark.parametrize('kit', ['ardopcf', 'ardopb', 'besra'])
def test_partial_wire_and_delayed_native_admission(kit):
    from ardop.worker import BoundaryWorker
    s = station()
    worker = BoundaryWorker(s, kit)
    journal = []
    worker.host([dict(at=0, seq=0, kind='data', hex='00046162')], journal)
    reply, _ = worker.request(dict(op='flow', at=0))
    assert reply['flow']['host_pending'] == reply['flow']['host_reserved'] == 2  # exclude framing bytes
    assert reply['flow']['native_free'] == 8190
    assert reply['flow']['admitted'] == 0
    worker.host([dict(at=0, seq=1, kind='data', hex='6364')], journal)
    reply, _ = worker.request(dict(op='flow', at=0))
    assert reply['flow']['host_pending'] == reply['flow']['host_reserved'] == 4
    assert reply['flow']['native_free'] == 8188
    assert reply['flow']['admitted'] == 0
    s.available = True
    worker.at = 480
    worker.host([], journal)
    reply, _ = worker.request(dict(op='flow', at=480))
    assert reply['flow']['host_pending'] == reply['flow']['admitted'] == 4
    assert reply['flow']['host_reserved'] == 0
    assert journal == [dict(at=480, submitted_at=0, seq=1, kind='data', bytes=4)]


def test_rejected_native_write_is_not_counted():
    from ardop.worker import BoundaryWorker
    s = station(accept=False)
    s.available = True
    worker = BoundaryWorker(s, 'ardopcf')
    with pytest.raises(ValueError, match='native parser admission'):
        worker.host([dict(at=0, seq=0, kind='data', hex='00026162')], [])
    assert worker.admitted_bytes == 0
