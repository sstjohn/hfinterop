# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free sweep, accounting, storage and comparison regression fixtures."""
import copy
import json
import os
from pathlib import Path
import time

import numpy as np
import pytest

from interop_metrics import aggregate, delivery_incidence, transfer, compatible
from channel_rng import canonical
from interop_sweep import expand, cardinality, RunStore, selected_observation, payload, verify_plan
import portable


def plan(**changes):
    value = dict(schema='hfinterop.sweep/1', protocol='bench-fixture', stations=['tone'],
                 pairs='all-unordered-plus-self', callers=['A'], bandwidths_hz=[500],
                 bandwidth_policy='forced-both', scenarios=['smoke-bidi'],
                 root_seed_hex='00000000000000000000000020261203', replicates=1,
                 realization_group='fixture/1', disk_budget_bytes=1000000000,
                 channel=dict(models=['identity/1'], noise_enabled=False))
    return value | changes


def test_peer_free_expansion_stable_and_accounted():
    p = expand(plan())
    verify_plan(p)
    assert len(p['cells']) == 1
    assert p['cells'][0]['a'] == p['cells'][0]['b'] == 'tone'
    assert expand(plan()) == p
    broken = copy.deepcopy(p)
    broken['cells'][0]['caller'] = 'B'
    with pytest.raises(ValueError):
        verify_plan(broken)
    assert p['cells'][0]['channel']['root_seed_hex']
    assert p['cells'][0]['resolved']['payload_sha256']


def test_peer_free_full_count_and_seed_pairing():
    spec = plan(protocol='ardop1', stations=['a', 'b', 'c', 'd'], callers=['A', 'B'],
                bandwidths_hz=[200, 500, 1000, 2000], scenarios=['baseline-bidi'], replicates=30,
                channel=dict(models=['awgn/1', 'watterson-good/1', 'watterson-moderate/1',
                                     'watterson-poor-midlat/1', 'watterson-poor-f520/1', 'watterson-flutter/1'],
                             snr_db=[0, 5, 10, 15, 20, 25, 30]))
    assert cardinality(spec) == dict(cells=100800, self_controls=40320)
    with pytest.raises(ValueError, match='full expansion'):
        expand(spec)
    p = expand(spec | dict(stations=['a'], replicates=1, callers=['A'], bandwidths_hz=[200],
                         channel=dict(models=['identity/1'], noise_enabled=False)))
    # Expansion is pure: unprepared/unsupported stations have explicit rows.
    assert all(c['capability']['status'] == 'not-applicable' for c in p['cells'])


def test_peer_free_sweep_axes_refusals_and_zip():
    for changes in (dict(protocol='unknown'), dict(replicates=0), dict(disk_budget_bytes=0),
                    dict(stations=['tone', 'tone']), dict(callers=['caller']),
                    dict(channel=dict(models=['identity/1'], offset_hz=[50])),
                    dict(channel=dict(models=['poor'])), dict(channel=dict(snr_db=[float('inf')]))):
        with pytest.raises(ValueError):
            expand(plan(**changes))
    p = expand(plan(channel=dict(conditions=[dict(model='awgn/1', snr_db=10),
                                            dict(model='awgn/1', noise_enabled=False, offset_hz=50)])))
    assert len(p['cells']) == 2
    assert len(payload('A', 257)) == 257 and payload('A', 257) != payload('B', 257)


def observation(outcome='delivery', valid=True, **kw):
    return dict(schema='hfinterop.observation/1', valid_protocol_observation=valid,
                protocol_outcome=outcome, infrastructure_status='ok' if valid else 'adapter-crash',
                cleanup_status='ok', connection_attempted=True, connected=True,
                useful_bits=800, observation_samples=48000, terminal_sample=48000,
                termination=outcome, **kw)


def test_peer_free_sweep_command_success_publishes_and_resumes(tmp_path, monkeypatch):
    import channel_validation
    import interop_sweep as sweep
    import sweep_runner as runner
    spec, frozen, root = tmp_path/'spec.json', tmp_path/'plan.json', tmp_path/'run'
    spec.write_text(json.dumps(plan()))
    monkeypatch.setattr(channel_validation, 'require_validation', lambda *args: 'fixture-validation')
    calls = []
    def execute(cell, directory, validation, transition):
        calls.append(cell['cell_id'])
        return runner.base_row(cell, validation) | observation(condition=cell, coverage='exercised')
    monkeypatch.setattr(runner, 'execute_observation', execute)
    assert sweep.main(['plan', str(spec), '--out', str(frozen)]) == 0
    for command in ('run', 'resume'):
        assert sweep.main([command, str(frozen), '--out', str(root), '--validation', str(tmp_path/'validation')]) == 0
    assert len(calls) == 1
    store = RunStore(root, json.loads(frozen.read_text()), resume=True)
    assert store.export()['complete_matrix']
    assert store.row(store.plan['cells'][0])['protocol_outcome'] == 'delivery'
    comparison = tmp_path/'comparison.json'
    assert sweep.main(['compare', str(root), '--axis', 'bandwidth_hz', '--out', str(comparison)]) == 0
    assert json.loads(comparison.read_text())['compatible']


def test_peer_free_first_valid_observation_never_replaced():
    interrupted = observation(valid=False)
    failure = observation('arq-timeout')
    success = observation()
    assert selected_observation([interrupted, failure, success]) == 1
    failure['cleanup_status'] = 'failed'
    assert selected_observation([interrupted, failure, success]) == 1
    assert selected_observation([interrupted]) is None


def test_peer_free_immutable_attempts_and_disk_refusal(tmp_path):
    p = expand(plan())
    store = RunStore(tmp_path/'run', p)
    cell = p['cells'][0]
    a = store.begin(cell)
    store.finish(cell, a, observation('administrative-deadline'))
    with pytest.raises(FileExistsError):
        store.finish(cell, a, observation())
    assert store.selected(cell)['protocol_outcome'] == 'administrative-deadline'
    assert store.begin(cell) is None
    tiny = expand(plan(disk_budget_bytes=1))
    other = RunStore(tmp_path/'tiny', tiny)
    with pytest.raises(OSError, match='disk budget'):
        other.begin(tiny['cells'][0])
    assert not list((tmp_path/'tiny').glob('attempts/*'))


def test_peer_free_retained_pcm_verification_uses_bounded_reads(tmp_path, monkeypatch):
    import hashlib
    from sweep_runner import file_digest
    p = expand(plan()); cell = p['cells'][0]; store = RunStore(tmp_path/'run', p)
    attempt = store.begin(cell); pcm = attempt/'tx-a.f64le'
    with pcm.open('wb') as stream:
        stream.truncate(64*1024*1024)
    opened = Path.open
    class Bounded:
        def __init__(self, stream): self.stream = stream
        def __enter__(self): return self
        def __exit__(self, *args): return self.stream.__exit__(*args)
        def read(self, size=-1):
            assert 0 < size <= 1024*1024, 'retained PCM must be hashed incrementally'
            return self.stream.read(size)
    def guarded(path, *args, **kwargs):
        stream = opened(path, *args, **kwargs)
        return Bounded(stream) if path.suffix == '.f64le' else stream
    monkeypatch.setattr(Path, 'open', guarded)
    expected = hashlib.sha256()
    for _ in range(64): expected.update(bytes(1024*1024))
    assert file_digest(pcm) == expected.hexdigest()
    store.finish(cell, attempt, observation(condition=cell))
    assert store.export()['complete_matrix']
    resumed = RunStore(store.root, p, resume=True)
    assert resumed.selected(cell)['artifacts']['tx-a.f64le']['sha256'] == expected.hexdigest()


def test_peer_free_delivery_integrity_latency_and_goodput():
    r = transfer(b'abc', b'abc', offered=48000, completed=96000, end=96000, budget=192000)
    assert r['completion_conditioned_goodput_bps'] == 24
    assert r['budget_goodput_bps'] == 6
    assert r['time_to_deliver_samples'] == 48000
    for actual in (b'ab', b'abx', b'abcc'):
        r = transfer(b'abc', actual, offered=0, completed=None, end=48000, budget=96000)
        assert not r['success'] and r['time_to_deliver_samples'] is None
    with pytest.raises(ValueError):
        transfer(b'', b'', offered=0, completed=1, end=1, budget=2)


def test_peer_free_delivery_diagnosis_reads_only_the_delivered_bytes():
    end = 96000
    def diagnosis(received, **kw):
        return transfer(b'abcdef', received, offered=0, completed=None, end=end, budget=2*end, **kw)['delivery_diagnosis']
    assert transfer(b'abcdef', b'abcdef', offered=0, completed=480, end=480, budget=960)['delivery_diagnosis'] == dict(category='complete')
    assert diagnosis(b'abXdeY') == dict(category='corrupted', first_difference_offset=2, delivered_bytes=6)
    assert diagnosis(b'abcabcdef') == dict(category='corrupted', first_difference_offset=3, delivered_bytes=9)
    assert diagnosis(b'abcdefgh') == dict(category='corrupted', first_difference_offset=6, delivered_bytes=8)
    # No stall label: a long quiet spell at the end reads the same as a burst cut mid-turn, with its facts.
    for last in (end, 480):
        assert diagnosis(b'abc', last_progress=last, longest_gap=24000) == dict(
            category='incomplete-open', delivered_prefix_bytes=3, last_progress_sample=last,
            quiet_seconds_at_end=(end-last)/48000, longest_earlier_gap_seconds=.5)
    assert diagnosis(b'') == dict(category='incomplete-open', delivered_prefix_bytes=0, last_progress_sample=None,
                                  quiet_seconds_at_end=2., longest_earlier_gap_seconds=None)
    assert diagnosis(b'', closed=True)['category'] == 'truncated-then-closed'
    assert diagnosis(b'abc', misdelivered=('A', 0)) == dict(category='misdelivered', endpoint='A', offset=0, delivered_prefix_bytes=3)
    for received in (b'abc', b'abX', b'abcdefg'):
        plain = transfer(b'abcdef', received, offered=0, completed=None, end=end, budget=2*end)
        told = transfer(b'abcdef', received, offered=0, completed=None, end=end, budget=2*end, last_progress=1, closed=True,
                        longest_gap=1, misdelivered=('A', 0))
        assert {k: v for k, v in plain.items() if k != 'delivery_diagnosis'} == {k: v for k, v in told.items() if k != 'delivery_diagnosis'}


def test_peer_free_denominators_and_competing_events():
    rows = [observation(), observation('arq-timeout'), observation('administrative-deadline'),
            observation(valid=False)]
    rows[2]['connected'] = False
    report = aggregate(rows, requested=5)
    assert report['valid'] == 3 and report['infrastructure_only'] == 1 and report['not_run'] == 1
    assert report['connection']['denominator'] == 3
    assert report['connection']['successes'] == 2
    assert not report['complete_matrix']
    ci = delivery_incidence([dict(sample=1, event='delivery'), dict(sample=2, event='arq-timeout'),
                             dict(sample=3, event='administrative-deadline')])
    assert ci['points'][-1]['delivery_cumulative_incidence'] == pytest.approx(1/3)
    assert ci['median_samples'] is None
    assert aggregate([observation(observation_samples_override=1)], requested=1)['valid'] == 1


def test_peer_free_comparison_requires_declared_axes():
    a = dict(protocol='fixture', surface='core-session', channel=dict(snr_db=10), level_policy='p')
    b = dict(a, channel=dict(snr_db=20))
    assert compatible(a, b, axes=['channel.snr_db']) == []
    b['surface'] = 'tcp-host'
    assert compatible(a, b, axes=['channel.snr_db']) == ['surface']


def test_peer_free_comparison_cannot_count_retries_or_pool_surfaces():
    from interop_metrics import compare_observations
    cell = expand(plan(channel=dict(conditions=[dict(model='awgn/1', snr_db=10),
                                                 dict(model='awgn/1', snr_db=20)])))['cells']
    a, b = [observation(condition=c, surfaces=['core-session']*2, transfers=[]) for c in cell]
    result = compare_observations([a, b], axes=['channel.snr_db'])
    assert result['compatible'] and len(result['groups']) == 2
    assert result['paired_differences'][0]['independent_pairs'] == 1
    with pytest.raises(ValueError, match='duplicate realization'):
        compare_observations([a, a], axes=['channel.snr_db'])
    b['surfaces'] = ['tcp-host']*2
    result = compare_observations([a, b], axes=['channel.snr_db'])
    assert not result['compatible'] and 'surfaces' in result['mismatches']


def test_peer_free_runtime_fixture_and_preserved_artifacts(tmp_path):
    from sweep_runner import execute
    p = expand(plan())
    row = execute(p['cells'][0], tmp_path, 'synthetic-validation-hash')
    assert row['coverage'] == 'exercised'
    assert row['infrastructure_status'] == 'not-applicable'
    assert not row['valid_protocol_observation']
    assert row['sample_counts']['tx-a'] == 144000
    assert (tmp_path/'rx-b.f64le').stat().st_size == 144000*8


