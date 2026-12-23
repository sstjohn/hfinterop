# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pure admission plumbing regressions; native qualification remains separate."""
import json
from types import SimpleNamespace

import numpy as np
import pytest

from ardop.audio import Convert
from ardop_admit.storage_probe import worker_classes
from ardop_admit.rates import mode_rates
from ardop_admit.manifest import assemble, retained
from ardop_admit.witnesses import exercise, partial, delayed, NAMES
from throughput_admission import LEVEL_POLICY
from throughput_fixtures import retain, setting_calibration


@pytest.mark.parametrize('modulation,bits', [('4FSK', 2), ('4PSK', 2), ('8PSK', 3), ('16QAM', 4)])
def test_rate_ceiling_comes_from_native_symbol_geometry(modulation, bits):
    row = mode_rates([dict(id='x', kind='data')], {'x': dict(modulation=modulation, carriers=8,
                     baud=100, data_bytes=128, rs_bytes=64)}, {'x': ['TX x']})[0]
    assert row['rate_ceiling_bps'] == 800 * bits
    assert row['maximum_payload'] == 1024
    assert row['native_events'] == ['TX x']


def test_control_rate_is_positive_signaling_with_no_payload():
    row = mode_rates([dict(id='x', kind='control')], {'x': dict(modulation='4FSK', carriers=1,
                     baud=50, data_bytes=12, rs_bytes=4)}, {'x': ['TX x']})[0]
    assert row['rate_ceiling_bps'] == 100 and row['maximum_payload'] == 0


@pytest.mark.parametrize('kit', ['ardopcf', 'm0lte', 'besra'])
def test_worker_applies_one_setting_gain_after_conversion(kit):
    station = SimpleNamespace(output=lambda n: np.arange(n, dtype=float)/1000, clips=0,
                              events=lambda: [], next_event=lambda: None)
    worker = worker_classes()(station, kit, dict(policy=LEVEL_POLICY, gain=.4))
    _, raw = worker.request(dict(op='pull', n=480))
    expected = Convert().up(np.arange(120, dtype=float)/1000) * .4
    np.testing.assert_array_equal(np.frombuffer(raw, '<f8'), expected)


@pytest.fixture
def flow_endpoint(monkeypatch):
    from sweep_runner import ArdopEndpoint
    from throughput_runner import FlowArdop
    station = SimpleNamespace(clips=0, admitted=0, pending=0, available=True, due=None, connect=False)
    station.ready = lambda: station.available
    station.events = lambda: []
    station.next_event = lambda: station.due
    station.flow = lambda: dict(host_pending=station.pending, native_arq=0,
                                native_free=99999-station.pending if station.available else 0,
                                admitted=station.admitted, encoded_storage=2882400)
    def data(blob, at):
        station.admitted += len(blob)
        station.pending += len(blob)
    def host(command, at):
        if command.startswith('ARQCALL '):
            station.connect = True
    def timer(at):
        if station.connect:
            station.available, station.due, station.connect = False, 8, False
    def complete(at):
        if station.due is not None and at >= station.due:
            station.available, station.due = True, None
    station.data, station.host, station.complete = data, host, complete
    station.rx = lambda samples, at: None
    station.timer = timer
    station.output = lambda n: np.zeros(n)
    worker = worker_classes()(station, 'ardopcf')
    def request(self, req, samples=None, size=0):
        return worker.request(req, b'' if samples is None else np.asarray(samples, '<f8').tobytes())
    monkeypatch.setattr(ArdopEndpoint, 'request', request)
    endpoint = FlowArdop.__new__(FlowArdop)
    endpoint.native = SimpleNamespace(process=SimpleNamespace(write_chunk=None))
    endpoint.cell = dict(resolved=dict(endpoints=[dict(worker={}), dict(worker={})], native_controls={}))
    endpoint.side, endpoint.remote = 'A', 'N1CALL'
    endpoint.now = endpoint.host_sequence = 0
    endpoint.initial_commands = ()
    endpoint.emit = lambda event: None
    endpoint.next_event = None
    return endpoint, worker


