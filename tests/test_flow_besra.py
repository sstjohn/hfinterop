# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from types import SimpleNamespace
from test_flow_xaranext import check_capability


def test_besra_capability():
    check_capability('besra', 'ardop-pipe', 'ardop1')


def test_besra_native_queue_states():
    from ardop.besra import Besra
    from ardop.clock import TransmitQueue
    import numpy as np
    s = Besra.__new__(Besra)
    session = SimpleNamespace(_outbound=bytearray(8192), _in_process=1024,
                              host_buffer_limit=65536, _close_requested=False,
                              _disc_repeating=False, accepted_total=8192)
    s.modem = SimpleNamespace(_session=session, _codec_online=True)
    s.tx = TransmitQueue()
    s.admitted = 8192
    state = s.flow()
    assert (state['host_pending'], state['native_arq'], state['native_free']) == (7168, 1024, 57344)
    # ACK removes the native prefix, opening storage without changing admission.
    del session._outbound[:1024]
    session._in_process = 0
    assert s.flow()['native_free'] == 58368
    assert s.flow()['admitted'] == 8192
    s.tx.enqueue(0, np.zeros(1200))
    assert s.flow()['encoded_storage'] == 9600
    session._close_requested = True
    assert s.flow()['native_free'] == 0
    s.modem._session = None
    assert s.flow()['host_pending'] == s.flow()['native_arq'] == s.flow()['native_free'] == 0