def test_peer_free_journal_reservation_scales_with_scenario():
    from interop_sweep import reservation
    short = expand(plan())['cells'][0]
    long = expand(plan(deadlines={'transfer_seconds': 600}))['cells'][0]
    def metadata(cell):
        from channel_rng import canonical
        return reservation(cell)-cell['resolved']['observation_samples']*32-3*len(canonical(cell))
    assert metadata(long) > metadata(short)


def test_peer_free_blackout_overlap_excludes_earlier_traffic():
    from sweep_runner import blackout_overlap
    assert blackout_overlap(10, 25, outstanding=True) == 15
    assert blackout_overlap(10, 25, outstanding=False) == 0


def test_peer_free_result_exports_include_conditions_and_directions(tmp_path):
    import csv
    p = expand(plan())
    store = RunStore(tmp_path/'run', p)
    cell = p['cells'][0]
    attempt = store.begin(cell)
    store.finish(cell, attempt, observation(condition=cell, transfers=[dict(direction='A->B', success=False, unique_correct_bytes=0)]))
    store.export()
    fields = next(csv.reader((tmp_path/'run'/'rows-000000.csv').open()))
    assert {'caller', 'a', 'b', 'bandwidth_hz', 'model', 'snr_db', 'replicate', 'transfers_json'} <= set(fields)


def test_peer_free_interrupted_attempt_resume_retains_history(tmp_path):
    p = expand(plan())
    first = RunStore(tmp_path/'run', p)
    cell = p['cells'][0]
    abandoned = first.begin(cell)
    (abandoned/'failed-audio.f64le').write_bytes(b'preserve')
    resumed = RunStore(tmp_path/'run', p, resume=True)
    second = resumed.begin(cell)
    assert second != abandoned and (abandoned/'interrupted.json').exists()
    assert (abandoned/'failed-audio.f64le').read_bytes() == b'preserve'
    resumed.finish(cell, second, observation('arq-timeout'))
    assert resumed.begin(cell) is None
    assert len(resumed.attempts(cell)) == 2


def test_peer_free_owned_process_tree_and_ipc_timeout(tmp_path):
    import sys
    from sweep_runner import ProcessEndpoint
    p = expand(plan())
    # This fixture owns a child in the same session, which must be retired even
    # if the adapter never responds. No network or devices are used.
    script = tmp_path/'hang.py'
    script.write_text('import subprocess,sys,time\nsubprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"])\ntime.sleep(60)\n')
    descriptor = dict(worker=dict(kind='native-pipe', argv=[sys.executable, str(script)]))
    endpoint = ProcessEndpoint(descriptor, p['cells'][0], 'A', tmp_path, lambda _: None)
    endpoint.timeout = .05
    with pytest.raises(TimeoutError):
        endpoint.request('PING')
    endpoint.close()
    assert endpoint.process.poll() is not None
    assert not portable.group_alive(endpoint.process.pid)


@pytest.mark.parametrize('when', ['close', 'post-close', 'none', 'blackout', 'blackout-admission', 'deadline', 'protocol-abort', 'arq-timeout', 'close-deadline', 'blackout-early', 'blackout-recovered', 'worker-exit', 'large-journal', 'partial-stall', 'partial-slow', 'partial-drop', 'partial-corrupt', 'partial-misdeliver', 'partial-crash'])
def test_peer_free_late_integrity_failure_is_terminal(monkeypatch, tmp_path, when):
    import sweep_runner as runner
    import numpy as np
    peers = {}
    class Endpoint:
        def __init__(self, descriptor, cell, side, root, emit):
            from types import SimpleNamespace
            self.emit = emit
            self.process = SimpleNamespace(returncode=7 if when == "worker-exit" else 0)
            self.cleanup_result = dict(error=None, live_processes=0)
            self.side, self.got = side, bytearray()
            self.connected_sample = self.disconnected_sample = None
            self.first_delivery_sample = self.terminal_type = None
            self.cleanup_status = 'ok'
            self.next_event = None
            self.closing = False
            self.pending = []
            peers[side] = self
        def command(self, command, at):
            if command == 'CONNECT':
                for peer in peers.values():
                    if when == 'deadline': peer.next_event = at+144
                    else: peer.connected_sample = at
            elif command.startswith('SEND '):
                peer = peers['B' if self.side == 'A' else 'A']
                data = bytes.fromhex(command[5:])
                if when.startswith('partial'):
                    if when == 'partial-crash': raise EOFError('adapter went away')
                    if when == 'partial-misdeliver': peer = self
                    if not peer.got:
                        peer.got.extend(data[:3] if when != 'partial-corrupt' else data[:3]+bytes([data[3]^1])+data[4:6])
                        if when in ('partial-stall', 'partial-slow'): peer.pending.append((at+960, data[3:5]))
                    if when == 'partial-drop': peer.disconnected_sample = at
                elif when in ('blackout-early', 'blackout-recovered') and at < 58000:
                    peer.pending.append((49000 if when == 'blackout-early' else 60000, bytes.fromhex(command[5:])))
                else: peer.got.extend(bytes.fromhex(command[5:]))
                peer.first_delivery_sample = at
            elif command == 'DISCONNECT':
                if when == 'large-journal':
                    for sequence in range(9000):
                        self.emit(dict(sample=at, endpoint=self.side, sequence=sequence, event='evidence'*128))
                for peer in peers.values():
                    if when != 'close-deadline': peer.disconnected_sample = at
                if when in ('protocol-abort', 'arq-timeout'): self.terminal_type = when
                if when == 'close': self.got.extend(b'extra')
                self.closing = True
        def exchange(self, heard, at):
            if when == 'post-close' and self.closing: self.got.extend(b'extra')
            return np.zeros(len(heard))
        def stage(self, stage, at, samples=None):
            if stage == 'RX':
                self.exchange(samples, at)
                for due, data in self.pending[:]:
                    if at >= due:
                        self.got.extend(data)
                        self.pending.remove((due, data))
            if stage == 'TIMERS' and self.next_event == at:
                self.connected_sample, self.next_event = at, None
        def barrier(self, at): pass
        def pull_tx(self, count, at): return np.full(count, .01 if when in ('blackout-admission', 'blackout-early', 'blackout-recovered') else 0.)
        def close(self): pass
    monkeypatch.setattr(runner, 'ProcessEndpoint', Endpoint)
    monkeypatch.setattr(runner, 'revalidate', lambda cell: None)
    cell = expand(plan())['cells'][0]
    cell['protocol'] = 'vara'
    if when == 'deadline': cell['resolved']['deadlines']['connect_seconds'] = .003
    if when in ('partial-stall', 'partial-slow'):
        cell['resolved']['deadlines']['transfer_seconds'] = 31 if when == 'partial-stall' else .05
    if when in ('blackout', 'blackout-admission', 'blackout-early', 'blackout-recovered'):
        cell['reverse_channel'] = dict(cell['channel'], model='awgn/1')
        cell['channel'].update(model='awgn/1', blackouts=[[48480, 58000 if when in ('blackout-early', 'blackout-recovered') else 48960]])
    for endpoint in cell['resolved']['endpoints']:
        endpoint['worker']['clock_contract'] = 'staged-sample/1'
    row = runner.execute(cell, tmp_path, 'test')
    if when == 'large-journal':
        assert row['valid_protocol_observation'], row.get('reason')
        assert row['protocol_outcome'] == 'delivery'
        assert len(row['transfers']) == 2 and all(t['success'] for t in row['transfers'])
        assert all(t['delivery_diagnosis'] == dict(category='complete') for t in row['transfers'])
        journal = tmp_path/'events.jsonl'
        assert 8*1024*1024 < journal.stat().st_size <= runner.event_journal_bytes(cell)
        events = [json.loads(line) for line in journal.read_text().splitlines()]
        assert [e['sequence'] for e in events[:-1]] == list(range(9000))
        assert events[-1]['event'] == 'OBSERVATION-END'
        return
    if when == 'partial-crash':
        assert row['infrastructure_status'] == 'adapter-crash' and not row['valid_protocol_observation']
        assert row['transfers'] and all(t['delivery_diagnosis'] is None for t in row['transfers'])
        return
    if when.startswith('partial'):
        kind, category = dict(stall=('administrative-deadline', 'incomplete-open'), slow=('administrative-deadline', 'incomplete-open'),
                              drop=('unexpected-disconnect', 'truncated-then-closed'), corrupt=('integrity-failure', 'corrupted'),
                              misdeliver=('integrity-failure', 'misdelivered'))[when[8:]]
        assert row['termination'] == row['protocol_outcome'] == kind, row
        transfer, = row['transfers']
        diagnosis = transfer['delivery_diagnosis']
        if when == 'partial-corrupt':
            assert diagnosis == dict(category='corrupted', first_difference_offset=3, delivered_bytes=6)
        elif when == 'partial-misdeliver':
            assert diagnosis == dict(category='misdelivered', endpoint=transfer['direction'][0], offset=0, delivered_prefix_bytes=0)
        elif when == 'partial-drop':
            # The fixture delivers within SEND, so the check closing the offer's sample sees the bytes.
            assert diagnosis == dict(category=category, delivered_prefix_bytes=3, last_progress_sample=transfer['offered_sample'],
                                     quiet_seconds_at_end=0., longest_earlier_gap_seconds=None)
        else:
            # Two more bytes arrive 20 ms after the first three, then nothing until the window closes.
            last = transfer['offered_sample']+960
            assert diagnosis == dict(category=category, delivered_prefix_bytes=5, last_progress_sample=last,
                                     quiet_seconds_at_end=(transfer['observed_until_sample']-last)/48000,
                                     longest_earlier_gap_seconds=.02)
        assert aggregate([row], requested=1)['delivery_diagnoses'] == {category: 1}
        return
    if when == 'worker-exit':
        assert not row['valid_protocol_observation'] and row['infrastructure_status'] == 'adapter-crash'
        assert all(t['delivery_diagnosis'] is None for t in row['transfers'])
        assert not aggregate([row], requested=1)['complete_matrix']
        return
    if when in ('blackout-early', 'blackout-recovered'):
        assert row['blackout_overlap_samples']['A->B'] > 0
        assert row['protocol_outcome'] == ('delivery' if when == 'blackout-recovered' else 'unexercised')
        return
    if when in ('none', 'blackout', 'blackout-admission', 'deadline'):
        if when.startswith('blackout'): assert row['blackout_overlap_samples']['A->B'] == 0
        assert row['protocol_outcome'] == ('delivery' if when in ('none', 'deadline') else 'unexercised'), row
        summary = aggregate([row], requested=1)
        assert summary['delivery']['successes'] == int(when in ('none', 'deadline'))
        assert summary['complete_matrix'] == (when in ('none', 'deadline'))
        return
    if when in ('protocol-abort', 'arq-timeout', 'close-deadline'):
        kind = 'administrative-deadline' if when == 'close-deadline' else when
        assert row['termination'] == row['protocol_outcome'] == kind
        report = aggregate([row], requested=1)
        assert report['delivery']['successes'] == 0
        assert report['categories'][kind] == 1
        assert report['failure_per_attempt']['successes'] == int(when != 'close-deadline')
        return
    assert row['termination'] == 'integrity-failure', row
    assert row['protocol_outcome'] == 'integrity-failure'
    report = aggregate([row], requested=1)
    assert report['delivery']['successes'] == 0
    assert not report['complete_matrix']


def test_peer_free_unexercised_is_never_delivery_or_complete():
    row = observation(coverage='unexercised', transfers=[dict(direction='A->B', success=True,
        time_to_deliver_samples=480, unique_correct_bytes=100)])
    report = aggregate([row], requested=1)
    assert report['unexercised'] == 1
    assert report['delivery']['successes'] == 0
    assert report['directions']['A->B']['successes'] == 0
    assert report['successful_transfer_latency_samples']['denominator'] == 0
    assert report['competing_events']['median_samples'] is None
    assert not report['complete_matrix']


@pytest.mark.parametrize('extra', [dict(noise_enabled=True), dict(snr_db=20.0),
    dict(offset_hz=0, drift_hz_per_s=0), dict(reverse={}),
    dict(reverse=dict(signal_band_hz=[1250, 1750])),
    dict(signal_band_hz=[1250, 1750]),
    dict(reverse=dict(signal_band_hz=[1250.0, 1750.0]))])
def test_peer_free_equivalent_conditions_rejected_before_counting(extra):
    spec = plan(channel=dict(conditions=[dict(model='awgn/1'), dict(model='awgn/1', **extra)]))
    for operation in (cardinality, expand):
        with pytest.raises(ValueError, match='duplicate'):
            operation(spec)


