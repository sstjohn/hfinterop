# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from ardop.m0lte_capacity import CAPACITY, declaration
from ardop.native import M0LTE
from ardop_admit.storage_probe import worker_classes
from ardop_admit.m0lte_storage import budget
from ardop_admit.witnesses import exercise, partial, delayed
from test_ardop_admit_integration import flow_endpoint, manifest_inputs


def station():
    native = M0LTE.__new__(M0LTE)
    native.previous, native.at = 0, 0
    native.samples, native.hosts, native.lines, native.staged_bytes = np.array([]), [], [], 0
    native.clips, native.due = 0, None
    native.native_flow = dict(host_pending=0, native_arq=0, native_free=CAPACITY, admitted=0, encoded_storage=0)
    state = dict(native.native_flow)
    def request(request, pcm=b'', size=0):
        if request['op'] == 'barrier':
            added = sum(len(h['hex'])//2 for h in request['host'] if h['kind'] == 'data')
            state['host_pending'] += added
            state['admitted'] += added
            state['native_free'] -= added
        return dict(flow=dict(state), events=[], next_boundary=480), bytes(size)
    native.process = SimpleNamespace(request=request)
    return native


def test_m0lte_capacity_is_shared():
    root = Path(__file__).resolve().parents[1]
    declared = declaration()
    assert M0LTE.capacity == declared['bench_capacity'] == CAPACITY
    assert declared['native_capacity'] == 'unbounded' and 'AcceptHostData' in declared['enforced_by']
    for name in ('Program', 'Demand'):
        text = (root/f'ardop/m0lte/{name}.cs').read_text()
        assert 'Capacity=BenchLimits.Capacity' in text and 'Capacity=65536' not in text
    project = (root/'ardop/m0lte/Adapter.csproj.in').read_text()
    assert 'LogicalName="m0lte-capacity.json"' in project
    assert '/BenchLimits.cs' in project


def test_m0lte_capacity_rejects_before_copy():
    native = station()
    native.data(bytes(CAPACITY), 0)
    with pytest.raises(ValueError, match='native ARQ capacity exceeded'):
        native.data(b'x', 0)
    assert native.flow()['host_pending'] == CAPACITY
    native.timer(0)
    assert native.flow()['admitted'] == CAPACITY and native.flow()['native_free'] == 0
    assert not native.hosts and native.staged_bytes == 0


@pytest.mark.parametrize('at', [-4, 2, 484, 10**100])
def test_m0lte_interval_rejects_before_allocation(at):
    native = station()
    with pytest.raises(ValueError, match='invalid interval'):
        native.timer(at)
    assert native.previous == 0


def test_m0lte_compiled_capacity_mismatch_closes(monkeypatch):
    closed = []
    process = SimpleNamespace(request=lambda *a: (dict(events=[f'CAPACITY {CAPACITY-1}']), b''),
                              close_checked=lambda: closed.append(True))
    monkeypatch.setattr('ardop.ipc.Process', lambda *a, **k: process)
    with pytest.raises(ValueError, match='compiled M0LTE bench capacity differs'):
        M0LTE('adapter.dll')
    assert closed == [True]


@pytest.mark.parametrize('name', ['fill', 'partial', 'delayed'])
def test_m0lte_combined_witnesses(flow_endpoint, name):
    endpoint, worker = flow_endpoint
    worker.station = station()
    endpoint.cell['resolved']['endpoints'][0]['worker']['native_wait'] = dict(kind='combined-sample-step/1')
    if name == 'fill':
        result = exercise(endpoint, lambda event: None, CAPACITY, 1024)
        assert result['fastest_no_idle']['every_host']['offered_bytes'] == 16384
        assert result['stopped_retirement']['flow']['host_reserved'] == 0
    elif name == 'partial':
        result = partial(endpoint)
        assert not result['observations'][2]['admissions']
        assert result['observations'][3]['admissions'][0]['bytes'] == 256
    else:
        result = delayed(endpoint, lambda event: None, CAPACITY)
        assert result['held']['admitted'] == 0
        assert result['released']['admitted'] == 256
        assert result['admissions'][0]['at'] == 0


def test_m0lte_storage_budget():
    result = budget(dict(maximum_encoded_frame=1562, maximum_pcm_samples=(1562*4+256)*240))
    assert result['native_capacity'] == 'unbounded'
    assert result['bench_capacity'] == result['host_capacity'] == CAPACITY
    assert result['fixed_copy_bound'] == sum(t['bytes'] for t in result['terms'])
    assert all(t['enforced_by'] and t['bytes'] > 0 for t in result['terms'])
    assert len({t['name'] for t in result['terms']}) == len(result['terms'])
    assert result['native_storage_bound'] >= CAPACITY and result['encoded_storage_bound'] > 67108864


@pytest.mark.parametrize('kit', ['m0lte', 'besra'])
@pytest.mark.parametrize('bad', [None, 'missing', 'capacity', 'enforcement'])
def test_unbounded_native_capacity_requires_enforcement(manifest_inputs, kit, bad):
    from ardop_admit.manifest import assemble
    for key in ('fixtures', 'demand', 'witnesses'):
        manifest_inputs[key]['kit'] = kit
    storage = manifest_inputs['storage']
    storage.update(native_capacity='unbounded', bench_capacity=CAPACITY, host_capacity=CAPACITY,
                   capacity_enforced_by=declaration()['enforced_by'])
    if bad == 'missing': storage.pop('bench_capacity')
    elif bad == 'capacity': storage['bench_capacity'] -= 1
    elif bad == 'enforcement': storage['capacity_enforced_by'] = ''
    if bad:
        with pytest.raises(ValueError, match='bench capacity'):
            assemble(**manifest_inputs)
    else:
        result = assemble(**manifest_inputs)
        assert result['feeder']['native_capacity'] == 'unbounded'
        assert result['feeder']['bench_capacity'] == CAPACITY


def test_m0lte_worker_fixture_uses_normal_conversion():
    native = station()
    calls = []
    native.fixture = lambda frame, blob: calls.append((frame, blob))
    native.output = lambda n: np.ones(n)*.1
    worker = worker_classes()(native, 'm0lte', dict(policy=__import__('throughput_admission').LEVEL_POLICY, gain=.4))
    worker.request(dict(op='fixture', frame=0x48, hex='01'))
    assert calls == [(0x48, b'\x01')]
    worker.request(dict(op='pull', n=480))
    with pytest.raises(ValueError, match='fresh M0LTE worker'):
        worker.request(dict(op='fixture', frame=0x48, hex='01'))


@pytest.mark.parametrize('wrong_gain', [False, True])
@pytest.mark.parametrize('kit', ['m0lte', 'besra'])
def test_m0lte_worker_gain_retains_converter_tail(tmp_path, monkeypatch, wrong_gain, kit):
    from ardop_admit import bus, worker_gain
    from throughput_admission import LEVEL_POLICY
    from throughput_fixtures import payload
    frames = {0x23: np.sin(np.arange(600)*.2)*.1, 0x74: np.sin(np.arange(840)*.13)*.2}
    gain = .37
    fixture_rows = []
    for ft, samples in frames.items():
        path = tmp_path/f'{ft:x}.f64le'
        (bus(samples, 1)*gain).astype('<f8').tofile(path)
        fixture_rows.append(dict(mode=f'0x{ft:02x}', fixture_seed=0, native_samples=len(samples),
                                 payload_bytes=1024 if ft == 0x74 else 0, path=str(path), peak=float(max(abs(samples)))))
    path = tmp_path/'fixtures.json'
    path.write_text(json.dumps(dict(kit=kit, binding={}, setting_hz=2000, fixtures=fixture_rows,
                                   calibration=dict(policy=LEVEL_POLICY, gain=gain))))
    closed = []
    class Station:
        clips = 0
        def fixture(self, frame, blob):
            assert blob == (payload(0, 1024) if frame == 0x74 else b'')
            self.pcm, self.position = frames[frame], 0
        def output(self, n):
            out = np.zeros(n)
            take = min(n, len(self.pcm)-self.position)
            out[:take] = self.pcm[self.position:self.position+take]
            self.position += take
            return out
        def complete(self, at): pass
        def rx(self, samples, at): pass
        def timer(self, at): pass
        def events(self): return []
        def next_event(self): return None
    class Endpoint:
        def __init__(self, record, side, root, calibration):
            self.worker = worker_classes()(Station(), kit, calibration | dict(gain=gain+(0.1 if wrong_gain else 0)))
            self.process = SimpleNamespace(request=self.worker.request, close_checked=lambda: closed.append(True))
        def handle(self, reply): pass
        def output(self, n):
            _, pcm = self.worker.request(dict(op='pull', n=n))
            return np.frombuffer(pcm, '<f8')
        def barrier(self, at, heard):
            self.worker.request(dict(op='barrier', at=at, n=len(heard), host=[]), np.asarray(heard, '<f8').tobytes())
    monkeypatch.setattr(worker_gain, 'Endpoint', Endpoint)
    monkeypatch.setattr('ardop.sources.validate', lambda kit: dict(binding={}))
    if wrong_gain:
        with pytest.raises(ValueError, match='installed worker setting gain differs'):
            worker_gain.run(tmp_path/'worker', path)
        assert closed == [True]
    else:
        result = worker_gain.run(tmp_path/'worker', path)
        assert result['passed'] and closed == [True, True]
        assert [r['samples'] for r in result['cases']] == [len(x)*4+256 for x in frames.values()]
        assert all(r['maximum_absolute_error'] <= 1e-15 for r in result['cases'])
