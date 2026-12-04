# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from test_flow_xaranext import check_capability
from test_flow_ardopcf import native


def test_ardopb_capability():
    check_capability('ardopb', 'ardop-pipe', 'ardop1')


def test_ardopb_native_admission():
    s = native('ardopb')
    initial = s.flow()
    assert initial['admitted'] == 0
    s.data(b'x'*256, 0)
    state = s.flow()
    assert state['admitted'] == state['host_pending'] == 256
    assert state['native_arq'] == 0
    s.data(b'y'*(state['native_free']+1), 0)
    assert s.flow() == state  # native rejection cannot advance admission