def test_peer_free_band_defaults_are_resolved_for_each_bandwidth():
    spec = plan(bandwidths_hz=[2300, 500], channel=dict(conditions=[
        dict(model='awgn/1'), dict(model='awgn/1', reverse=dict(signal_band_hz=[1250, 1750]))]))
    for operation in (cardinality, expand):
        with pytest.raises(ValueError, match='duplicate'):
            operation(spec)
    spec['bandwidths_hz'] = [2300]
    assert cardinality(spec)['cells'] == len(expand(spec)['cells']) == 2


def test_peer_free_delivery_trace_is_independent_of_read_fragments(tmp_path):
    import sys
    from sweep_runner import ProcessEndpoint
    script = tmp_path/'fragments.py'
    script.write_text('''import sys, struct
for line in sys.stdin.buffer:
    operation, at, stage, count = line.decode().split()
    fragments = ['61626364'] if sys.argv[1] == 'whole' else ['61', '', '6263', '64']
    events = [f'STAGE-ACK {at} {stage}', 'CMD:BUFFER 0']
    events.extend('DATA:' + part for part in fragments)
    events.append('CMD:DISCONNECTED')
    reply = ('\\n'.join(events) + '\\n').encode()
    sys.stdout.buffer.write(struct.pack('<I', len(reply)) + reply)
    sys.stdout.buffer.flush()
''')
    captures = []
    for mode in ('whole', 'split'):
        root = tmp_path/mode
        root.mkdir()
        events = []
        peer = ProcessEndpoint(dict(worker=dict(kind='staged-pipe',
            argv=[sys.executable, str(script), mode])), expand(plan())['cells'][0],
            'A', root, events.append)
        try:
            peer.stage('RX', 137)
            peer.stage('TIMERS', 137)
            peer.stage('RX', 274)
            assert bytes(peer.got) == b'abcd'*3
            assert peer.first_delivery_sample == 137
        finally:
            peer.close()
        captures.append(events)
    assert captures[0] == captures[1]
    assert [e['event'] for e in captures[0]][:4] == [
        'BUFFER 0', 'DISCONNECTED', 'DATA:61626364', 'BUFFER 0']
    assert [e['sequence'] for e in captures[0]] == list(range(len(captures[0])))
    assert [e['sample'] for e in captures[0] if e['event'].startswith('DATA:')] == [137, 137, 274]


def test_peer_free_staged_boundaries_and_endpoint_order():
    import numpy as np
    from sweep_runner import SampleClock
    from interop_channel import ChannelSpec, Duplex
    def trace(order):
        events = []
        class Endpoint:
            next_event = 137
            def __init__(self, side): self.side = side
            def stage(self, stage, at, samples=None):
                events.append((at, stage, self.side))
            def command(self, command, at): events.append((at, command, self.side))
            def barrier(self, at):
                events.append((at, 'BARRIER', self.side))
                self.next_event = 137 if at < 137 else None
            def pull_tx(self, count, at):
                events.append((at, 'TX', self.side, count))
                return np.full(count, .01)
        endpoints = {s: Endpoint(s) for s in order}
        channels = Duplex(ChannelSpec(model='identity/1', noise_enabled=False,
            root_seed_hex='0'*32, realization_group='clock-test'), staged=True)
        clock = SampleClock(endpoints, channels)
        clock.command('A', 'HOST-0', 137)
        clock.command('A', 'HOST-1', 137)
        while clock.now < 600: clock.step(600)
        clock.finish()
        return events
    events = trace('AB')
    assert events == trace('BA')
    at = [e[1:3] for e in events if e[0] == 137]
    assert at == [('COMPLETE', 'A'), ('COMPLETE', 'B'), ('TX-COMPLETE', 'A'),
        ('TX-COMPLETE', 'B'), ('RX', 'A'), ('RX', 'B'), ('HOST-0', 'A'),
        ('HOST-1', 'A'), ('TIMERS', 'A'), ('TIMERS', 'B'), ('BARRIER', 'A'),
        ('BARRIER', 'B'), ('TX', 'A'), ('TX', 'B')]
    assert [e[3] for e in events if e[1:3] == ('TX', 'A')] == [137, 463]


@pytest.mark.parametrize('fault', ['none', 'missing-stage', 'wrong-barrier', 'due-event', 'missing-host'])
def test_peer_free_staged_pipe_acknowledgements(tmp_path, fault):
    import sys
    import numpy as np
    from sweep_runner import ProcessEndpoint
    script = tmp_path/'staged.py'
    script.write_text('''import sys, struct
fault = sys.argv[1]
for line in sys.stdin.buffer:
    fields = line.decode().split()
    operation, at = fields[:2]
    pcm = b''
    if operation == 'STAGE':
        stage, count = fields[2:]
        sys.stdin.buffer.read(int(count)*8)
        reply = f'STAGE-ACK {at} {stage}' if fault != 'missing-stage' else ''
    elif operation == 'HOST':
        reply = f'HOST-ACK {at} {fields[2]}' if fault != 'missing-host' else ''
    elif operation == 'BARRIER':
        reply = f'BARRIER-ACK {int(at)+int(fault == "wrong-barrier")} {at if fault == "due-event" else "none"}'
    elif operation == 'TX':
        reply = ''
        pcm = struct.pack('<d', .125)*int(fields[2])
    encoded = reply.encode()
    sys.stdout.buffer.write(struct.pack('<I', len(encoded))+encoded+pcm)
    sys.stdout.buffer.flush()
''')
    cell = expand(plan())['cells'][0]
    descriptor = dict(worker=dict(kind='staged-pipe', clock_contract='staged-sample/1',
                                 argv=[sys.executable, str(script), fault]))
    events = []
    endpoint = ProcessEndpoint(descriptor, cell, 'A', tmp_path, events.append)
    try:
        if fault == 'none':
            endpoint.stage('RX', 137, np.zeros(137))
            endpoint.command('CONNECT', 137)
            endpoint.command('DISCONNECT', 137)
            endpoint.barrier(137)
            assert endpoint.next_event is None
            assert np.array_equal(endpoint.pull_tx(37, 137), np.full(37, .125))
            assert [e['host_sequence'] for e in events if e['event'] == 'HOST-INPUT'] == [0, 1]
            # Stage and barrier acknowledgements are checked, not journaled.
            assert [e['event'] for e in events if 'ACK' in e['event']] == ['HOST-ACK 137 0', 'HOST-ACK 137 1']
        else:
            with pytest.raises(ValueError):
                if fault == 'missing-stage': endpoint.stage('TIMERS', 137)
                elif fault == 'missing-host': endpoint.command('CONNECT', 137)
                else: endpoint.barrier(137)
    finally:
        endpoint.close()
    assert endpoint.cleanup_status == 'ok'


def test_peer_free_over_delivery_is_refused_before_the_journal_bound(tmp_path):
    import sys
    from sweep_runner import ProcessEndpoint
    from interop_sweep import event_journal_bytes
    script = tmp_path/'flood.py'
    script.write_text('''import sys, struct
for line in sys.stdin.buffer:
    operation, at, stage, count = line.decode().split()
    reply = f'DATA:{"ab"*400000}\\nSTAGE-ACK {at} {stage}'.encode()
    sys.stdout.buffer.write(struct.pack('<I', len(reply)) + reply)
    sys.stdout.buffer.flush()
''')
    cell = expand(plan())['cells'][0]
    cell['resolved']['observation_samples'] = 480
    limit, written = event_journal_bytes(cell), [0]
    def emit(event):
        written[0] += len(canonical(event))+1
        if written[0] > limit:
            raise ValueError('event journal exceeds reserved bound')
    endpoint = ProcessEndpoint(dict(worker=dict(kind='staged-pipe', argv=[sys.executable, str(script)])),
                               cell, 'A', tmp_path, emit)
    try:
        with pytest.raises(ValueError, match='unbounded application delivery'):
            for at in range(0, 480*8, 480):
                endpoint.stage('RX', at)
    finally:
        endpoint.close()


VERITYRF_033 = Path(__file__).resolve().parent.parent/'hfinterop-design/results/integration-033-20261204-031534/sweep-verityrf'