def test_fastest_and_stopped_producers_require_high_and_unchanged_credit(flow_endpoint):
    endpoint, _ = flow_endpoint
    result = exercise(endpoint, lambda row: None, 100000, 1024)
    assert result['fastest_no_idle']['every_host']['offered_bytes'] == 16384
    assert result['stopped_retirement']['unchanged_stages'] == 32


def test_partial_producer_checks_parser_admission_not_pipe_writes(flow_endpoint):
    endpoint, _ = flow_endpoint
    result = partial(endpoint)
    assert result['observations'][1]['flow']['host_reserved'] == 17
    assert result['observations'][2]['admissions'][0]['bytes'] == 256


def test_delayed_producer_settles_actual_timestamp_without_memory_charge_as_payload(flow_endpoint):
    endpoint, worker = flow_endpoint
    result = delayed(endpoint, lambda row: None, 100000)
    assert result['held']['host_reserved'] == 16384
    assert result['held']['host_memory_reserved'] > 16384
    assert result['held']['native_free'] == result['held']['admitted'] == 0
    assert result['wait_boundary'] == result['released_at'] == 8
    assert result['offered_bytes'] == result['released']['admitted'] == 16384
    assert result['admissions'] == [dict(submitted_at=4, at=8, seq=seq, kind='data', bytes=256)
                                    for seq in range(1, 65)]
    assert worker.pending_bytes == 0


def test_feeder_does_not_offer_during_zero_credit_native_wait(flow_endpoint):
    from ardop_admit.witnesses import start, finish
    from throughput_workload import Feeder, Payload, HIGH
    endpoint, worker = flow_endpoint
    start(endpoint)
    endpoint.command('CONNECT', 0)
    assert worker.station.available
    finish(endpoint)
    endpoint.pull_tx(4, 0)
    start(endpoint, 4, np.zeros(4))
    feeder = Feeder(Payload('A', HIGH), endpoint, lambda row: None, native_bound=100000)
    feeder.stage(4, deadline=48000)
    assert endpoint.snapshot(4)['native_free'] == 0
    assert feeder.blocked_stages == 1
    assert feeder.sequence == feeder.offered == feeder.reserved_bytes == worker.pending_bytes == 0


@pytest.mark.parametrize('failure', ['no_wait', 'inline', 'timestamp', 'sequence', 'duplicate'])
def test_delayed_producer_rejects_missing_deferral_or_false_admissions(flow_endpoint, failure):
    endpoint, worker = flow_endpoint
    if failure == 'no_wait':
        worker.station.timer = lambda at: None
    request = endpoint.request
    def corrupt(req, samples=None, size=0):
        if failure == 'inline' and req['op'] == 'host' and req['at'] == 4:
            worker.station.available = True
        reply, pcm = request(req, samples, size)
        rows = reply['host_admissions']
        if rows and rows[0]['kind'] == 'data' and rows[0]['at'] > 4:
            if failure == 'timestamp': rows[0]['at'] = 4
            elif failure == 'sequence': rows[0]['seq'] += 1
            elif failure == 'duplicate': rows.append(dict(rows[0]))
        return reply, pcm
    endpoint.request = corrupt
    with pytest.raises(ValueError, match='native wait|native admission'):
        delayed(endpoint, lambda row: None, 100000)


def test_old_reservation_and_new_inline_offer_are_counted_once(flow_endpoint):
    from ardop_admit.witnesses import start
    endpoint, worker = flow_endpoint
    start(endpoint)
    # Other host parsers can expose storage credit independently of readiness.
    flow = worker.station.flow
    worker.station.flow = lambda: flow() | dict(native_free=99999-worker.station.pending)
    worker.station.available = False
    assert endpoint.offer(bytes(256), 0, 0)['reserved']
    worker.station.available = True
    assert endpoint.offer(bytes(256), 256, 0)['accepted'] == 256
    assert endpoint.drain_admissions(0) == [dict(bytes=256, sample=0)]
    assert endpoint.drain_admissions(0) == []
    assert worker.admitted_bytes == 512


