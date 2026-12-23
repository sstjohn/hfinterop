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


@pytest.mark.parametrize('ft', [0x70, 0x74])
def test_ardopcf_worker_maximum_2000hz_txframe(ft):
    from ardop_admit.ardopcf import geometry
    from ardop_admit.storage_probe import worker_classes
    from throughput_fixtures import payload
    s = native('ardopcf')
    s.host('MYCALL N0AAA', 0)
    s.events()
    worker = worker_classes()(s, 'ardopcf')
    info = geometry(s.lib, ft)
    size = info['carriers'] * info['data_bytes']
    command = f"TXFRAME {info['name']} {payload(0, size).hex()} 0xFF"
    assert worker.cmd.limit == s.lib.bench_command_capacity() - 1
    journal = []
    wire = (command + '\r').encode('ascii')
    for seq, byte in enumerate(wire):
        worker.host([dict(at=0, seq=seq, kind='command', hex=bytes([byte]).hex())], journal)
    assert [r['command'] for r in journal] == [command]
    assert f'TX {ft:02x}' in s.events()
    due = s.next_event()
    assert due is not None and due > 0
    assert s.output(due // 4).any()
    s.complete(due)
    assert s.ready()
