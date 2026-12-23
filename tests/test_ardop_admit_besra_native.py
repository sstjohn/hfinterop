# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Opt-in pinned native Besra checks; standalone mode makes no process claim."""
import os
from pathlib import Path

import numpy as np
import pytest

from ardop.besra import Besra
from ardop_admit.besra import capture, defaults
from ardop_admit.besra_native import run
from ardop_admit.besra_storage import audit_source
from ardop_admit.storage_probe import worker_classes
from ardop_admit.witnesses import exercise, partial, delayed


@pytest.fixture(scope='module')
def native_source():
    from ardop.sources import validate, verify_source
    if os.environ.get('HFINTEROP_BESRA_SOURCE'):
        root = Path(os.environ['HFINTEROP_BESRA_SOURCE']).resolve()
        verify_source('besra', root)
        record = dict(source_copy=str(root), binding={})
    elif os.environ.get('HFINTEROP_TEST_NATIVE_FLOW') == '1':
        record = validate('besra')
        root = Path(record['source_copy'])
    else:
        pytest.skip('opt-in pinned native Besra checks')
    return root, audit_source(record)


def test_besra_native_capacity_and_rejection(native_source):
    check(native_source, 'capacity')


@pytest.mark.parametrize('name', ['fill', 'partial', 'delayed'])
def test_besra_native_worker_witnesses(native_source, name):
    check(native_source, 'witness', name)


@pytest.mark.parametrize('hz,count', [(200,106), (500,114), (1000,114), (2000,122)])
def test_besra_native_fixture_inventory(native_source, tmp_path, hz, count):
    check(native_source, 'inventory', tmp_path, hz, count)


def test_besra_native_worker_gain(native_source):
    check(native_source, 'gain')


def test_besra_native_ignores_installed_hfmodem(native_source, tmp_path, monkeypatch):
    import importlib.util
    import sys
    package = tmp_path/'site-packages'/'hfmodem'
    package.mkdir(parents=True)
    path = package/'__init__.py'
    path.write_text("raise_if_used = 'installed shadow'\n")
    spec = importlib.util.spec_from_file_location('hfmodem', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, 'hfmodem', module)
    monkeypatch.syspath_prepend(str(package.parent))
    monkeypatch.setenv('PYTHONPATH', str(package.parent))
    with pytest.raises(RuntimeError, match='hfmodem imported from outside.*use a fresh worker and rerun setup'):
        Besra(native_source[0])
    check(native_source, 'capacity')
    assert sys.modules['hfmodem'] is module


def check(native_source, name, *args):
    root, _ = native_source
    result = run(root, __file__, root, name, *args)
    assert result.returncode == 0, result.stdout+result.stderr


def capacity(native_source):
    root, audit = native_source
    station = Besra(root)
    assert defaults(station)['burst'] is False
    capacity = audit['native_capacity']
    assert station.modem._session.host_buffer_limit == capacity
    station.data(bytes(capacity), 0)
    assert station.flow()['host_pending'] == station.flow()['admitted'] == capacity
    assert station.flow()['native_free'] == 0
    with pytest.raises(ValueError, match='transmit buffer full'):
        station.data(b'x', 0)
    assert station.flow()['host_pending'] == station.flow()['admitted'] == capacity
    station.host('PURGEBUFFER', 0)
    assert station.flow()['native_free'] == capacity


def witness(native_source, name):
    root, audit = native_source
    station = Besra(root)
    from test_ardop_admit_integration import flow_endpoint
    with pytest.MonkeyPatch.context() as patch:
        endpoint, worker = flow_endpoint.__wrapped__(patch)
        worker.station, worker.kit = station, 'besra'
        witness_checks(endpoint, audit, name)


def witness_checks(endpoint, audit, name):
    endpoint.cell['resolved']['endpoints'][0]['source_receipt'] = dict(kit='besra')
    if name == 'fill':
        result = exercise(endpoint, lambda event: None, audit['native_capacity'], 512)
        assert result['fastest_no_idle']['every_host']['offered_bytes'] == 16384
        assert result['stopped_retirement']['flow']['native_free'] == audit['native_capacity']-16384
    elif name == 'partial':
        assert partial(endpoint)['observations'][-1]['flow']['admitted'] == 256
    else:
        assert delayed(endpoint, lambda event: None, audit['native_capacity'])['released_at'] == 4


def inventory_check(native_source, directory, hz, count):
    from ardop_admit.rates import mode_rates
    hz, count = int(hz), int(count)
    result = capture(Path(directory)/'capture', native_source[0], hz)
    rows = result['fixtures']
    assert len(rows) == count and not result['level_errors']
    assert all(r['adapter_equal'] and r['native_complete_burst'] for r in rows)
    assert max(r['peak_db'] for r in rows) == pytest.approx(0, abs=1e-10)
    modes = mode_rates(result['inventories'][str(hz)], result['geometry'], result['events'])
    assert max(m['maximum_payload'] for m in modes) == {200:64,500:128,1000:256,2000:512}[hz]
    assert all(0 < m['rate_ceiling_bps'] <= 32768 and m['native_events'] for m in modes)


def gain(native_source):
    from ardop_admit import bus
    from throughput_admission import LEVEL_POLICY
    for ft, blob in ((0x23,b''), (0x71,bytes(range(256))*2)):
        station = Besra(native_source[0])
        station.fixture(ft, blob)
        expected = bus(station.output(station.next_event()//4), 1)*.4
        worker = worker_classes()(Besra(native_source[0]), 'besra', dict(policy=LEVEL_POLICY, gain=.4))
        worker.request(dict(op='fixture', frame=ft, hex=blob.hex()))
        chunks, at = [], 0
        while at < len(expected):
            n = min(480,len(expected)-at)
            _, raw = worker.request(dict(op='pull', n=n))
            chunks.append(np.frombuffer(raw,'<f8'))
            at += n
            worker.request(dict(op='barrier', at=at, n=n, host=[]), bytes(n*8))
        np.testing.assert_allclose(np.concatenate(chunks), expected, rtol=0, atol=1e-15)
        with pytest.raises(ValueError, match='fresh Besra worker'):
            worker.request(dict(op='fixture', frame=ft, hex=blob.hex()))


if __name__ == '__main__':
    import sys
    root, name, *args = sys.argv[1:]
    record = dict(source_copy=root, binding={})
    checks = dict(capacity=capacity, witness=witness, inventory=inventory_check, gain=gain)
    checks[name]((Path(root), audit_source(record)), *args)
