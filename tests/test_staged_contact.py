# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Staged contact cells on the real kit endpoints, over fixture workers that speak each kit's pipe."""
import importlib
from types import SimpleNamespace
from unittest.mock import patch

import pytest

KITS = ('mercury', 'data2g', 'aether', 'ion')


class World:
    """Two fixture workers joined by an ideal link: queued bytes reach the peer at the sender's TIMERS."""
    def __init__(self, kit, bandwidth, shape=None):
        self.kit, self.bandwidth, self.shape, self.pipes, self.connected = kit, bandwidth, shape, {}, False

    def process(self, argv, *args, **kwargs):
        return Pipe(self, argv)


class Pipe:
    def __init__(self, world, argv):
        self.world, self.call = world, argv[5]
        self.side = 'A' if self.call == 'N0CALL' else 'B'
        world.pipes[self.side] = self
        self.sample, self.pending, self.queue, self.admitted = 0, [], bytearray(), 0
        self.process = SimpleNamespace(pid=0, returncode=0)
        self.closed = False

    @property
    def peer(self):
        return self.world.pipes['B' if self.side == 'A' else 'A']

    def read(self, size=0):
        if self.world.kit == 'mercury':
            return dict(ready=True, candidate=True, throughput_eligible=False), b''
        return dict(ready=True, kit=self.world.kit, candidate=True, throughput_eligible=False), b''

    def note(self, **row):
        self.pending.append(row)

    def link(self, command):
        kit, bw = self.world.kit, self.world.bandwidth
        if command == 'CONNECT':
            self.world.connected = True
            row = dict(mercury=dict(native_tnc=f'CONNECTED N0CALL N1CALL {bw}'), aether=dict(state=3), ion=dict(state=3),
                       data2g=dict(line=f'CONNECTED N0CALL N1CALL {bw}'))[kit]
        else:
            row = dict(mercury=dict(native_tnc='DISCONNECTED'), aether=dict(state=5), ion=dict(state=5),
                       data2g=dict(line='DISCONNECTED'))[kit]
        for pipe in self.world.pipes.values():
            pipe.note(**row)

    def flow(self):
        return dict(sample=self.sample, host_pending=len(self.queue), native_arq=0, admitted=self.admitted, state=0,
                    next_sample=self.sample+480, tx_samples=0, encoded_storage=0)

    def request(self, request, pcm=b'', size=0):
        op = request['op']
        if op == 'stage':
            self.sample = request['sample']
            if request['stage'] == 'TIMERS':
                if self.queue:
                    self.peer.note(data_hex=bytes(self.queue).hex())
                    self.queue.clear()
                if self.world.shape and self.side == 'A' and self.world.connected:
                    self.note(**self.world.shape)
            rows, self.pending = self.pending, []
            if self.world.kit != 'mercury':
                rows = [dict(row, sample=self.sample) for row in rows]
            return rows, b''
        if op == 'control':
            self.link(request['command'])
            return [], b''
        if op == 'host':
            if request['kind'] == 'send':
                self.queue.extend(bytes.fromhex(request['hex']))
                self.admitted += len(bytes.fromhex(request['hex']))
            else:
                self.link(bytes.fromhex(request['hex']).decode().split()[0])
            return {}, b''
        if op in ('flow', 'barrier'):
            return self.flow(), b''
        if op == 'offer':
            data = bytes.fromhex(request['hex'])
            self.queue.extend(data)
            self.admitted += len(data)
            return dict(accepted=len(data), host_ack_sample=request['sample'], admission_sample=request['sample']), b''
        if op == 'tx':
            return {}, bytes(size)
        raise ValueError(f'fixture worker has no {op}')

    def close(self):
        self.closed = True
        return dict(returncode=0, error=None, live_processes=0)


