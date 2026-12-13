# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from test_flow_xaranext import check_capability, native_admissions
from test_staged_verityrf import Pipe, trace_run


def test_verityrf_throughput_capability():
    check_capability('verityrf')


def flow(p, at=0):
    events, _ = p.request(f'FLOW {at}')
    line = next(e for e in events.splitlines() if e.startswith('FLOW '))
    return tuple(map(int, line.split()[1:]))


def test_native_admission_while_parked_is_queue_verified():
    p = Pipe()
    try:
        assert flow(p)[:5] == (0, 0, 0, 0, 0)  # idle listener rejects host data
        p.request('CONNECT')
        initial = flow(p)
        assert initial[:5] == (0, 0, 0, 65536, 0)
        # The connect burst is parked: host inputs still reach the native queue.
        for i in range(1, 33):
            p.request(f'HOST 0 {i-1} SEND {bytes(range(256)).hex()}')
            at, pending, arq, free, admitted, encoded = flow(p)
            assert (at, pending, arq, free, admitted) == (0, i*256, 0, 65536-i*256, i*256)
            assert 0 < encoded <= 67108864
    finally:
        p.close()


def test_native_arq_excluded_from_host_pending_in_both_roles():
    trace_run(flow=True)


def test_native_retry_does_not_reclaim_host_credit(tmp_path):
    import os
    import pytest
    from throughput_plan import build_plans
    from throughput_runner import observe
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('set HFINTEROP_TEST_NATIVE_FLOW=1 with prepared adapters')
    plan = build_plans('throughput-hf/1', [dict(protocol='vara', stations=['verityrf'],
                      pairs=[['verityrf', 'verityrf']], bandwidths_hz=[500])],
                      disk_budget=5000000000, root_seed='00000000000000000000000020261203',
                      full=True, smoke=True, smoke_cells=2, admissions=native_admissions())['plans'][0]
    # The reverse-direction filtered control exercises a downsized native retry.
    cell = next(c for c in plan['cells'] if c['channel']['model'] == 'awgn/1')
    row = observe(cell, tmp_path, 'native-flow-regression')
    assert row['infrastructure_status'] == 'ok', row.get('reason')
    assert row['valid_protocol_observation'] and row['useful_bits'] > 0
    assert row['feeder']['max_host_pending_bytes'] <= 16384
