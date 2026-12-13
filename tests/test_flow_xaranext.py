# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native flow regressions; prepared peers are opt-in, never fetched by tests."""
import os
import struct
import subprocess
import json
from pathlib import Path

import pytest


def native_admissions():
    path = os.environ.get('HFINTEROP_TEST_NATIVE_ADMISSIONS')
    assert path, 'Native throughput regressions require fresh admission receipts in HFINTEROP_TEST_NATIVE_ADMISSIONS'
    return json.loads(Path(path).read_text())


def check_capability(kit, kind='native-pipe', protocol='vara'):
    from sweep_backends import saturation_capability
    contract = saturation_capability(protocol, kit, {'worker': {
        'kind': kind, 'clock_contract': 'staged-sample/1'}})
    assert contract and contract['status'] == 'ready'
    assert contract['semantics'] == 'aggregate-host-pending-excludes-arq/1'


def check_pipe(kit):
    from interop_kit import load_kit
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('set HFINTEROP_TEST_NATIVE_FLOW=1 with prepared adapters')
    k = load_kit(kit)
    if kit in ('opennms', 'speedbird'):
        argv = list(map(str, k.station_argv(500, 'N0AAA', True)))
        send = 'DATA'
    else:
        argv = [str(k.PROBE), 'station', '500', 'N0AAA', 'N0BBB', 'true', 'OFF']
        send = 'SEND'
    # No clock progress: bytes must stay pending, and admission is cumulative.
    requests = ['FLOW 0']
    for _ in range(32):
        requests += [send+' '+bytes(range(256)).hex(), 'FLOW 0']
    result = subprocess.run(argv, input=('\n'.join(requests)+'\n').encode(),
                            capture_output=True, timeout=120,
                            env=k.station_env() if hasattr(k, 'station_env') else None)
    assert result.returncode == 0, result.stderr.decode(errors='replace')[-2000:]
    states = []
    data = result.stdout
    while data:
        n, = struct.unpack('<I', data[:4])
        events, data = data[4:4+n].decode(), data[4+n:]
        for line in events.splitlines():
            if line.startswith('FLOW '):
                states.append(list(map(int, line.split()[1:])))
    assert len(states) == 33
    for i, (at, pending, arq, free, admitted, encoded) in enumerate(states):
        assert (at, pending, arq, admitted) == (0, i*256, 0, i*256)
        assert free == states[0][3]-i*256
        assert 0 <= encoded <= 67108864


def test_xaranext_capability():
    check_capability('xaranext')


def test_xaranext_native_flow():
    check_pipe('xaranext')


def test_xaranext_smaller_retry_retains_native_credit(tmp_path, monkeypatch):
    from throughput_plan import build_plans
    from throughput_runner import observe, FlowProcess
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('set HFINTEROP_TEST_NATIVE_FLOW=1 with prepared adapters')
    plans = build_plans('throughput-hf/1', [dict(protocol='vara',
        stations=['verityrf', 'xaranext'],
        pairs=[['verityrf', 'verityrf'], ['verityrf', 'xaranext']], bandwidths_hz=[500])],
        disk_budget=5000000000, root_seed='00000000000000000000000020261203',
        full=True, smoke=True, smoke_cells=6, admissions=native_admissions())['plans']
    # Observe downsizing at its actual sample under the shared queue contract;
    # a timestamp from the former watermark workload is not a stable witness.
    cell = next(c for c in plans[1]['cells'] if c['resolved']['directions'] == ['B->A'])
    credit = FlowProcess.credit
    retry = []
    previous = {}
    def check_raw(endpoint, state):
        credited = credit(endpoint, state)
        prior = previous.get(endpoint.side)
        if prior:
            raw, held = prior
            if (state['admitted'] == raw['admitted'] and state['native_arq'] < raw['native_arq']
                    and state['host_pending']+state['native_arq'] == raw['host_pending']+raw['native_arq']):
                assert credited['host_pending'] == held['host_pending']
                assert credited['native_arq'] == held['native_arq']
                retry.append(state['sample'])
        previous[endpoint.side] = (dict(state), dict(credited))
        return credited
    monkeypatch.setattr(FlowProcess, 'credit', check_raw)
    row = observe(cell, tmp_path, 'native-flow-regression')
    assert retry, 'This native fixture must exercise a smaller retry under the shared limits'
    # Check accounting through the observation cutoff independently of teardown.
    # Full smoke retains any later close/cleanup failure in its result.
    assert row['terminal_sample'] == cell['resolved']['observation_samples'], row.get('reason')
    assert row['termination'] == 'administrative-deadline' and row['useful_bits'] > 0
    assert row['feeder']['max_host_pending_bytes'] <= 16384