@pytest.mark.skipif(not VERITYRF_033.is_dir(), reason='recorded 0.3.3 verityrf sweep is not beside this checkout')
def test_peer_free_recorded_verityrf_journals_fit_the_reservation():
    # verityrf prints a status line on every reply, the most any recorded kit journals.
    from collections import Counter
    from interop_sweep import QUANTUM_JOURNAL_BYTES, event_journal_bytes
    journals = sorted(VERITYRF_033.glob('attempts/*/*/events.jsonl'))
    assert journals
    for journal in journals:
        cell = json.loads((journal.parent/'start.json').read_text())['cell']
        kept, last = Counter(), 0
        with journal.open('rb') as lines:
            for line in lines:
                event = json.loads(line)
                last = max(last, event['sample'])
                if not event['event'].startswith(('STAGE-ACK ', 'BARRIER-ACK ')):
                    kept[event.get('endpoint')] += len(line)
        quanta = (last+479)//480
        assert max(kept[side] for side in 'AB') <= quanta*QUANTUM_JOURNAL_BYTES
        # The kept lines at their recorded rate for the whole observation.
        replayed = sum(kept.values())*((cell['resolved']['observation_samples']+479)//480)/quanta
        assert replayed <= event_journal_bytes(cell)


def test_peer_free_watchdog_names_host_suspension(monkeypatch):
    import interop_ipc
    from interop_ipc import HostSuspended, clock_offset, watchdog
    assert type(watchdog('stalled', clock_offset(), time.monotonic())) is TimeoutError
    # Lateness counts only where a select timed the wait.
    assert isinstance(watchdog('stalled', clock_offset(), time.monotonic()-60), HostSuspended)
    assert type(watchdog('stalled', clock_offset())) is TimeoutError
    offset = clock_offset()
    monkeypatch.setattr(interop_ipc, 'clock_offset', lambda: offset+270)
    error = watchdog('stalled', offset)
    assert isinstance(error, HostSuspended) and 'moved 270 s' in str(error)


def slow_cell(monkeypatch, tmp_path, seconds, jump_at=None):
    """A cell whose stage replies each take `seconds` against a 30 s wall limit; the
    wall clock jumps 300 s during the first reply ending past `jump_at` s."""
    import sweep_runner as runner
    from types import SimpleNamespace
    fake, wall, start = [time.monotonic()], [time.time()-time.monotonic()], time.monotonic()
    monkeypatch.setattr(time, 'monotonic', lambda: fake[0])
    monkeypatch.setattr(time, 'time', lambda: wall[0]+fake[0])
    class Slow:
        def __init__(self, descriptor, cell, side, root, emit):
            self.process = SimpleNamespace(returncode=0)
            self.cleanup_result = dict(error=None, live_processes=0)
            self.side, self.got, self.cleanup_status = side, bytearray(), 'ok'
            self.connected_sample = self.disconnected_sample = self.first_delivery_sample = self.terminal_type = None
            self.next_event = None
        def command(self, command, at): pass
        def stage(self, stage, at, samples=None):
            nonlocal jump_at
            fake[0] += seconds
            if jump_at is not None and fake[0]-start > jump_at:
                wall[0], jump_at = wall[0]+300, None
        def barrier(self, at): pass
        def pull_tx(self, count, at): return np.zeros(count)
        def close(self): pass
    monkeypatch.setattr(runner, 'ProcessEndpoint', Slow)
    monkeypatch.setattr(runner, 'revalidate', lambda cell: None)
    cell = expand(plan())['cells'][0]
    cell['protocol'] = 'vara'
    cell['resolved']['deadlines']['wall_seconds'] = 30
    for endpoint in cell['resolved']['endpoints']:
        endpoint['worker']['clock_contract'] = 'staged-sample/1'
    return runner.execute(cell, tmp_path, 'test')


def test_peer_free_slow_replies_under_the_ipc_bound_are_no_suspension(monkeypatch, tmp_path):
    row = slow_cell(monkeypatch, tmp_path, 4)
    assert row['infrastructure_status'] == 'ipc-watchdog' and 'cell wall watchdog' in row['reason']


@pytest.mark.parametrize('jump_at, status', [(None, 'ipc-watchdog'), (2, 'ipc-watchdog'), (26, 'host-suspended')])
def test_peer_free_wall_watchdog_reads_divergence_over_its_last_step(monkeypatch, tmp_path, jump_at, status):
    # A jump long before the overrun is no suspension of the step that overran.
    row = slow_cell(monkeypatch, tmp_path, 1, jump_at)
    assert row['infrastructure_status'] == status, row['reason']


@pytest.mark.parametrize('jump', [0, 270])
def test_peer_free_ipc_watchdog_across_host_suspension(monkeypatch, tmp_path, jump):
    import interop_ipc
    import sweep_runner as runner
    from types import SimpleNamespace
    read, write = os.pipe()
    class Stalled:
        def __init__(self, descriptor, cell, side, root, emit):
            self.process = SimpleNamespace(returncode=0)
            self.cleanup_result = dict(error=None, live_processes=0)
            self.side, self.got, self.cleanup_status = side, bytearray(), 'ok'
            self.connected_sample = self.disconnected_sample = self.first_delivery_sample = self.terminal_type = None
            self.next_event = None
        def command(self, command, at):
            with open(read, 'rb', closefd=False) as stream:
                runner.read_exact(stream, 4, time.monotonic()+.05)
        def stage(self, stage, at, samples=None): pass
        def barrier(self, at): pass
        def pull_tx(self, count, at): return np.zeros(count)
        def close(self): pass
    monkeypatch.setattr(runner, 'ProcessEndpoint', Stalled)
    monkeypatch.setattr(runner, 'revalidate', lambda cell: None)
    # The host sleeps through the wait; resuming corrects the guest's wall clock.
    monkeypatch.setattr(runner, 'clock_offset', lambda: 0.)
    monkeypatch.setattr(interop_ipc, 'clock_offset', lambda: float(jump))
    cell = expand(plan())['cells'][0]
    cell['protocol'] = 'vara'
    for endpoint in cell['resolved']['endpoints']:
        endpoint['worker']['clock_contract'] = 'staged-sample/1'
    try:
        row = runner.execute(cell, tmp_path, 'test')
    finally:
        os.close(read); os.close(write)
    assert row['infrastructure_status'] == ('host-suspended' if jump else 'ipc-watchdog')
    assert ('host suspension' in row['reason']) is bool(jump)
    assert not row['valid_protocol_observation']


def test_peer_free_unstaged_worker_cannot_enter_deterministic_sweep(monkeypatch, tmp_path):
    import sweep_runner as runner
    monkeypatch.setattr(runner, 'revalidate', lambda c: None)
    cell = expand(plan())['cells'][0]
    cell['protocol'] = 'vara'
    row = runner.execute(cell, tmp_path, 'test')
    assert row['infrastructure_status'] == 'not-applicable'
    assert 'staged' in row['reason']
    assert not row['valid_protocol_observation']
    assert not list(tmp_path.iterdir())


def test_peer_free_surfaces_cannot_be_a_pairing_axis():
    from interop_metrics import compare_observations
    cell = expand(plan())['cells'][0]
    rows = [observation(condition=cell, surfaces=[surface]*2) for surface in ('core-session', 'tcp-host')]
    result = compare_observations(rows, axes=['surfaces'])
    assert not result['compatible'] and 'surfaces' in result['mismatches']
    assert result['paired_differences'] == []


def test_peer_free_export_accounts_for_unfinished_and_unstarted_cells(tmp_path):
    import csv
    p = expand(plan(callers=['A', 'B']))
    store = RunStore(tmp_path/'run', p)
    attempt = store.begin(p['cells'][0])
    report = store.export()
    assert report['started'] == report['infrastructure_only'] == 1
    assert report['not_run'] == 1 and report['requested'] == 2
    rows = list(csv.DictReader((store.root/'rows-000000.csv').open()))
    assert len(rows) == 2 and rows[0]['attempt_id'] == attempt.name
    assert [r['infrastructure_status'] for r in rows] == ['interrupted', 'not-run']


@pytest.mark.parametrize('station', ['xara', 'xara-streisand', 'xaranext', 'opennms', 'speedbird'])
def test_peer_free_builtins_declare_staged_workers(monkeypatch, station):
    from types import SimpleNamespace
    import sweep_backends as backends
    kit = SimpleNamespace(validate=lambda: None, validate_probe=lambda: None,
        selection=lambda: {'probe_path': '/prepared/probe'}, RECEIPT='/prepared/build.json',
        station_argv=lambda *args: ['probe', *args])
    monkeypatch.setattr(backends, 'load_kit', lambda name: kit)
    descriptor = backends.resolve('vara', station, 'adapter-default')
    assert descriptor['worker'].get('clock_contract') == 'staged-sample/1'


def test_peer_free_kestrel_uses_native_staged_owner(monkeypatch):
    from interop_kit import load_kit
    import sweep_backends as backends
    kit = load_kit('kestrel')
    monkeypatch.setattr(kit, 'validate', lambda: None)
    monkeypatch.setattr(kit, 'selection', lambda: {'source_pin': kit.PIN})
    descriptor = backends.resolve('vara', 'kestrel', 'adapter-default')
    assert descriptor['status'] == 'ready'
    assert descriptor['worker']['kind'] == 'staged-pipe'
    assert descriptor['worker']['host_stage'] is True
    assert descriptor['worker']['clock_contract'] == 'staged-sample/1'


def test_peer_free_kestrel_sweep_calibrates_without_changing_native_pcm():
    import numpy as np
    from kestrel.staged import sweep_pcm
    native = np.array([0., 100., -100., 50.])
    before = native.copy()
    calibrated = sweep_pcm(native)
    assert np.array_equal(native, before)
    assert len(calibrated) == len(native)
    assert np.sqrt(np.mean(calibrated**2)) == pytest.approx(.12)
    np.testing.assert_allclose(calibrated, native * (.12 / np.sqrt(np.mean(native**2))))
    assert not calibrated.flags.writeable
    with pytest.raises(ValueError): calibrated.setflags(write=True)


def test_peer_free_pending_host_work_gets_its_own_admitted_stage():
    from sweep_runner import SampleClock
    from types import SimpleNamespace
    events = []

    class Endpoint:
        descriptor = {'worker': {'host_stage': True}}
        next_event = None
        def __init__(self, side): self.side = side
        def stage(self, stage, at, samples=None): events.append((self.side, stage))
        def command(self, command, at): events.append((self.side, command))
        def barrier(self, at): events.append((self.side, 'BARRIER'))

    clock = SampleClock({side: Endpoint(side) for side in 'AB'},
                        SimpleNamespace(ab=SimpleNamespace()))
    clock.command('A', 'CONNECT', 0)
    clock.finish()
    assert events == [('A', 'COMPLETE'), ('B', 'COMPLETE'), ('A', 'TX-COMPLETE'),
        ('B', 'TX-COMPLETE'), ('A', 'RX'), ('B', 'RX'), ('A', 'CONNECT'),
        ('A', 'HOST'), ('B', 'HOST'), ('A', 'TIMERS'), ('B', 'TIMERS'),
        ('A', 'BARRIER'), ('B', 'BARRIER')]


@pytest.mark.parametrize('terminal_at', [
    ('A', 'FIRST'), ('A', 'SECOND'), ('B', 'THIRD'),
    ('A', 'HOST'), ('B', 'HOST'), ('A', 'TIMERS'), ('B', 'TIMERS'),
    ('A', 'BARRIER'), ('B', 'BARRIER'),
])
@pytest.mark.parametrize('quantum', [1, 4])
def test_peer_free_terminal_host_round_finishes_once_without_feeder_admissions(terminal_at, quantum):
    import numpy as np
    from types import SimpleNamespace
    from sweep_runner import SampleClock, ProtocolEnd
    from throughput_workload import Feeder, Payload, HIGH
    calls, admissions, hooks = [], [], []

    class Endpoint:
        descriptor = {'worker': {'host_stage': True}}
        next_event = None
        def __init__(self, side):
            self.side = side
            self.sample_quantum = quantum
            self.pending = self.queued = 0
        def command(self, command, at): calls.append((self.side, command, at))
        def stage(self, stage, at, samples=None): calls.append((self.side, stage, at))
        def barrier(self, at): calls.append((self.side, 'BARRIER', at))
        def pull_tx(self, count, at): return np.zeros(count)
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending, native_arq=0,
                        native_free=HIGH-self.pending, host_reserved=self.queued)
        def offer(self, blob, offset, at):
            self.pending += len(blob)
            self.queued += len(blob)
            return dict(accepted=0, queued=True, host_ack_sample=at)
        def settle_offer(self, at):
            count, self.queued = self.queued, 0
            return dict(accepted=count, admission_sample=at)

    endpoints = {side: Endpoint(side) for side in 'AB'}
    channels = SimpleNamespace(advance=lambda a,b: (a,b),
        ab=SimpleNamespace(spec=SimpleNamespace(blackouts=[])),
        ba=SimpleNamespace(spec=SimpleNamespace(blackouts=[])))
    clock = SampleClock(endpoints, channels)
    feeder = Feeder(Payload('A', HIGH*2), endpoints['A'], admissions.append, native_bound=65536)
    def before_host():
        hooks.append(('before', clock.now))
        feeder.stage(clock.now, deadline=100)
    def after_host():
        hooks.append(('after', clock.now))
        feeder.settle(clock.now)
    clock.before_host, clock.after_host = before_host, after_host
    clock.step(quantum)
    assert feeder.last_admission == 0
    endpoints['A'].pending = 0
    calls.clear()
    for side, command in [('B', 'THIRD'), ('A', 'FIRST'), ('A', 'SECOND')]:
        clock.command(side, command, quantum)
    clock.command('B', 'FUTURE', quantum*2)
    future = clock.host[-1]
    first = ProtocolEnd('protocol-abort', quantum, 'delivery-A->B')
    later = ProtocolEnd('arq-timeout', quantum, 'delivery-A->B')
    reported = []
    def check():
        if calls[-1] == (*terminal_at, quantum) or reported:
            exc = later if reported else first
            reported.append(exc)
            raise exc
    clock.check = check

    with pytest.raises(ProtocolEnd) as caught:
        clock.finish()
    assert caught.value is first
    expected = [(side, stage, quantum) for side, stage in [
        ('A', 'FIRST'), ('A', 'SECOND'), ('B', 'THIRD'),
        ('A', 'HOST'), ('B', 'HOST'), ('A', 'TIMERS'), ('B', 'TIMERS'),
        ('A', 'BARRIER'), ('B', 'BARRIER')]]
    assert calls == expected
    assert clock.finished and clock.host == [future]
    clock.finish()
    clock.finish()
    assert calls == expected
    assert hooks.count(('before', quantum)) == (0 if terminal_at[1] in ('FIRST', 'SECOND', 'THIRD') else 1)
    assert ('after', quantum) not in hooks
    assert feeder.last_admission == 0
    assert not any(e['event'] == 'NATIVE-ADMISSION' and e['sample'] >= quantum for e in admissions)
    if terminal_at[1] in ('FIRST', 'SECOND', 'THIRD'):
        assert not any(e['event'] == 'HOST-OFFER' and e['sample'] >= quantum for e in admissions)
    with pytest.raises(ValueError, match='after its admission stage'):
        clock.command('A', 'TOO-LATE', quantum)
    clock.check = lambda: None
    clock.before_host = clock.after_host = lambda: None
    clock.step(quantum*2)
    clock.finish()
    assert all(calls.count(item) == 1 for item in expected)
    assert calls.count(('B', 'FUTURE', quantum*2)) == 1