@pytest.fixture
def manifest_inputs(tmp_path, monkeypatch):
    from interop_sweep import harness_identity
    monkeypatch.setattr('ardop_admit.manifest.validate_demand', lambda *args: [])
    modes = [dict(id='data', kind='data'), dict(id='control', kind='control')]
    for name in ('calibration', 'fixtures'):
        (tmp_path/name).mkdir()
    captures = [('data', seed, np.full(128, .2)) for seed in range(4)] + [('control', 0, np.full(128, .4))]
    calibration = setting_calibration(tmp_path/'calibration', 200, captures, modes)
    rows = [retain(tmp_path/'fixtures', mode, seed, 16 if mode == 'data' else 0, samples * calibration['gain'],
                   native_complete_burst=True, adapter_equal=True, gain=calibration['gain']) for mode, seed, samples in captures]
    binding = dict(source='test')
    fixtures = dict(kit='ardopcf', setting_hz=200, binding=binding, calibration=calibration,
        fixtures=rows, inventories={'200': modes}, missing_modes=[], level_errors=[],
        readback={'200': ['CMD ARQBW 200FORCED']}, events={mode['id']: ['TX '+mode['id']] for mode in modes},
        geometry={mode['id']: dict(modulation='4FSK', baud=50, carriers=1, data_bytes=16, rs_bytes=4) for mode in modes})
    artifact = tmp_path/'artifact.json'
    artifact.write_text(json.dumps(fixtures))
    ref = retained(artifact)
    return dict(fixtures=fixtures, demand=dict(kit='ardopcf', setting_hz=200, maximum_bytes=128),
        storage=dict(binding=binding, terms=[dict(bytes=100)], fixed_copy_bound=100, host_capacity=99999,
                     native_storage_bound=100000, encoded_storage_bound=2882400, tests_passed=True,
                     native_audit=ref, tests=ref),
        witnesses=dict(binding=binding, harness=harness_identity(), kit='ardopcf', setting_hz=200, tests={name: dict(passed=True) for name in NAMES},
                       cleanup=[dict(error=None, live_processes=0, returncode=0)], journal=ref),
        worker_gain=dict(binding=binding, harness=harness_identity(), setting_hz=200, gain=calibration['gain'], passed=True, fixtures=ref, cases=[ref]),
        descriptor=dict(source_receipt=dict(binding=binding), calibration=calibration))


@pytest.mark.parametrize('kit', ['ardopcf', 'm0lte', 'besra'])
def test_shared_manifest_preserves_inventory_and_observed_events(manifest_inputs, kit):
    for key in ('fixtures', 'demand', 'witnesses'):
        manifest_inputs[key]['kit'] = kit
    if kit == 'm0lte':
        from ardop.m0lte_capacity import declaration
        cap = declaration()
        manifest_inputs['storage'].update(native_capacity='unbounded', bench_capacity=cap['bench_capacity'],
            host_capacity=cap['bench_capacity'], capacity_enforced_by=cap['enforced_by'])
    result = assemble(**manifest_inputs)
    assert [(m['id'], m['kind']) for m in result['modes']] == [('data', 'data'), ('control', 'control')]
    assert result['feeder']['largest_burst_bytes'] == 128
    assert result['feeder']['tests'] == dict.fromkeys(NAMES, True)
    assert result['modes'][0]['native_events'] == ['TX data']


