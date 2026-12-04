# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
from types import SimpleNamespace
from test_flow_xaranext import check_capability, check_pipe


def test_speedbird_capability():
    check_capability('speedbird', 'native-host-pipe')


def test_speedbird_native_flow():
    check_pipe('speedbird')


def test_speedbird_arq_retransmit_and_pending():
    # Import the adapter only; native DSP is loaded by main, not by this fixture.
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location('flow_speedbird', Path(__file__).parents[1]/'speedbird/adapter.py')
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    tx = SimpleNamespace(buf=bytearray(4096), inflight=[256, 512], resend=None)
    station = SimpleNamespace(session=SimpleNamespace(tx=tx), buffered=lambda: 4352,
                              txs=SimpleNamespace(bursts=[]), admitted=4352)
    assert adapter.native_flow(station) == (3584, 768, 61184, 0)
    tx.inflight.clear()
    tx.resend = 512
    assert adapter.native_flow(station)[:2] == (3584, 768)

    # A smaller retry has not removed the other retained bytes.
    tx.resend = None
    tx.inflight[:] = [128]
    assert adapter.native_flow(station)[:2] == (3584, 768)
    del tx.buf[:128]
    station.buffered = lambda: 4224
    tx.inflight.clear()
    assert adapter.native_flow(station)[:2] == (3584, 640)