@pytest.mark.parametrize('terminal_at', ['command', 'HOST', 'TIMERS', 'BARRIER', 'RX', 'cutoff'])
@pytest.mark.parametrize('messages', [False, True], ids=['disconnect', 'drain'])
@pytest.mark.parametrize('quantum', [1, 4])
def test_peer_free_terminal_throughput_close_uses_next_admissible_sample(monkeypatch, tmp_path, terminal_at, messages, quantum):
    import numpy as np
    import throughput_runner as runner
    from throughput_plan import profile
    from throughput_workload import HIGH
    endpoints, commands = {}, []
    terminal_sample = 48000 if terminal_at == 'command' else 48960

    class Endpoint:
        next_event = None
        cleanup_status = 'ok'
        def __init__(self, descriptor, cell, side, root, emit):
            self.descriptor, self.side, self.emit = descriptor, side, emit
            self.sample_quantum, self.message_sessions = quantum, messages
            self.got = bytearray()
            self.connected_sample = self.disconnected_sample = self.terminal_type = None
            self.pending = self.queued = 0
            endpoints[side] = self
        def terminal(self, stage, at):
            if terminal_at == stage and at == terminal_sample and self.terminal_type is None:
                self.terminal_type = 'protocol-abort' if self.side == 'A' else 'arq-timeout'
                self.emit(dict(event='TEST-TERMINAL', endpoint=self.side, sample=at))
        def command(self, command, at):
            commands.append((self.side, command, at))
            if command in ('CONNECT', 'START'):
                for endpoint in endpoints.values(): endpoint.connected_sample = at
                self.terminal('command', at)
            elif command == 'DISCONNECT':
                for endpoint in endpoints.values(): endpoint.disconnected_sample = at
        def stage(self, stage, at, samples=None):
            if stage == 'RX': self.pending = 0
            self.terminal(stage, at)
        def barrier(self, at): self.terminal('BARRIER', at)
        def pull_tx(self, count, at): return np.zeros(count)
        def close(self): pass
        def snapshot(self, at):
            return dict(sample=at, host_pending=self.pending, native_arq=0,
                        native_free=HIGH-self.pending, host_reserved=self.queued,
                        drained=not self.pending)
        def offer(self, blob, offset, at):
            self.pending += len(blob)
            self.queued += len(blob)
            return dict(accepted=0, queued=True, host_ack_sample=at)
        def settle_offer(self, at):
            count, self.queued = self.queued, 0
            return dict(accepted=count, admission_sample=at)

    cell = expand(plan())['cells'][0]
    resolved = cell['resolved']
    import synthetic_demand
    for descriptor in resolved['endpoints']:
        descriptor['worker'].update(host_stage=True, kind=synthetic_demand.KIT)
    admission = dict(feeder=dict(native_round_demand=synthetic_demand.evidence(tmp_path)))
    resolved.update(directions=['A->B'], workload=profile('smoke') | dict(post_close_seconds=.01),
        observation_samples=48960, capture_samples=52000,
        throughput_admissions=[admission]*2, comparison=dict(blocked_reasons=['synthetic']))
    resolved['deadlines'].update(connect_seconds=.1, close_seconds=.01, wall_seconds=60, cleanup_seconds=1)
    # HOST/TIMERS/barrier terminals occur before the observation cutoff.
    if terminal_at not in ('RX', 'cutoff'): resolved['observation_samples'] = 49440
    monkeypatch.setattr(runner, 'endpoint_class', lambda descriptor: Endpoint)
    monkeypatch.setattr(runner, 'revalidate', lambda cell: None)
    with synthetic_demand.registered():
        row = runner.observe(cell, tmp_path, 'fixture')
    assert row['infrastructure_status'] == 'ok', row
    assert row['valid_protocol_observation']
    terminal = terminal_at != 'cutoff'
    assert row['protocol_outcome'] == ('protocol-abort' if terminal else 'administrative-deadline')
    assert row['terminal_sample'] == terminal_sample
    # RX leaves HOST open at this sample; completed HOST rounds and the normal
    # cutoff require a new sample. Both close modes use this same admission rule.
    request = terminal_sample + (0 if terminal_at == 'RX' else quantum)
    assert row['close']['admission_stopped_sample'] == terminal_sample
    assert row['close']['request_sample'] == request
    assert row['close']['deadline_sample'] == request + 480
    close_command = 'DRAIN' if messages else 'DISCONNECT'
    expected_close = [(side, close_command, request) for side in ('AB' if messages else 'A')]
    assert [entry for entry in commands if entry[1] == close_command] == expected_close
    assert len(commands) == len(set(commands))
    assert row['close_deadline_status'] == ('protocol-abort' if terminal else 'orderly')
    if terminal and messages:
        assert row['close']['completion_sample'] is None
    events = [json.loads(line) for line in (tmp_path/'events.jsonl').read_text().splitlines()]
    stop = next(i for i,e in enumerate(events) if e['event'] in ('TEST-TERMINAL', 'OBSERVATION-END'))
    assert not any(e['event'] in ('HOST-OFFER', 'NATIVE-ADMISSION') for e in events[stop+1:])
    last_admission = row['feeder']['last_admission'] if row['feeder'] else None
    assert last_admission is None or last_admission < terminal_sample


def test_peer_free_native_sample_wait_is_eligible():
    from interop_kit import load_kit
    capability = load_kit('verityrf').SWEEP_CAPABILITY
    assert capability['status'] == 'ready'
    assert capability['native_wait']['kind'] == 'sample-arrival-or-timeout/1'


def test_peer_free_terminal_rx_finishes_both_endpoints_before_teardown():
    import numpy as np
    from types import SimpleNamespace
    from sweep_runner import SampleClock, ProtocolEnd
    calls = []
    class Endpoint:
        next_event = None
        def __init__(self, side): self.side = side
        def stage(self, stage, at, samples=None): calls.append((self.side, stage, at))
        def barrier(self, at): self.next_event = at + 480
        def command(self, command, at): calls.append((self.side, command, at))
        def pull_tx(self, count, at): return np.zeros(count)
    def check():
        if calls[-1] == ('A', 'RX', 480):
            raise ProtocolEnd('unexpected-disconnect', 480, 'connect')
    clock = SampleClock({side: Endpoint(side) for side in ('A', 'B')},
                        SimpleNamespace(advance=lambda a,b: (a,b),
                                        ab=SimpleNamespace(spec=SimpleNamespace(blackouts=[])),
                                        ba=SimpleNamespace(spec=SimpleNamespace(blackouts=[]))), check=check)
    with pytest.raises(ProtocolEnd): clock.step(480)
    assert calls[-1] == ('B', 'RX', 480)
    assert not clock.finished
    clock.check = lambda: None
    clock.command('A', 'DISCONNECT', 480)
    clock.step(960)
    assert clock.now == 960
    assert calls.count(('B', 'RX', 480)) == 1


def prepared(protocol, station):
    from sweep_backends import resolve
    if protocol == 'ardop1':
        from ardop.sources import cache
        receipt, setup = cache() / station / 'build.json', f'ardop setup {station}'
    else:
        from interop_kit import load_kit
        kit = load_kit(station)
        if station == 'kestrel' and kit.ROOT is None:
            pytest.skip(f'kestrel: set HFMODEM_TREE to an hfmodem checkout at {kit.PIN}')
        receipt, setup = kit.RECEIPT, f'{station} setup'
    # Only an absent setup skips; a stale or changed one fails with resolve's refusal.
    if not receipt.exists():
        pytest.skip(f'{station}: no setup receipt at {receipt}; run hfinterop --kit {setup}')
    descriptor = resolve(protocol, station, 'adapter-default')
    if descriptor['status'] != 'ready':
        pytest.skip(f'{station}: {descriptor["reason"]}')
    return descriptor


@pytest.mark.parametrize('station', ['xara', 'xara-streisand', 'xaranext', 'opennms', 'speedbird', 'kestrel'])
def test_prepared_staged_native_replay(tmp_path, station):
    """Real native PCM and events survive host scheduling perturbations.

    This is an explicit prepared-peer check; peer_free never imports a modem.
    """
    import time
    import numpy as np
    from sweep_runner import ProcessEndpoint
    descriptor = prepared('vara', station)
    cell = expand(plan())['cells'][0]
    captures = []
    for perturb in (False, True):
        root = tmp_path/str(perturb)
        root.mkdir()
        events, pcm = [], []
        peer = ProcessEndpoint(descriptor, cell, 'A', root, events.append)
        try:
            at, heard = 0, np.empty(0)
            while at <= 6*48000:
                if perturb: time.sleep(.0001)
                for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                    peer.stage(stage, at, heard if stage == 'RX' else None)
                if at == 0 and peer.host_pipe:
                    for command in ('VERSION', 'MYCALL N0CALL', 'BW500', 'COMPRESSION OFF', 'LISTEN ON'):
                        peer.command(command, at)
                if at == 137: peer.command('CONNECT', at)
                if descriptor['worker'].get('host_stage'): peer.stage('HOST', at)
                peer.stage('TIMERS', at)
                peer.barrier(at)
                end = min(at+480, peer.next_event or at+480)
                if at < 137: end = min(end, 137)
                out = peer.pull_tx(end-at, at)
                pcm.append(out)
                heard, at = np.zeros(end-at), end
        finally:
            peer.close()
        assert peer.cleanup_status == 'ok'
        signal = np.concatenate(pcm)
        assert np.any(signal != 0), 'CONNECT must render real native PCM'
        captures.append((signal, events))
    assert np.array_equal(captures[0][0], captures[1][0])
    assert captures[0][1] == captures[1][1]


@pytest.mark.parametrize('station', ['ardopcf', 'ardopb', 'besra'])
def test_peer_free_ardop_backend_requires_fidelity_and_declares_native_resolution(monkeypatch, tmp_path, station):
    import json
    import ardop.sources as sources
    from sweep_backends import resolve
    (tmp_path/'level.json').write_text('{"policy":"fixed-tx-rms-012/1"}')
    calls=[]
    def validate(kit):
        calls.append(kit)
        return dict(fidelity_path=str(tmp_path/'fidelity.json'))
    monkeypatch.setattr(sources, 'validate', validate)
    descriptor=resolve('ardop1',station,'adapter-default')
    assert calls==[station] and descriptor['status']=='ready'
    assert descriptor['worker']==dict(kind='ardop-pipe',clock_contract='staged-sample/1',sample_quantum=4)
    assert descriptor['surface']=='native-host-parser'
    assert descriptor['bandwidths_hz']==[200,500,1000,2000]
    assert resolve('ardop1',station,'tcp-host')['status']=='not-applicable'
    def stale(kit):raise RuntimeError('stale fidelity')
    monkeypatch.setattr(sources,'validate',stale)
    with pytest.raises(RuntimeError, match='stale fidelity.*setup.*fidelity'):
        resolve('ardop1',station,'adapter-default')


def test_peer_free_ardop_managed_combined_step_metadata(tmp_path, monkeypatch):
    from sweep_backends import resolve
    import ardop.sources as sources
    (tmp_path/'level.json').write_text('{}')
    monkeypatch.setattr(sources, 'validate', lambda kit: dict(fidelity_path=str(tmp_path/'fidelity.json')))
    descriptor=resolve('ardop1','m0lte','adapter-default')
    assert descriptor['status']=='ready'
    wait=descriptor['worker']['native_wait']
    assert wait['kind']=='combined-sample-step/1'
    assert wait['stage']=='TIMERS' and wait['clock']=='sample'
    assert wait['quiescence']=='parked' and 'TX-completion' in wait['next_event_sample']


def test_peer_free_ardop_native_resolution_keeps_exact_channel_masks():
    import numpy as np
    from sweep_runner import SampleClock
    from interop_channel import ChannelSpec, Duplex
    class Endpoint:
        sample_quantum=4
        next_event=None
        def stage(self,*args):pass
        def barrier(self,at):pass
        def pull_tx(self,n,at):return np.ones(n)*.01
    channels=Duplex(ChannelSpec(model='awgn/1',noise_enabled=False,blackouts=((137,139),),root_seed_hex='0'*32,realization_group='native-resolution'),staged=True)
    clock=SampleClock(dict(A=Endpoint(),B=Endpoint()),channels)
    clock.step(480)
    assert clock.now==140
    assert channels.ab.at==140
    with pytest.raises(ValueError,match='resolution'):clock.command('A','CONNECT',141)


@pytest.mark.parametrize('station', ['ardopcf', 'ardopb', 'besra', 'm0lte'])
def test_prepared_ardop_stages_match_combined_native_order(tmp_path, station):
    """Separate stages preserve admitted native PCM/events under split intervals."""
    import numpy as np
    from ardop.pair import Endpoint
    from sweep_runner import ArdopEndpoint
    descriptor=prepared('ardop1',station)
    cell=expand(plan(protocol='ardop1',stations=[station]))['cells'][0]
    captures=[]
    for staged in (False,True):
        root=tmp_path/str(staged);root.mkdir()
        events=[]
        peer=(ArdopEndpoint(descriptor,cell,'A',root,events.append) if staged else
              Endpoint(descriptor['source_receipt'],'A',root))
        at=0;heard=np.empty(0);signal=[]
        commands=('MYCALL N0CALL','PROTOCOLMODE ARQ','LISTEN TRUE','ARQBW 500FORCED','ARQTIMEOUT 120')
        try:
            while at<=6*48000:
                due=commands if at==0 else ('ARQCALL N1CALL 5',) if at==548 else ()
                if staged:
                    for stage in ('COMPLETE','TX-COMPLETE','RX'):
                        peer.stage(stage,at,heard if stage=='RX' else None)
                    for command in due:peer.command(command,at)
                    peer.stage('TIMERS',at);peer.barrier(at)
                    next_due=peer.next_event
                else:
                    for command in due:peer.host(command,at)
                    peer.barrier(at,heard);next_due=peer.next_due
                end=min(at+480,next_due or at+480)
                if at<548:end=min(end,548)
                signal.append(peer.pull_tx(end-at,at) if staged else peer.output(end-at))
                heard=np.zeros(end-at);at=end
        finally:
            if staged:
                peer.close()
                assert peer.cleanup_status=='ok'
            else:peer.process.close()
        native=peer.native if staged else peer
        captures.append((np.concatenate(signal),native.events,native.admissions))
    assert np.any(captures[0][0]!=0)
    assert np.array_equal(captures[0][0],captures[1][0])
    assert captures[0][1:]==captures[1][1:]

@pytest.mark.parametrize('cleanup', ['failed', 'unknown'])
def test_peer_free_prior_cleanup_blocks_completeness(tmp_path, cleanup):
    p=expand(plan()); cell=p['cells'][0]; store=RunStore(tmp_path/'run',p)
    first=store.begin(cell)
    store.finish(cell,first,dict(observation(valid=False),cleanup_status=cleanup,condition=cell))
    second=store.begin(cell); store.finish(cell,second,observation(condition=cell))
    report=store.export()
    assert report['cleanup_failures' if cleanup=='failed' else 'cleanup_unknown']==1
    assert not report['complete_matrix']
    assert store.begin(cell) is None


