# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import os
import subprocess
import pytest
from test_flow_xaranext import check_capability, check_pipe


def test_opennms_capability():
    check_capability('opennms', 'native-host-pipe')


def test_opennms_native_flow():
    check_pipe('opennms')


def test_opennms_rejects_stale_flow():
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('set HFINTEROP_TEST_NATIVE_FLOW=1 with prepared adapters')
    from interop_kit import load_kit
    k = load_kit('opennms')
    result = subprocess.run(list(map(str, k.station_argv(500, 'N0AAA', True))),
                            input=b'FLOW 480\n', capture_output=True, timeout=30)
    assert result.returncode != 0, 'flow cannot stamp stale state with caller time'
