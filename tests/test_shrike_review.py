# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Integrated review regressions, using the real clock, feeder and report."""
import json
from types import SimpleNamespace as NS

import pytest


@pytest.fixture
def observation(monkeypatch, tmp_path):
    import numpy as np
    import sweep_backends
    import throughput_runner as runner
    from throughput_plan import build_plans
    from throughput_workload import Payload

    descriptor = dict(status='ready', reason=None, surface='native-host-parser',
                      bandwidths_hz=[500], source_receipt={}, calibration={},
                      worker={'kind': 'synthetic', 'clock_contract': 'staged-sample/1',
                              'host_stage': True, 'same_sample_rounds': True})
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *a, **k: descriptor)
    selection = [dict(protocol=p, stations=[p], pairs=[[p, p]], bandwidths_hz=[500])
                 for p in ('vara', 'ardop1')]
    cell = build_plans('characterize-hf/1', selection, disk_budget=70000000000,
                       root_seed='0'*32, smoke=True, smoke_cells=1)['plans'][0]['cells'][0]
    cell.update(protocol='pactor3', caller='A')
    r = cell['resolved']
    r.update(directions=['A->B'], observation_samples=50000, capture_samples=51000,
             setting_identity='p3-fixed-work-v1')
    r['deadlines'].update(connect_seconds=.5, close_seconds=.001)
    r['workload'] = r['workload'] | dict(post_close_seconds=0)
    # These are scheduling/report fixtures; native qualification is independent.
    monkeypatch.setattr(runner, 'revalidate', lambda c: None)
    if hasattr(runner, 'demand_defect'):
        monkeypatch.setattr(runner, 'demand_defect', lambda *a: None)

    class Channel:
        spec = NS(blackouts=[])
        def receipt(self): return {'linear_valid': True}
    channels = NS(ab=Channel(), ba=Channel(), advance=lambda a, b: (b, a))
    monkeypatch.setattr(runner, 'Duplex', lambda *a, **k: channels)
    monkeypatch.setattr(runner, 'received_snr', lambda receipt: None)

    def run(*, admission='inline', level='PACTOR-3', early=False, consume=True, payload_size=None, protocol='pactor3'):
        cell['protocol'] = protocol
        r['setting_identity'] = 'p4-staged-v1' if protocol == 'pactor4' else 'p3-fixed-work-v1'
        if payload_size is not None:
            r['workload'] = r['workload'] | dict(payload_bytes=payload_size)
        endpoints = {}
        class Endpoint:
            sample_quantum = 1
            host_pipe = False
            def __init__(self, desc, cell, side, root, emit):
                self.descriptor = desc
                self.side = side
                self.got = bytearray()
                self.connected_sample = self.disconnected_sample = self.terminal_type = self.next_event = None
                self.cleanup_status = 'ok'
                self.pactor_state = {'protocol': level, 'goodbye_acked': True}
                self.delivered_levels = set()
                self.pending = self.reserved = self.admitted = self.arq = 0
                self.batch = []
                self.admissions = []
                self.offers = []
                self.hosts = []
                self.consumed = self.deadline_consumed = self.delivered = self.continuation = False
                endpoints[side] = self
            def command(self, command, at):
                if command in ('CONNECT', 'DISCONNECT'):
                    for e in endpoints.values():
                        if command == 'CONNECT': e.connected_sample = at
                        else: e.disconnected_sample = at
            def stage(self, stage, at, samples=None):
                if stage == 'HOST':
                    if self.offers: self.hosts.append((at, self.pending))
                    self.admitted += self.reserved
                    self.reserved = 0
                    self.admissions.extend(dict(bytes=n, sample=at) for n in self.batch)
                    self.batch = []
                if stage == 'TIMERS' and consume and self.pending and not self.consumed:
                    self.pending -= 20
                    self.arq += 20
                    self.consumed = self.continuation = True
                if stage == 'TIMERS' and consume and self.pending and at == r['observation_samples'] and not self.deadline_consumed:
                    self.pending -= 20
                    self.arq += 20
                    self.deadline_consumed = self.continuation = True
                if stage == 'RX' and self.side == 'B' and endpoints['A'].offers and not self.delivered:
                    self.got.extend(Payload('A', r['workload']['payload_bytes']).read(0, 100))
                    self.delivered_levels.add(level)
                    self.delivered = True
                    if early: self.terminal_type = 'arq-timeout'
            def barrier(self, at):
                self.next_event = at if self.continuation else None
                self.continuation = False
            def pull_tx(self, count, at): return np.zeros(count)
            def close(self): pass
            def snapshot(self, at):
                return dict(sample=at, host_pending=self.pending, host_reserved=self.reserved,
                            native_arq=self.arq, native_free=65536-self.pending-self.arq,
                            admitted=self.admitted)
            def offer(self, blob, offset, at):
                assert blob == Payload('A', r['workload']['payload_bytes']).read(offset, len(blob))
                self.offers.append((at, offset, len(blob)))
                self.pending += len(blob)
                if admission == 'inline': self.admitted += len(blob)
                else:
                    self.reserved += len(blob)
                    self.batch.append(len(blob))
                return dict(accepted=len(blob) if admission == 'inline' else 0,
                            host_ack_sample=at, admission_sample=at if admission == 'inline' else None,
                            **({admission: True} if admission != 'inline' else {}))
            def drain_admissions(self, at):
                if admission != 'reserved': return []
                rows, self.admissions = self.admissions, []
                return rows
            def settle_offer(self, at):
                assert not self.reserved
                count = sum(a['bytes'] for a in self.admissions)
                self.admissions = []
                return dict(accepted=count, admission_sample=at)

        monkeypatch.setattr(runner, 'endpoint_class', lambda d: Endpoint)
        row = runner.observe(cell, tmp_path, 'fixture')
        assert row['infrastructure_status'] == 'ok', row
        assert row['cleanup_status'] == 'ok'
        events = [json.loads(line) for line in (tmp_path/'events.jsonl').read_text().splitlines()]
        return row, endpoints, events
    return run