@pytest.mark.parametrize('mutation', ['prior-cleanup', 'selected-validity', 'missing-result', 'abandoned-cleanup', 'nonselected-status'])
@pytest.mark.parametrize('reader', ['resume', 'export', 'compare', 'history', 'run'])
def test_peer_free_all_attempt_metadata_verified_before_use(tmp_path, mutation, reader, monkeypatch):
    from interop_sweep import main
    import sweep_runner
    p = expand(plan()); cell = p['cells'][0]; store = RunStore(tmp_path/'run', p)
    first = store.begin(cell)
    if mutation == 'abandoned-cleanup':
        second = store.begin(cell)
    else:
        store.finish(cell, first, dict(observation(valid=False), cleanup_status='failed', condition=cell))
        second = store.begin(cell)
    store.finish(cell, second, observation(condition=cell))
    target = (first/'cleanup.json') if mutation == 'abandoned-cleanup' else (second if mutation in ('selected-validity', 'missing-result') else first)/'result.json'
    target.chmod(0o644)
    if mutation == 'missing-result':
        target.unlink()
    else:
        value = json.loads(target.read_text())
        if mutation in ('prior-cleanup', 'abandoned-cleanup'): value['cleanup_status'] = 'ok'
        elif mutation == 'nonselected-status': value['infrastructure_status'] = 'not-applicable'
        else: value['valid_protocol_observation'] = False
        target.write_text(json.dumps(value))
    resumed = RunStore(store.root, p, resume=True)
    monkeypatch.setattr(sweep_runner, 'execute', lambda *a: pytest.fail('corrupt evidence admitted replacement work'))
    with pytest.raises(ValueError, match='integrity|digest|identity'):
        if reader == 'resume': resumed.begin(cell)
        elif reader == 'export': resumed.export()
        elif reader == 'history': resumed.cleanup_history(cell)
        elif reader == 'run': sweep_runner.run(resumed, 'validation')
        else: main(['compare', str(store.root), '--axis', 'bandwidth_hz', '--out', str(tmp_path/'comparison.json')])


@pytest.mark.parametrize('missing', ['directory', 'start'])
@pytest.mark.parametrize('selected', [False, True])
@pytest.mark.parametrize('reader', ['begin', 'export', 'compare', 'history', 'run'])
def test_peer_free_journaled_start_without_evidence_blocks_reuse(tmp_path, monkeypatch, missing, selected, reader):
    import shutil
    import interop_sweep as sweep
    import sweep_runner
    p = expand(plan()); cell = p['cells'][0]; store = RunStore(tmp_path/'run', p)
    if selected:
        finished = store.begin(cell)
        store.finish(cell, finished, observation(condition=cell))
        # A separately journaled unfinished attempt must survive a selected result.
        attempt = store.root/'attempts'/cell['cell_id']/'000001-unfinished'
        attempt.mkdir()
        (attempt/'start.json').write_text('{}')
        store.log(dict(event='started', cell_id=cell['cell_id'], attempt_id=attempt.name))
    else:
        attempt = store.begin(cell)
    if missing == 'directory': shutil.rmtree(attempt)
    else: (attempt/'start.json').unlink()
    resumed = RunStore(store.root, p, resume=True)
    monkeypatch.setattr(sweep_runner, 'execute', lambda *a, **k: pytest.fail('missing attempt evidence admitted work'))
    with pytest.raises(ValueError, match='journaled start.*missing evidence'):
        if reader == 'begin': resumed.begin(cell)
        elif reader == 'export': resumed.export()
        elif reader == 'history': resumed.cleanup_history(cell)
        elif reader == 'run': sweep_runner.run(resumed, 'validation')
        else: sweep.main(['compare', str(store.root), '--axis', 'bandwidth_hz', '--out', str(tmp_path/'comparison.json')])

@pytest.mark.parametrize('mutation', ['changed', 'missing', 'binding'])
@pytest.mark.parametrize('artifact', ['events.jsonl','payload/result.json'])
def test_peer_free_selected_artifacts_verified_on_resume_and_compare(tmp_path, mutation, artifact):
    from interop_sweep import digest, main, artifact_inventory
    import hashlib
    p=expand(plan()); cell=p['cells'][0]; store=RunStore(tmp_path/'run',p)
    attempt=store.begin(cell); data=b'fixture'; target=attempt/artifact
    target.parent.mkdir(parents=True,exist_ok=True); target.write_bytes(data)
    row=observation(condition=cell,artifacts=artifact_inventory(attempt))
    store.finish(cell,attempt,row)
    if mutation=='missing': target.chmod(0o644); target.unlink()
    elif mutation=='changed':
        target.chmod(0o644); target.write_bytes(b'changed')
    else:
        path=attempt/'result.json'; path.chmod(0o644); value=json.loads(path.read_text()); value['plan_sha256']='bad'
        path.write_text(json.dumps(value))
        selected=store.root/'cells'/f"{cell['cell_id']}.json"; selected.write_text(json.dumps(dict(cell_id=cell['cell_id'],attempt_id=attempt.name,result_sha256=digest(value))))
        # Reach the independent binding check after passing the metadata digest.
        events = [json.loads(line) for line in store.history.read_text().splitlines()]
        for event in events:
            if event['event'] == 'prepare-finalization':
                event['files']['result.json'] = value
                event['digests']['result.json'] = digest(value)
                prepared_pin = digest({k:v for k,v in event.items() if k != 'time_ns'})
            if event['event'] == 'finished':
                event['result_sha256'] = digest(value)
                event['prepare_sha256'] = prepared_pin
        store.history.write_text(''.join(json.dumps(event)+'\n' for event in events))
    with pytest.raises(ValueError,match='artifact|binding'): store.selected(cell)
    with pytest.raises(ValueError,match='artifact|binding'):
        main(['compare',str(store.root),'--axis','bandwidth_hz','--out',str(tmp_path/'comparison.json')])


def test_peer_free_post_spawn_failure_reaps_worker(tmp_path, monkeypatch):
    import sweep_runner as runner
    import sys
    seen=[]; popen=runner.subprocess.Popen; publish=runner.exclusive_json
    def spawn(*args,**kwargs):
        p=popen(*args,**kwargs); seen.append(p); return p
    def fail(path,value):
        if path.name=='process.json': raise OSError('injected process receipt failure')
        return publish(path,value)
    monkeypatch.setattr(runner.subprocess,'Popen',spawn); monkeypatch.setattr(runner,'exclusive_json',fail)
    descriptor=dict(worker=dict(kind='staged-pipe',argv=[sys.executable,'-c','import time; time.sleep(60)']))
    try:
        with pytest.raises(OSError,match='injected'):
            runner.ProcessEndpoint(descriptor,expand(plan())['cells'][0],'A',tmp_path,lambda _:None)
        assert seen[0].poll() is not None
        assert seen[0].stdin.closed and seen[0].stdout.closed
    finally:
        for p in seen:
            if p.poll() is None: p.kill(); p.wait()

@pytest.mark.parametrize('event', ['CONNECTED N0CALL N1CALL 5000', 'CONNECTED N0CALL N1CALL', 'CONNECTED N0CALL N1CALL 500 500'])
def test_peer_free_connected_requires_exact_bandwidth(tmp_path, event):
    import sweep_runner as runner
    import sys
    script='import sys,struct; sys.stdin.readline(); b='+repr(event.encode())+'; sys.stdout.buffer.write(struct.pack("<I",len(b))+b); sys.stdout.buffer.flush()'
    descriptor=dict(worker=dict(kind='staged-pipe',argv=[sys.executable,'-c',script]))
    endpoint=runner.ProcessEndpoint(descriptor,expand(plan())['cells'][0],'A',tmp_path,lambda _:None)
    try:
        with pytest.raises(ValueError,match='bandwidth'): endpoint.request('PING')
        assert endpoint.connected_sample is None
    finally: endpoint.close()


def test_peer_free_sigterm_cancels_and_reaps_sweep(tmp_path):
    import sys,time
    script=tmp_path/'cancel.py'
    worker=tmp_path/'stall.py'; stop=tmp_path/'stop-worker'
    worker.write_text('from pathlib import Path\nimport sys,time\ndeadline=time.monotonic()+60\nwhile not Path(sys.argv[1]).exists() and time.monotonic()<deadline: time.sleep(.02)\n')
    script.write_text('''import sys
from pathlib import Path
import time

import numpy as np
sys.path.insert(0,sys.argv[1])
from sweep_checks import plan
from interop_sweep import expand, RunStore
import sweep_runner as runner
p=expand(plan()); cell=p['cells'][0]; cell['protocol']='vara'; cell['capability']['status']='ready'
descriptor=dict(cell['resolved']['endpoints'][0], worker=dict(kind='staged-pipe',clock_contract='staged-sample/1',argv=[sys.executable,'-I',sys.argv[3],sys.argv[4]]))
cell['resolved']['endpoints']=[descriptor,descriptor]
# Synthetic descriptors bypass source preparation and plan expansion.
import interop_sweep
interop_sweep.verify_plan=lambda _:None
runner.revalidate=lambda _:None
runner.run(RunStore(Path(sys.argv[2]),p),'fixture-validation')
''')
    root=tmp_path/'run'
    with (tmp_path/'runner.log').open('wb') as log:
        proc=portable.spawn([sys.executable,'-B',str(script),str(Path(__file__).resolve().parent),str(root),str(worker),str(stop)],stdout=log,stderr=log)
        record=None
        try:
            deadline=time.monotonic()+10
            while time.monotonic()<deadline and proc.poll() is None:
                records=list(root.glob('attempts/*/*/A/process.json'))
                if records:
                    record=json.loads(records[0].read_text()); break
                time.sleep(.02)
            assert record is not None,(tmp_path/'runner.log').read_text()
            portable.terminate(proc);proc.wait(timeout=15)
            assert not portable.group_alive(record['pid'])
            rows=list(root.glob('attempts/*/*/result.json'));assert len(rows)==1
            row=json.loads(rows[0].read_text())
            assert row['infrastructure_status']=='cancelled' and row['cleanup_status']=='ok'
        finally:
            if proc.poll() is None:proc.kill();proc.wait()
            # A failed fixture exits through its stop token, without signalling a released PID.
            stop.touch()


@pytest.mark.parametrize('width', [500,5000])
def test_peer_free_native_connected_bandwidth_field(width):
    from sweep_runner import connected_fields
    event=f'Host(Connected {{ caller: "N0CALL", answerer: "N1CALL", vias: [], bw: Hf(Hz{width}) }})'
    assert connected_fields(event)==('N0CALL','N1CALL',width)
    with pytest.raises(ValueError,match='bandwidth'):
        connected_fields(event.replace('vias: []','bw: Hf(Hz500), vias: []'))


def test_peer_free_resume_refuses_live_recorded_group_without_signalling(tmp_path,monkeypatch):
    import os,subprocess,sys
    from sweep_runner import process_identity
    p=expand(plan()); cell=p['cells'][0]; store=RunStore(tmp_path/'run',p); attempt=store.begin(cell)
    process=subprocess.Popen([sys.executable,'-I','-c','import time; time.sleep(60)'],start_new_session=True)
    try:
        (attempt/'A').mkdir(); (attempt/'A'/'process.json').write_text(json.dumps(dict(pid=process.pid,process_group=process.pid,start_identity=process_identity(process.pid))))
        unreserved=lambda *args:pytest.fail('resume must not signal an unreserved group identifier')
        monkeypatch.setattr(os,'killpg',unreserved,raising=False);monkeypatch.setattr(portable,'signal_group',unreserved)
        with pytest.raises(ValueError,match='unfinished.*worker.*group'): store.begin(cell)
        assert len(store.attempts(cell))==1
    finally:process.kill();process.wait()


def test_peer_free_resume_reports_reused_process_identity(tmp_path,monkeypatch):
    import interop_ipc
    import sweep_runner
    p=expand(plan()); cell=p['cells'][0]; store=RunStore(tmp_path/'run',p); attempt=store.begin(cell)
    (attempt/'A').mkdir(); (attempt/'A/process.json').write_text(json.dumps(dict(pid=12345,process_group=12345,start_identity='original-start')))
    monkeypatch.setattr(interop_ipc,'live_group_members',lambda pgid:[12345])
    monkeypatch.setattr(sweep_runner,'process_identity',lambda pid:'new-start')
    with pytest.raises(ValueError,match='identity changed.*original-start.*new-start'):store.begin(cell)