@pytest.mark.parametrize('failure', ['witness', 'storage', 'gain', 'seed', 'source', 'file', 'demand', 'harness'])
def test_manifest_refuses_missing_or_stale_evidence(manifest_inputs, failure, monkeypatch):
    data = manifest_inputs
    if failure == 'witness': data['witnesses']['tests']['partial_io']['passed'] = False
    elif failure == 'storage': data['storage']['fixed_copy_bound'] += 1
    elif failure == 'gain': data['worker_gain']['gain'] += 1
    elif failure == 'seed': data['fixtures']['fixtures'].pop()
    elif failure == 'source': data['fixtures']['binding'] = {}
    elif failure == 'demand': monkeypatch.setattr('ardop_admit.manifest.validate_demand', lambda *args: ['stale native demand'])
    elif failure == 'harness': data['witnesses']['harness'] = {}
    else:
        from pathlib import Path
        Path(data['fixtures']['fixtures'][0]['path']).write_bytes(b'changed')
    with pytest.raises(ValueError):
        assemble(**data)


@pytest.fixture
def selfpair_run(tmp_path, monkeypatch):
    from ardop_admit import selfpair
    cells = [dict(channel=dict(model='identity/1'), resolved=dict(
        directions=[direction], comparison=dict(blocked_reasons=[])))
        for direction in ('A->B', 'B->A')]
    monkeypatch.setattr(selfpair, 'build_plans', lambda *a, **k: dict(plans=[dict(cells=cells)]))
    monkeypatch.setattr(selfpair, 'require_validation', lambda *a: 'checked')
    rows = [dict(infrastructure_status='ok', valid_protocol_observation=True, connected=True,
        cleanup_status='ok', useful_bits=16576, protocol_outcome='administrative-deadline',
        close_status=status, close_deadline_status=deadline,
        transfers=[dict(success=False, integrity_failure=False, unique_correct_bytes=2072)])
        for status, deadline in (('orderly', 'orderly'), ('draining-at-cutoff', 'administrative-deadline'))]
    calls = []
    def observe(cell, directory, validation):
        assert validation == 'checked'
        calls.append(cell)
        return rows[len(calls)-1]
    monkeypatch.setattr(selfpair, 'observe', observe)
    receipt = tmp_path/'admission.json'
    receipt.write_text(json.dumps(dict(feeder=dict(native_round_demand=dict(kit='ardopcf', setting_hz=200)))))
    out = tmp_path/'pairs'
    return SimpleNamespace(run=lambda: selfpair.run(receipt, out, 'validation'),
                           rows=rows, cells=cells, calls=calls, out=out)


def test_selfpair_accepts_bounded_drain_without_claiming_delivery_or_close(selfpair_run):
    case = selfpair_run
    case.run()
    assert len(case.calls) == 2
    assert json.loads((case.out/'assessment.json').read_text())['passed']
    for index, row in enumerate(case.rows):
        assert json.loads((case.out/str(index)/'result.json').read_text()) == row


@pytest.mark.parametrize('failure', [
    dict(close_status='administrative-deadline'), dict(close_status='link-failure'),
    dict(close_status='infrastructure-failure'), dict(close_status=None),
    dict(infrastructure_status='adapter-crash'), dict(valid_protocol_observation=False),
    dict(connected=False), dict(cleanup_status='failed'), dict(useful_bits=0),
    dict(transfers=[dict(integrity_failure=True)]),
])
@pytest.mark.parametrize('index', [0, 1])
def test_selfpair_retains_failure_and_stops_before_next_session(selfpair_run, failure, index):
    case = selfpair_run
    case.rows[index].update(failure)
    with pytest.raises(ValueError, match='self-pair failed'):
        case.run()
    assert len(case.calls) == index+1
    assert json.loads((case.out/str(index)/'result.json').read_text()) == case.rows[index]
    assert not (case.out/'assessment.json').exists()


def test_selfpair_still_refuses_comparison_blockers(selfpair_run):
    case = selfpair_run
    case.cells[1]['resolved']['comparison']['blocked_reasons'] = ['stale receipt']
    with pytest.raises(ValueError, match='admission blocked'):
        case.run()
    assert not case.calls