@pytest.mark.parametrize('admission', ['inline', 'reserved', 'queued'])
def test_peer_free_review_every_host_refills_same_sample(observation, admission):
    from throughput_workload import HIGH
    row, endpoints, events = observation(admission=admission)
    sender = endpoints['A']
    assert sender.hosts[:2] == [(sender.hosts[0][0], HIGH)]*2
    first = sender.hosts[0][0]
    assert sender.offers[-1] == (first, HIGH, 20)
    assert [h for h in sender.hosts if h[0] == 50000] == [(50000, HIGH), (50000, HIGH-20)]
    assert row['feeder']['offered_bytes'] == HIGH+20
    assert row['feeder']['unsettled_reserved_bytes'] == 0
    offers = [e for e in events if e['event'] == 'HOST-OFFER']
    admissions = [e for e in events if e['event'] == 'NATIVE-ADMISSION']
    assert [(e['sample'], e['offset'], e['bytes']) for e in offers] == sender.offers
    assert [(e['sample'], e['offset'], e['bytes']) for e in admissions] == sender.offers
    assert all(e['sample'] < row['observation_samples'] for e in offers)


@pytest.mark.parametrize('early', [False, True])
@pytest.mark.parametrize('protocol,level', [('pactor3', 'PACTOR-1'), ('pactor3', 'PACTOR-3'),
                                           ('pactor4', 'PACTOR-1'), ('pactor4', 'PACTOR-3'),
                                           ('pactor4', 'PACTOR-4')])
def test_peer_free_review_requested_level_report_and_aggregate(observation, protocol, level, early):
    from interop_metrics import aggregate
    from throughput_report import summarize, observation_blocked_reasons
    row, _, _ = observation(protocol=protocol, level=level, early=early, consume=False, payload_size=100)
    fallback = level != 'PACTOR-' + protocol[-1]
    assert row['valid_protocol_observation']
    assert row['useful_bits'] == 800
    assert row['transfers'][0]['unique_correct_bytes'] == 100
    assert not row['transfers'][0]['integrity_failure']
    assert row['transfers'][0]['success']
    assert row['transfers'][0]['completion_conditioned_goodput_bps'] > 0
    assert row['termination'] == ('arq-timeout' if early else
                                 'requested-level-not-delivered' if fallback else 'delivery')
    table = summarize([row])['table'][0]
    common = aggregate([row], requested=1)
    if fallback:
        assert 'requested-level-not-delivered' in observation_blocked_reasons(row)
        assert table['status'] == 'insufficient evidence'
        assert table['n'] == 0 and table['useful_bits'] == 0
        assert table['budget_goodput_bps'] is None
        assert table['completion_goodput_bps'] is None
        assert common['aggregate_budget_goodput_bps'] is None
        assert common['directions']['A->B']['budget_goodput_bps'] is None
        assert common['directions']['A->B']['completion_conditioned_goodput_bps'] is None
    else:
        assert not observation_blocked_reasons(row)
        assert table['n'] == 1 and table['useful_bits'] == 800
        assert table['budget_goodput_bps'] == common['aggregate_budget_goodput_bps'] == 768
        assert table['completion_goodput_bps'] > 0


def test_peer_free_review_mixed_and_paired_goodput(observation, monkeypatch):
    from copy import deepcopy
    from interop_metrics import aggregate
    from throughput_report import summarize
    positive, _, _ = observation(consume=False)
    rejected = deepcopy(positive)
    rejected.update(requested_level_eligible=False, delivered_levels=['PACTOR-1'],
                    protocol_outcome='arq-timeout', termination='arq-timeout')
    rejected['condition']['replicate'] += 1
    mixed = summarize([positive, rejected])['table'][0]
    assert mixed['n'] == 1 and mixed['missing'] == 1 and mixed['useful_bits'] == 800
    assert mixed['budget_goodput_bps'] == 768
    assert aggregate([positive, rejected], requested=2)['aggregate_budget_goodput_bps'] == 768
    # A second comparable setting must not obtain a pair from fallback bytes.
    rejected['condition']['a'] = 'other'
    rejected['condition']['replicate'] = positive['condition']['replicate']
    for row in (positive, rejected):
        row['condition']['channel']['noise_enabled'] = True
        row['condition']['resolved']['workload']['profile'] = 'characterize'
        row['condition']['resolved']['comparison']['blocked_reasons'] = []
        row['condition']['resolved']['throughput_admissions'] = [
            {'modes': [{'rate_ceiling_bps': 3600}]}]*2
    # Isolate observation eligibility from the independent native admission gate.
    import throughput_report
    monkeypatch.setattr(throughput_report, 'comparison_group',
                        lambda c, **kw: (c['resolved']['comparison']['group'], []))
    pairs = summarize([positive, rejected])['paired_differences']
    assert len(pairs) == 1 and pairs[0]['n'] == 0
    assert 'requested-level-not-delivered' in pairs[0]['blocked_reasons']
