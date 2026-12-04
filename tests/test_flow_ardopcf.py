# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import ctypes
import json
import os

import pytest
from test_flow_xaranext import check_capability


def native(kit):
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('set HFINTEROP_TEST_NATIVE_FLOW=1 with prepared adapters')
    from ardop.sources import cache
    from ardop.native import ArdopB
    receipt = json.loads((cache()/kit/'candidate.json').read_text())
    return ArdopB(receipt['launch'][-1])


def test_ardopcf_capability():
    check_capability('ardopcf', 'ardop-pipe', 'ardop1')


def test_ardopcf_native_flow():
    s = native('ardopcf')
    initial = s.flow()
    assert initial is not None
    assert initial['host_pending'] == initial['native_arq'] == initial['admitted'] == 0
    s.data(b'x'*8192, 0)
    state = s.flow()
    assert state['admitted'] == state['host_pending'] == 8192
    assert state['native_free'] == initial['native_free']-8192
    held = ctypes.c_int.in_dll(s.lib, 'bytQDataInProcessLen')
    held.value = 1024
    state = s.flow()
    assert (state['host_pending'], state['native_arq']) == (7168, 1024)
    assert state['admitted'] == 8192  # moving to ARQ is not another admission
    held.value = 0
    s.lib.ClearDataToSend()
    assert s.flow()['host_pending'] == 0
    assert s.flow()['admitted'] == 8192  # purge is not a negative admission