def descriptor(kit):
    from single_impl.contracts import KITS as SINGLE
    return dict(status='ready', reason=None, surface=SINGLE[kit]['surface'], source_receipt={}, calibration={},
                bandwidths_hz=SINGLE[kit]['settings'], python='/python', rig=None,
                worker=dict(kind=kit+'-sample-ipc', clock_contract='staged-sample/1', host_stage=True,
                            sample_quantum=6 if kit == 'mercury' else 1, artifact='/artifact',
                            native_heap_bound=2**31, native_static_bytes=0, calibrated=False))


# Admitted shapes in each kit's own form; the uncovered case emits a shape outside them.
ADMITTED = dict(mercury=dict(modes=[dict(shape=dict(mode=12, prefix=-1, nav=1, pattern=-1, geometry=-1, frames=4))]),
                data2g=dict(evidence=dict(tx_shapes=[dict(mode='n10', cap=2, nod=False, maximum_slots=4, maximum_rv=1)])),
                aether=dict(evidence=dict(tx_shapes=dict(frames=[], tail_samples=0))),
                ion=dict(evidence=dict(tx_shapes=[dict(wave=0, code=0, cue=0, slot=0, option=0, maximum_frames=4,
                                                       maximum_bits=4096, spans=[[0, 1024]])])))
UNCOVERED = dict(mercury=dict(native_tx=dict(mode=13, prefix=-1, nav=1, pattern=-1, geometry=-1, frames=1)),
                 data2g=dict(event='NATIVE-TX-SHAPE', shape=dict(mode='w48', cap=2, nod=False, slots=1, rv=0)),
                 aether=dict(event='NATIVE-TX-SHAPE', frames=[dict(control=False, mode=0, rv=0, floor=False, follows=0,
                                                                   bytes=10)], samples=480),
                 ion=dict(event='NATIVE-TX-SHAPE', shape=dict(wave=0, code=1, cue=0, slot=0, option=0, frames=1,
                                                              spans=[[0, 1024]])))


@pytest.fixture
def staged(tmp_path, monkeypatch):
    """A kit's contact cell over fixture workers; `qualified` is 'current', 'missing' or 'stale'."""
    import single_impl.sources as sources
    import sweep_runner
    def build(kit, qualified='current', shape=None):
        d = descriptor(kit)
        bandwidth = d['bandwidths_hz'][-1]
        qualification = importlib.import_module(kit+'.qualification')
        cache = tmp_path/'cache'
        monkeypatch.setattr(sources, 'cache', lambda: cache)
        if qualified != 'missing':
            (cache/kit).mkdir(parents=True, exist_ok=True)
            (cache/kit/'throughput-qualified.json').write_text('{}')
        def validate():
            if qualified == 'stale':
                raise ValueError('stale qualification evidence')
            return d, dict(admissions={str(bw): ADMITTED[kit] for bw in d['bandwidths_hz']})
        monkeypatch.setattr(qualification, 'validate', validate)
        monkeypatch.setattr(qualification, 'endpoint', lambda: d)
        world = World(kit, bandwidth, shape)
        monkeypatch.setattr(importlib.import_module(kit+'.endpoint'), 'Process', world.process)
        monkeypatch.setattr(sweep_runner, 'revalidate', lambda cell: None)
        from interop_sweep import expand
        from single_impl.contracts import KITS as SINGLE
        spec = dict(schema='hfinterop.sweep/1', protocol=SINGLE[kit]['protocol'], stations=[kit], pairs=[[kit, kit]],
                    callers=['A'], bandwidths_hz=[bandwidth], bandwidth_policy='forced-both', scenarios=['smoke-bidi'],
                    root_seed_hex='12'*16, replicates=1, realization_group='review', disk_budget_bytes=10**12,
                    channel=dict(conditions=[dict(model='identity/1', noise_enabled=False)]))
        with patch('sweep_backends.resolve', return_value=d):
            cell = expand(spec)['cells'][0]
        return cell, world
    return build


