# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native flow regressions; prepared peers are opt-in, never fetched by tests."""
import os
import struct
import subprocess

import pytest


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