def test_peer_free_sigterm_during_cleanup_finishes_reap(tmp_path,monkeypatch):
    import sys
    from check_signals import sigterm_main_thread
    import sweep_runner as runner
    descriptor=dict(worker=dict(kind='staged-pipe',argv=[sys.executable,'-I','-c','import time; time.sleep(60)']))
    endpoint=runner.ProcessEndpoint(descriptor,expand(plan())['cells'][0],'A',tmp_path,lambda _:None)
    original=__import__('interop_ipc').wait_unreaped
    def interrupted(pid,timeout):
        sigterm_main_thread()
        return original(pid,timeout)
    monkeypatch.setattr(__import__('interop_ipc'),'wait_unreaped',interrupted)
    try:
        with runner.cancellation():
            with pytest.raises(KeyboardInterrupt):endpoint.close()
        assert endpoint.process.poll() is not None
    finally:
        if endpoint.process.poll() is None:endpoint.process.kill();endpoint.process.wait()


def test_peer_free_cancel_outside_observation_finalizes_attempt(tmp_path,monkeypatch):
    import sweep_runner as runner
    p=expand(plan());store=RunStore(tmp_path/'run',p)
    def interrupted(*args, **kwargs):raise KeyboardInterrupt
    monkeypatch.setattr(runner,'execute',interrupted)
    assert runner.run(store,'validation')==1
    rows=list(store.root.glob('attempts/*/*/result.json'));assert len(rows)==1
    row=json.loads(rows[0].read_text())
    assert row['infrastructure_status']=='cancelled' and row['cleanup_status']=='unknown'


def test_peer_free_ardop_cleanup_exception_is_recorded():
    from types import SimpleNamespace
    from sweep_runner import ArdopEndpoint
    endpoint=ArdopEndpoint.__new__(ArdopEndpoint)
    endpoint.closed=False;endpoint.cleanup_status='ok'
    def failed():raise RuntimeError('injected cleanup failure')
    endpoint.native=SimpleNamespace(process=SimpleNamespace(close=failed))
    endpoint.close()
    assert endpoint.cleanup_status=='failed'


def test_peer_free_ardop_burst_sweep_requires_the_cell_width():
    from types import SimpleNamespace
    from sweep_runner import ArdopEndpoint
    def endpoint(*events, data=b''):
        end=ArdopEndpoint.__new__(ArdopEndpoint)
        end.burst=True;end.side='A';end.now=end.sequence=0;end.got=bytearray()
        end.connected_sample=end.first_delivery_sample=end.burst_width=end.terminal_type=None
        end.cell=dict(bandwidth_hz=2400,resolved={});end.emit=lambda event:None
        end.native=SimpleNamespace(clips=0,expected_bandwidth=2000,handle=lambda reply:end.got.extend(data),
                                   process=SimpleNamespace(request=lambda *a,**k:(dict(at=0,events=list(events)),None)))
        return end
    opened='CMD STATUS BURST-STREAM CONNECTED S1'
    endpoint('CMD BW 2400',opened,data=b'x').request({})
    for events in (('CMD BW 2000',opened),(opened,),('CMD BW 2400',opened,'CMD BW 500')):
        with pytest.raises(ValueError,match='Burst'):endpoint(*events,data=b'x').request({})