@pytest.mark.parametrize('kit', KITS)
def test_a_qualified_staged_contact_cell_carries_its_payload(staged, tmp_path, kit):
    import sweep_runner
    cell, world = staged(kit)
    assert cell['capability']['status'] == 'ready'
    assert sweep_runner.endpoint_type(cell['resolved']['endpoints'][0]) is importlib.import_module(kit+'.endpoint').Endpoint
    (tmp_path/'run').mkdir()
    row = sweep_runner.execute(cell, tmp_path/'run', 'test')
    assert row['infrastructure_status'] == 'ok' and row['valid_protocol_observation'], row.get('reason')
    assert row['transfers'] and all(t['success'] for t in row['transfers']), row['transfers']
    assert row['cleanup_status'] == 'ok' and all(pipe.closed for pipe in world.pipes.values())


@pytest.mark.parametrize('kit', KITS)
def test_an_unqualified_staged_contact_cell_is_planned_not_applicable(staged, kit):
    cell, _ = staged(kit, qualified='missing')
    assert (cell['capability']['status'], cell['capability']['reason_code']) == ('not-applicable',
                                                                                 'native-qualification-required')


@pytest.mark.parametrize('kit', KITS)
def test_a_stale_qualification_stops_the_contact_plan(staged, kit):
    with pytest.raises(ValueError, match='stale qualification evidence'):
        staged(kit, qualified='stale')


@pytest.mark.parametrize('kit', KITS)
def test_an_uncovered_tx_shape_is_its_own_outcome(staged, tmp_path, kit):
    import sweep_runner
    cell, _ = staged(kit, shape=UNCOVERED[kit])
    (tmp_path/'run').mkdir()
    row = sweep_runner.execute(cell, tmp_path/'run', 'test')
    assert row['infrastructure_status'] == 'uncovered-tx-shape', (row['infrastructure_status'], row.get('reason'))
    assert row['uncovered_tx_shape'] and 'TX shape' in row['reason']


@pytest.mark.parametrize('scenario', ['smoke-bidi', 'bulk-10k'])
@pytest.mark.parametrize('qualified', [True, False])
def test_hfmodem_ion_pairs_with_ion_for_contact_cells(tmp_path, monkeypatch, scenario, qualified):
    import single_impl.sources as sources
    from interop_sweep import expand
    from single_impl.contracts import ION
    ion = descriptor('ion')
    qualification = importlib.import_module('ion.qualification')
    pipe = dict(status='ready', reason=None, reason_code=None, surface='core-session', bandwidths_hz=[2450],
                source_receipt={}, calibration={}, python='/python', rig=None,
                worker=dict(kind='staged-pipe', clock_contract='staged-sample/1', flow=True, host_stage=True,
                            argv=[], environment={}))
    monkeypatch.setattr(sources, 'cache', lambda: tmp_path)
    if qualified:
        (tmp_path/'ion').mkdir()
        (tmp_path/'ion'/'throughput-qualified.json').write_text('{}')
    monkeypatch.setattr(qualification, 'validate', lambda: (ion, dict(admissions={'2450': ADMITTED['ion']})))
    spec = dict(schema='hfinterop.sweep/1', protocol=ION, stations=['hfmodem-ion', 'ion'], pairs=[['hfmodem-ion', 'ion']],
                callers=['A', 'B'], bandwidths_hz=[2450], bandwidth_policy='forced-both', scenarios=[scenario],
                root_seed_hex='12'*16, replicates=1, realization_group='review', disk_budget_bytes=10**12,
                channel=dict(conditions=[dict(model='identity/1', noise_enabled=False)]))
    with patch('sweep_backends.resolve', side_effect=lambda protocol, station, *_: ion if station == 'ion' else pipe):
        cells = expand(spec, full=True)['cells']
    expected = ('ready', None) if qualified else ('not-applicable', 'native-qualification-required')
    assert len(cells) == 2 and all((c['capability']['status'], c['capability'].get('reason_code')) == expected for c in cells)