def test_peer_free_ipc_failure_retains_cleanup_through_sweep_retry(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    import ardop.ipc as ipc
    import sweep_runner as runner
    retire = ipc.retire_process
    def failed_cleanup(*args, **kwargs):
        result = retire(*args, **kwargs)
        assert result['live_processes'] == 0
        return dict(result, error='injected cleanup verification failure')
    monkeypatch.setattr(ipc, 'retire_process', failed_cleanup)
    p = expand(plan()); cell = p['cells'][0]
    cell['protocol'] = 'ardop1'
    worker = dict(cell['resolved']['endpoints'][0], worker=dict(kind='ardop-pipe', clock_contract='staged-sample/1'))
    cell['resolved']['endpoints'] = [worker, worker]
    # Keep this synthetic plan's binding consistent without consulting real kits.
    import hashlib
    from interop_sweep import digest, canonical
    raw = {k:v for k,v in cell.items() if k != 'cell_id'}
    p['plan_sha256'] = digest(dict({k:v for k,v in p.items() if k != 'plan_sha256'}, cells=[raw]))
    cell['cell_id'] = hashlib.sha256(bytes.fromhex(p['plan_sha256'])+bytes(8)+canonical(raw)).hexdigest()
    store = RunStore(tmp_path/'run', p)
    attempt = store.begin(cell)
    processes = []
    class Stalled(runner.ArdopEndpoint):
        def __init__(self, descriptor, cell, side, root, emit):
            process = ipc.Process([sys.executable, '-I', '-c', 'import sys; sys.stdin.buffer.read()'], root/(side+'.log'), timeout=.05)
            processes.append(process)
            self.native = SimpleNamespace(process=process)
            self.got = bytearray(); self.cleanup_status = 'ok'; self.closed = False
            self.connected_sample = self.disconnected_sample = None
            self.initial_commands = ('PROBE',)
        def command(self, command, at):
            self.native.process.request(dict(op='probe'))
    monkeypatch.setattr(runner, 'ArdopEndpoint', Stalled)
    monkeypatch.setattr(runner, 'revalidate', lambda _: None)
    row = runner.execute(cell, attempt, 'validation')
    assert row['infrastructure_status'] == 'ipc-watchdog'
    assert 'IPC read stall' in row['reason']
    assert row['cleanup_status'] == 'failed'
    for process in processes:
        assert process.cleanup_result['live_processes'] == 0
        with pytest.raises(RuntimeError, match='cleanup verification failure'):
            process.close()
    store.finish(cell, attempt, row)
    retry = store.begin(cell)
    store.finish(cell, retry, observation(condition=cell))
    report = store.export()
    assert report['cleanup_failures'] == 1 and not report['complete_matrix']
    assert store.row(cell)['attempt_cleanup'][0]['status'] == 'failed'
@pytest.mark.parametrize('kind', ['result', 'cleanup'])
@pytest.mark.parametrize('boundary', ['prepare-before', 'prepare', 'publish-before-first', 'publish-first',
    'publish-before-last', 'publish-last', 'commit', 'commit-after', 'commit-tail'])
def test_peer_free_finalization_recovers_every_publication_boundary(tmp_path, monkeypatch, kind, boundary):
    import interop_sweep as sweep
    p = expand(plan()); cell = p['cells'][0]
    store = RunStore(tmp_path/'run', p); attempt = store.begin(cell)
    original_log, original_publish = store.log, sweep.exclusive_json
    target = 'result.json' if kind == 'result' else ('cleanup.json' if boundary.endswith('first') else 'interrupted.json')
    commit = 'finished' if kind == 'result' else 'interrupted'
    def log(event):
        if boundary == 'prepare-before' and event['event'] == 'prepare-finalization':
            raise KeyboardInterrupt
        if boundary == 'commit-after' and event['event'] == commit:
            original_log(event)
            raise KeyboardInterrupt
        if boundary == 'prepare' and event['event'] == 'prepare-finalization':
            original_log(event)
            raise KeyboardInterrupt
        if boundary in ('commit', 'commit-tail') and event['event'] == commit:
            if boundary == 'commit-tail':
                with store.history.open('ab') as stream: stream.write(b'{"event":"unfinished')
            raise KeyboardInterrupt
        original_log(event)
    def publish(path, value):
        if boundary.startswith('publish-before-') and path.name == target:
            raise KeyboardInterrupt
        original_publish(path, value)
        if boundary.startswith('publish-') and path.name == target:
            raise KeyboardInterrupt
    monkeypatch.setattr(store, 'log', log)
    monkeypatch.setattr(sweep, 'exclusive_json', publish)
    with pytest.raises(KeyboardInterrupt):
        if kind == 'result': store.finish(cell, attempt, observation(condition=cell))
        else: store.begin(cell)
    monkeypatch.setattr(sweep, 'exclusive_json', original_publish)
    resumed = RunStore(store.root, p, resume=True)
    if kind == 'result' and boundary == 'prepare-before':
        assert resumed.selected(cell) is None
        assert resumed.begin(cell) != attempt
    elif kind == 'result':
        selected = resumed.selected(cell)
        assert selected and selected['attempt_id'] == attempt.name
        assert resumed.begin(cell) is None
        assert resumed.export()['valid'] == 1
        sweep.main(['compare', str(store.root), '--axis', 'bandwidth_hz', '--out', str(tmp_path/'compare.json')])
        assert (tmp_path/'compare.json').exists()
    else:
        retry = resumed.begin(cell)
        assert retry != attempt and (attempt/'interrupted.json').exists()
        assert resumed.cleanup_history(cell)[0]['status'] == 'unknown'
        resumed.finish(cell, retry, observation(condition=cell))
        assert resumed.export()['cleanup_unknown'] == 1


def test_peer_free_prepared_finalization_never_blesses_changed_metadata(tmp_path, monkeypatch):
    p = expand(plan()); cell=p['cells'][0]
    store=RunStore(tmp_path/'run', p); attempt=store.begin(cell)
    log=store.log
    def interrupted(event):
        if event['event']=='finished': raise KeyboardInterrupt
        log(event)
    monkeypatch.setattr(store, 'log', interrupted)
    with pytest.raises(KeyboardInterrupt): store.finish(cell, attempt, observation(condition=cell))
    path=attempt/'result.json'; value=json.loads(path.read_text()); value['valid_protocol_observation']=False
    path.write_text(json.dumps(value))
    resumed=RunStore(store.root, p, resume=True)
    for operation in (lambda: resumed.selected(cell), lambda: resumed.begin(cell), resumed.export):
        with pytest.raises(ValueError, match='integrity'): operation()


def test_peer_free_journal_reservation_scales_with_scenario():
    from interop_sweep import reservation
    short = expand(plan())['cells'][0]
    long = expand(plan(deadlines={'transfer_seconds': 600}))['cells'][0]
    def metadata(cell):
        from channel_rng import canonical
        return reservation(cell)-cell['resolved']['observation_samples']*32-3*len(canonical(cell))
    assert metadata(long) > metadata(short)


def test_peer_free_single_clock_exclusion_retains_reason_and_no_staged_claim(monkeypatch):
    import sweep_backends
    from single_impl.contracts import KITS, capability
    def excluded(protocol,station,surface,receipt=None):
        return dict(capability(station),surface=KITS[station]['surface'],bandwidths_hz=KITS[station]['settings'],
                    source_receipt={'synthetic':True},calibration=None,worker=None)
    monkeypatch.setattr(sweep_backends,'resolve',excluded)
    result=expand(plan(protocol=KITS['mercury']['protocol'],stations=['mercury']))
    cell=result['cells'][0]
    assert cell['capability']['reason_code']=='combined-native-step'
    assert cell['resolved']['clock']=='paced-diagnostic/1'
    assert cell['interop']=='not-applicable' and cell['interop_denominator']==0


def test_peer_free_interference_axes_expand_and_stay_off_by_default():
    cw = dict(kind='cw/1', offset_hz=300)
    p = expand(plan(channel=dict(models=['awgn/1'], snr_db=[10], sir_db=[0, 20], interferers=[cw],
                                 headroom_profile='float-calibration/1',
                                 impulsive=dict(model='middleton-class-a/1', A=1, gamma=.1, emission_ms=2))))
    assert [c['channel']['interferers'][0]['sir_db'] for c in p['cells']] == [0., 20.]
    assert all(type(c['channel']['impulsive']['A']) is float for c in p['cells'])
    plain = expand(plan(channel=dict(models=['awgn/1'])))
    assert not {'impulsive', 'interferers'} & plain['cells'][0]['channel'].keys()
    for channel in (dict(models=['awgn/1'], sir_db=[0]), dict(models=['awgn/1'], sir_db=[0], interferers=[dict(cw, sir_db=3)]),
                    dict(models=['awgn/1'], interferers=[dict(kind='keyed-audio/1', sir_db=10, offset_hz=0, period_s=1,
                                                              duty=.5, source_sha256='0'*64)])):
        with pytest.raises(ValueError):
            expand(plan(channel=channel))


def test_peer_free_sequential_declaration_is_hashed_and_read_in_replicate_order(tmp_path):
    import hashlib
    from channel_rng import canonical
    from interop_sweep import digest, statistics
    declaration = dict(outcome='delivery', fails_at=.5, conforms_at=.9, alpha=.1, beta=.1)
    spec = plan(channel=dict(models=['awgn/1'], snr_db=[0, 5, 10, 15]), replicates=12, sequential=declaration)
    p = expand(spec, full=True)
    verify_plan(p)
    assert p['sequential']['conform_at_successes'][3] == 4
    assert p['sequential']['operating']['fails_at']['conforms'] <= .1
    assert expand(spec | dict(sequential=declaration | dict(fails_at=.45)), full=True)['plan_sha256'] != p['plan_sha256']
    assert 'sequential' not in expand(plan(channel=dict(models=['awgn/1'], snr_db=[0, 5, 10, 15]), replicates=12), full=True)
    for bad in (declaration | dict(fails_at=.95), dict(declaration, extra=True)):
        with pytest.raises(ValueError):
            expand(spec | dict(sequential=bad), full=True)
    with pytest.raises(ValueError, match='at least 12 replicates'):
        expand(spec | dict(replicates=8), full=True)
    with pytest.raises(ValueError, match='sweep plan'):
        expand(spec, full=True, operation='throughput')
    forged = copy.deepcopy(p)
    forged['sequential']['conform_at_successes'][3] = 3
    del forged['plan_sha256']
    for cell in forged['cells']:
        del cell['cell_id']
    forged['plan_sha256'] = digest(forged)
    for i, cell in enumerate(forged['cells']):
        cell['cell_id'] = hashlib.sha256(bytes.fromhex(forged['plan_sha256'])+i.to_bytes(8, 'big')+canonical(cell)).hexdigest()
    with pytest.raises(ValueError, match='sequential design'):
        verify_plan(forged)
    cuts = [3, 8, 2, 12, 7, 4, 9, 1, 6, 11, 0, 5]
    rows = []
    for cell in p['cells']:
        snr, replicate = cell['channel']['snr_db'], cell['replicate']
        if snr == 15 and replicate == 2:
            continue
        rows.append(observation('delivery' if snr > cuts[replicate] else 'arq-timeout', condition=cell,
                                cell_id=cell['cell_id'], coverage='exercised'))
    result = statistics(p, rows)
    assert result['scope'].startswith('supplementary')
    [ladder] = result['thresholds']
    assert ladder['status'] == 'fitted' and ladder['clusters'] == 12 and ladder['trials'] == 47
    assert [step['delivered'] for step in ladder['ladder']] == [0, 5, 10, 11]
    assert ladder['estimates'][0]['design_effect'] >= 1
    sequential = result['sequential']
    assert sequential['multiplicity']['family'] == 4
    verdicts = {s['condition']['snr_db']: s for s in sequential['streams'].values()}
    assert verdicts[0]['verdict'] == 'does-not-conform' and verdicts[0]['n'] == 2
    assert verdicts[15]['verdict'] == 'inconclusive' and verdicts[15]['n'] == 2
    assert verdicts[15]['reason'] == 'trial 3 has no valid observation'
    assert verdicts[15]['fixed_sample']['trials'] == 11
    assert verdicts[0]['fixed_sample']['holm'] == 1
    assert verdicts[10]['fixed_sample']['p'] == pytest.approx(79/4096)
    assert verdicts[10]['verdict'] == 'conforms' and verdicts[10]['n'] == 8


def test_peer_free_exports_carry_supplementary_statistics(tmp_path):
    p = expand(plan())
    store = RunStore(tmp_path/'run', p)
    cell = p['cells'][0]
    store.finish(cell, store.begin(cell), observation(condition=cell, coverage='exercised'))
    statistics = store.export()['statistics']
    assert statistics['thresholds'] == [] and 'sequential' not in statistics


def test_peer_free_a_statistics_failure_never_breaks_the_export(tmp_path, monkeypatch):
    import interop_sweep
    def broken(plan, rows):
        raise FloatingPointError('fixture')
    monkeypatch.setattr(interop_sweep, 'statistics', broken)
    p = expand(plan())
    store = RunStore(tmp_path/'run', p)
    cell = p['cells'][0]
    store.finish(cell, store.begin(cell), observation(condition=cell, coverage='exercised'))
    report = store.export()
    assert report['complete_matrix'] and report['statistics'] == dict(error='FloatingPointError: fixture')


DROPOUT = [dict(kind='dropout', seam='rx-a', at_seconds=1, ms=20)]


def test_peer_free_faults_and_interference_partition_summary_groups(tmp_path):
    from interop_sweep import statistics
    clean = dict(model='identity/1', noise_enabled=False)
    p = expand(plan(channel=dict(conditions=[clean, dict(clean, faults=DROPOUT)])))
    groups = RunStore(tmp_path/'faults', p).export()['condition_groups'].values()
    assert sorted(g['condition'].get('audio_faults') == p['cells'][1]['audio_faults']['declared'] for g in groups) == [False, True]
    assert all(g['summary']['requested'] == 1 for g in groups)
    cw = dict(kind='cw/1', offset_hz=300)
    p = expand(plan(channel=dict(models=['awgn/1'], snr_db=[10], sir_db=[0, 20], interferers=[cw],
                                 headroom_profile='float-calibration/1')))
    assert len(RunStore(tmp_path/'sir', p).export()['condition_groups']) == 2
    ladder = [dict(model='awgn/1', snr_db=s) for s in (0, 10)]
    p = expand(plan(channel=dict(conditions=ladder+[dict(c, faults=DROPOUT) for c in ladder])))
    labels = [t['condition'] for t in statistics(p, [])['thresholds']]
    assert len(labels) == 2 and labels[0] != labels[1]


def test_peer_free_realtime_declarations_are_comparison_conditions():
    from interop_metrics import comparison_conditions
    cells = [expand(plan(**extra))['cells'][0] for extra in (
        {}, dict(realtime=dict(block_ms=20)), dict(realtime=dict(block_ms=10)), dict(realtime=dict(block_ms=20, paced=True)))]
    conditions = [comparison_conditions(dict(condition=c)) for c in cells]
    assert 'realtime' not in conditions[0]
    assert {k.split('.')[0] for k in compatible(conditions[0], conditions[1], axes=['channel.snr_db'])} == {'realtime'}
    assert compatible(conditions[1], conditions[2], axes=['channel.snr_db']) == ['realtime.block_ms', 'realtime.block_samples']
    assert 'realtime.paced' in compatible(conditions[1], conditions[3], axes=['channel.snr_db'])


def test_peer_free_keyed_audio_interferer_plays_a_recorded_source_file(tmp_path):
    import hashlib
    import numpy as np
    from sweep_runner import execute
    n = np.arange(9001)
    source = tmp_path/'tx-a.f64le'
    source.write_bytes((.1*np.sin(n*.2)*np.cos(n*.004)).astype('<f8').tobytes())
    sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
    keyed = dict(kind='keyed-audio/1', offset_hz=150, period_s=.25, duty=.3, source=str(source))
    def keyed_plan(*interferers, **channel):
        return plan(channel=dict(dict(models=['awgn/1'], snr_db=[10], interferers=list(interferers)), **channel))
    p = expand(keyed_plan(keyed, sir_db=[0, 10]))
    assert [c['channel']['interferers'] for c in p['cells']] == [
        [dict(kind='keyed-audio/1', offset_hz=150., period_s=.25, duty=.3, source_sha256=sha256, sir_db=s)] for s in (0., 10.)]
    assert all(c['resolved']['sources'] == [dict(path=str(source.resolve()), sha256=sha256, active_fraction=1.,
                                                 active_threshold_db=20., active_frame_samples=480)] for c in p['cells'])
    assert expand(keyed_plan(dict(keyed, source_sha256=sha256), sir_db=[0]))['cells'][0]['channel'] == p['cells'][0]['channel']
    assert 'sources' not in expand(plan())['cells'][0]['resolved']
    for interferer, match in ((dict(keyed, source_sha256='0'*64), 'differs'),
                              ({k: v for k, v in keyed.items() if k != 'source'} | dict(source_sha256=sha256), 'by path'),
                              (dict(kind='cw/1', offset_hz=0, source=str(source)), 'only keyed'),
                              (dict(keyed, offset_hz=2900), 'under 1%'),
                              (dict(keyed, source=str(tmp_path/'absent.f64le')), 'absent.f64le')):
        with pytest.raises(ValueError, match=match):
            expand(keyed_plan(interferer, sir_db=[0]))
    cell = p['cells'][0]
    for run in ('first', 'second', 'plain', 'changed'):
        (tmp_path/run).mkdir()
    rx = []
    for run in ('first', 'second'):
        row = execute(cell, tmp_path/run, 'synthetic-validation-hash')
        assert row['coverage'] == 'exercised'
        rx.append([(tmp_path/run/f'rx-{s}.f64le').read_bytes() for s in 'ab'])
    assert rx[0] == rx[1]
    plain = copy.deepcopy(cell)
    del plain['channel']['interferers'], plain['resolved']['sources']
    execute(plain, tmp_path/'plain', 'synthetic-validation-hash')
    assert (tmp_path/'plain'/'rx-b.f64le').read_bytes() != rx[0][1]
    source.write_bytes(source.read_bytes()[8:])
    row = execute(cell, tmp_path/'changed', 'synthetic-validation-hash')
    assert row['infrastructure_status'] == 'preflight-mismatch' and 'differs' in row['reason']


def test_peer_free_relative_sources_resolve_against_the_specification(tmp_path, monkeypatch):
    import numpy as np
    import interop_sweep as sweep
    home, specs = tmp_path/'home', tmp_path/'specs'
    for directory in (home, specs):
        directory.mkdir()
    pcm = np.sin(np.arange(4800)*.2).astype('<f8').tobytes()
    (specs/'tx.f64le').write_bytes(pcm)
    (home/'tx.f64le').write_bytes(pcm[8:])
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('USERPROFILE', str(home))
    monkeypatch.chdir(tmp_path)
    keyed = dict(kind='keyed-audio/1', sir_db=10, offset_hz=0, period_s=1, duty=.5)
    for source, expected in (('tx.f64le', specs/'tx.f64le'), ('~/tx.f64le', home/'tx.f64le')):
        spec = specs/'spec.json'
        spec.write_text(json.dumps(plan(channel=dict(models=['awgn/1'], interferers=[dict(keyed, source=source)]))))
        out = tmp_path/f'{expected.parent.name}.json'
        assert sweep.main(['plan', str(spec), '--out', str(out)]) == 0
        assert json.loads(out.read_text())['cells'][0]['resolved']['sources'][0]['path'] == str(expected.resolve())


CW = dict(kind='cw/1', sir_db=10, offset_hz=300)


@pytest.mark.parametrize('extra', [dict(faults=[dict(kind='dropout', seam='rx-a', ms=20, count=2, window_seconds=[0, 5])]),
                                   dict(reverse=dict(interferers=[CW]))], ids=['seeded-faults', 'reverse-interferers'])
def test_peer_free_ladders_span_replicates_and_name_their_impairments(extra):
    from interop_sweep import statistics
    p = expand(plan(replicates=3, channel=dict(conditions=[dict(model='awgn/1', snr_db=s, **extra) for s in (0, 10)])), full=True)
    assert len(p['cells']) == 6
    [ladder] = statistics(p, [])['thresholds']
    if 'faults' in extra:
        assert len({canonical(c['audio_faults']['events']) for c in p['cells']}) == 3
        assert ladder['condition']['audio_faults'] == p['cells'][0]['audio_faults']['declared']
    else:
        assert ladder['condition']['reverse_interferers'] == [dict(CW, sir_db=10., offset_hz=300.)]


def test_peer_free_front_ends_are_conditions(tmp_path):
    from interop_metrics import comparison_conditions
    from interop_sweep import statistics
    from sweep_runner import execute
    clean = dict(model='identity/1', noise_enabled=False)
    narrow = dict(A='ssb-narrow/1', B=dict(profile='data-wide/1', turnaround_ms=20))
    with pytest.raises(ValueError, match='duplicate'):
        expand(plan(channel=dict(conditions=[clean, dict(clean, front_end=dict(A='ideal/1'))])))
    p = expand(plan(channel=dict(conditions=[clean, dict(clean, front_end=narrow)])))
    assert 'front_end' not in p['cells'][0]
    assert p['cells'][1]['front_end']['declared'] == dict(A='ssb-narrow/1', B=dict(profile='data-wide/1', turnaround_ms=20.))
    groups = RunStore(tmp_path/'groups', p).export()['condition_groups'].values()
    assert sorted('front_end' in g['condition'] for g in groups) == [False, True]
    conditions = [comparison_conditions(dict(condition=c)) for c in p['cells']]
    assert 'front_end' not in conditions[0] and conditions[1]['front_end'] == p['cells'][1]['front_end']
    assert {k.split('.')[0] for k in compatible(conditions[0], conditions[1], axes=['channel.snr_db'])} == {'front_end'}
    ladder = [dict(model='awgn/1', snr_db=s) for s in (0, 10)]
    p = expand(plan(channel=dict(conditions=ladder+[dict(c, front_end=narrow) for c in ladder])))
    labels = [t['condition'] for t in statistics(p, [])['thresholds']]
    assert len(labels) == 2 and labels[1]['front_end'] == p['cells'][-1]['front_end']['declared']
    (tmp_path/'run').mkdir()
    row = execute(p['cells'][-1], tmp_path/'run', 'synthetic-validation-hash')
    assert row['infrastructure_status'] == 'not-applicable' and row['reason'] == 'rig front ends need staged endpoints'
