# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pure Besra demand contracts; never import or execute the pinned package."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from ardop import besra_demand_support as support
from ardop.besra_demand_trace import Ledger, trace_intervals
from ardop.demand_capture import original_payload, assess, COVERAGE
from throughput_workload import HIGH

V090 = 'b78e02abb96f4584ae6afff48ed29c5d2e0647b3'


@pytest.fixture
def v090(monkeypatch):
    monkeypatch.setattr(support, 'pin', lambda kit: {'commit': V090})


@pytest.fixture
def source(tmp_path, monkeypatch, v090):
    ladders = {200: ((0x48, 82), (0x42, 84), (0x40, None)),
               500: ((0x48, 80), (0x42, 84), (0x40, 84), (0x50, None)),
               1000: ((0x4c, 80), (0x4a, 80), (0x50, 80), (0x60, None)),
               2000: ((0x4c, 80), (0x4a, 80), (0x50, 80), (0x60, 76), (0x70, None))}
    session = f'_DATA_LADDER: dict = {ladders!r}\n_outbound = bytearray()\n_in_process = 0\n'
    data = [(0x48, 'FSK', 1, 'FSK', 50, 16, 4), (0x42, 'PSKS', 1, 'PSK', 100, 16, 8),
            (0x40, 'PSK', 1, 'PSK', 100, 64, 32), (0x50, 'PSK', 2, 'PSK', 100, 64, 32),
            (0x4c, 'FSKS', 1, 'FSK', 100, 32, 8), (0x4a, 'FSK', 1, 'FSK', 100, 64, 16),
            (0x60, 'PSK', 4, 'PSK', 100, 64, 32), (0x70, 'PSK', 8, 'PSK', 100, 64, 32)]
    control = [(0x23, 'BREAK'), (0x24, 'IDLE'), (0x29, 'DISC'), (0x2c, 'END'),
               (0x2d, 'ConRejBusy'), (0x2e, 'ConRejBW'), (0x30, 'IDFrame')]
    control += [(0x31+i, f'ConReq{bw}{kind}') for i, (kind, bw) in enumerate(
        (kind, bw) for kind in ('M', 'F') for bw in (200, 500, 1000, 2000))]
    control += [(0x39+i, f'ConAck{bw}') for i, bw in enumerate((200, 500, 1000, 2000))]
    control += [(0x3d, 'PingAck'), (0x3e, 'Ping')]
    files = {support.SESSION: session, support.FRAME: f'_DATA = {data!r}\n_CONTROL = {control!r}\n',
             support.MODEM: 'accepted_total = confirmed_total = discarded_total = 0\n'}
    for name, text in files.items():
        p = tmp_path/name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    review = dict(schema='hfinterop.besra-queue-review/1',
                  files={n: hashlib.sha256(t.encode()).hexdigest() for n, t in files.items()},
                  references=support.scan(tmp_path))
    monkeypatch.setattr(support, 'pinned_audit', lambda: copy.deepcopy(review))
    return tmp_path, review


@pytest.mark.parametrize('change', ['add', 'remove', 'move', 'edit', 'surrounding', 'new-file'])
def test_audit_rejects_changed_references_and_dispatch(source, change):
    root, _ = source
    assert support.audit_complete(support.source_audit(root))
    p = root/support.SESSION
    text = p.read_text()
    if change == 'add': text += 'confirmed_total = 0\n'
    if change == 'remove': text = text.replace('_in_process = 0\n', '')
    if change == 'move': text = '\n'+text
    if change == 'edit': text = text.replace('_in_process = 0', '_in_process = 1')
    if change == 'surrounding': text += 'def new_dispatch(): pass\n'
    if change == 'new-file': (p.parent/'extra.py').write_text('x = self._outbound\n')
    p.write_text(text)
    assert not support.audit_complete(support.source_audit(root))


@pytest.mark.parametrize('bw, n', [(200, 6), (500, 8), (1000, 8), (2000, 10)])
def test_inventory_matrix_reachability(source, bw, n):
    from ardop.demand_inventory import inventory
    from ardop.demand_matrix import declaration
    modes = inventory('besra', bw, source[0])
    data = [m for m in modes if m['kind'] == 'data']
    controls = {m['native_type'] for m in modes if m['kind'] == 'control'}
    assert len(data) == n
    assert len(controls) == 82
    assert not controls & {0x2d, 0x3d, 0x3e}
    assert set(range(32)) | set(range(0xe0, 0x100)) <= controls
    matrix = declaration('besra', modes, support.REFERENCE_BYTES)
    assert all(c['bound'] < 65536 for c in matrix['cases'])
    assert all(c['parity'] == (int(c['mode'], 16) & 1) for c in matrix['cases'])
    assert len({json.dumps(c, sort_keys=True) for c in matrix['cases']}) == len(matrix['cases'])
    assert all(c['window'] == 'final' for c in matrix['cases'] if c['entry'] in support.FINAL_ENTRIES)
    assert all(c['parity'] == 0 and c['mode'] == data[0]['id'] for c in matrix['cases'] if c['entry'] == 'connect-ack')
    assert all(not(c['window'] == 'partial' and c['entry'] in ('ack-up', 'ack-retry-rung')) for c in matrix['cases'])
    assert all(r['source'] and r['reason'] for r in matrix['unreachable'])


def test_inventory_pins_frame_dispatch(source):
    root, _ = source
    p = root/support.MODEM
    p.write_text(p.read_text()+'def additional_send(): pass\n')
    with pytest.raises(ValueError, match='inventory source differs'):
        support.inventory(root, 500)


def test_tail_purge_preserves_original_offsets_after_refill_and_ack():
    q = Ledger(0, 10)
    assert q.remove(6, tail=True) == [[4, 6]]
    q.admit(6)
    assert q.prefix(10) == [[0, 4], [10, 6]]
    assert q.remove(4) == [[0, 4]]
    assert q.prefix(6) == [[10, 6]]
    assert q.admitted == 16
    with pytest.raises(ValueError): q.prefix(7)


def host(queue, admitted, added=0, usable=True):
    return dict(event='HOST', usable=usable, native_free=65536-(queue-added) if usable else 0,
                added=added, queue=queue, admitted=admitted)


def read(offset, count, fresh, mode='0x48', call_bytes=None, reader='session.py:904'):
    return dict(event='read', stage='HOST', offset=offset, bytes=count,
                call_bytes=count if call_bytes is None else call_bytes, fresh_bytes=fresh,
                payload_hex=original_payload(offset, count, 0).hex(), triggered=True,
                mode=mode, reader=reader)


def basic_row(entry='host-send', bound=16):
    return dict(kit='besra', trace_version=2, case=dict(entry=entry, window='partial', pattern=0, mode='0x48'),
                queue_bound=bound, native_capacity=65536, queue_origin=0, initial_admitted=0,
                available=0, retained_ranges=[], consumed_original=bound, triggered_consumed=bound,
                native_host_free=65536-bound, final_ranges=[[0, bound]], reads=1,
                events=[host(bound, bound, bound), read(0, bound, bound),
                        dict(event='TX', stage='HOST', kind='data', mode='0x48'), host(bound, bound)])


def test_inline_host_read_belongs_to_opening_interval(v090):
    row = basic_row()
    assert trace_intervals(row)['totals'] == [16]
    row['events'][0], row['events'][1] = row['events'][1], row['events'][0]
    with pytest.raises(ValueError, match='open and close'): trace_intervals(row)


def test_unusable_host_does_not_split_interval(v090):
    row = basic_row()
    row['events'].insert(2, host(16, 16, usable=False))
    assert trace_intervals(row)['totals'] == [16]


def test_retry_is_a_read_but_zero_fresh_bytes(v090):
    row = basic_row('retry-timer')
    row.update(initial_admitted=16, available=16, retained_ranges=[[0, 16]], consumed_original=0, triggered_consumed=0)
    row['events'][0] = host(16, 16)
    row['events'][1] = read(0, 16, 0, reader='session.py:576')
    assert trace_intervals(row)['maximum'] == 0


@pytest.mark.parametrize('stage, reader', [('RX', 'session.py:920'),
                                         ('TIMERS', 'session.py:576')])
def test_same_rung_nak_requires_read_even_after_quiet_hosts(v090, stage, reader):
    row = basic_row('retry-nak')
    row.update(initial_admitted=16, available=16, retained_ranges=[[0, 16]],
               consumed_original=0, triggered_consumed=0)
    row['events'][0] = host(16, 16)
    row['events'][1] = dict(read(0, 16, 0, reader=reader), stage=stage)
    row['events'][2]['stage'] = stage
    row['events'][1:1] = [host(16, 16), host(16, 16)]
    assert trace_intervals(row)['maximum'] == 0
    # A silent trace must fail even when its counters/ledger are consistent.
    row['events'] = [e for e in row['events'] if e['event'] not in ('read', 'TX')]
    row['reads'] = 0
    with pytest.raises(ValueError, match='entry reader coverage differs'):
        trace_intervals(row)


def test_ack_after_completed_retry_still_requires_requested_mode(v090):
    row = basic_row('ack-after-retry')
    assert trace_intervals(row)['maximum'] == 16
    row['events'][1]['mode'] = '0x49'
    with pytest.raises(ValueError, match='reader actual mode differs'):
        trace_intervals(row)


@pytest.mark.parametrize('repeat', ['immediate', 'timer', 'missing'])
def test_same_rung_nak_observes_repeat_through_original_cutoff(repeat):
    from types import SimpleNamespace
    from ardop.besra_demand import Bench
    b = Bench.__new__(Bench)
    b.session = SimpleNamespace(_next_data_repeat=10)
    b.data_tx_count = 1
    calls = []
    def peer_frame(ft):
        calls.append(('NAK', ft))
        if repeat == 'immediate':
            b.data_tx_count += 1
        # Moving a native deadline must not let an absent repeat evade cutoff.
        b.session._next_data_repeat = 20
    def wait_until(cutoff):
        calls.append(('wait', cutoff))
        if repeat == 'timer':
            b.data_tx_count += 1
    b.peer_frame, b.wait_until = peer_frame, wait_until
    b.drain = lambda: calls.append(('drain',))
    if repeat == 'missing':
        with pytest.raises(ValueError, match='missing repeat before cutoff'):
            b.same_rung_nak()
    else:
        b.same_rung_nak()
    assert calls == ([('NAK', 0)] if repeat == 'immediate' else
                     [('NAK', 0), ('wait', 10), ('drain',)])


def test_purge_tail_ledger_and_payload_gap(v090):
    row = basic_row('ack', 10)
    row.update(initial_admitted=10, available=10, retained_ranges=[[0, 4]],
               consumed_original=6, triggered_consumed=6, native_host_free=65526,
               final_ranges=[[0, 4], [10, 6]])
    row['events'] = [host(10, 10), dict(event='discard', stage='HOST', bytes=6, offset=4,
                    ranges=[[4, 6]], position='tail'), host(10, 16, 6),
                    read(0, 4, 0, call_bytes=10), read(10, 6, 6, call_bytes=10),
                    dict(event='TX', stage='HOST', kind='data', mode='0x48'), host(10, 16)]
    assert trace_intervals(row)['maximum'] == 6
    row['events'][4]['offset'] = 4
    with pytest.raises(ValueError, match='queue head'): trace_intervals(row)


@pytest.mark.parametrize('change', ['payload', 'free', 'fresh', 'refill', 'retirement', 'capacity', 'unclosed'])
def test_invalid_trace_fails_closed(change):
    row = basic_row()
    if change == 'payload': row['events'][1]['payload_hex'] = '00'*16
    if change == 'free': row['events'][-1]['native_free'] -= 1
    if change == 'fresh': row['events'][1]['fresh_bytes'] = 0
    if change == 'refill': row['events'][0]['added'] -= 1
    if change == 'retirement': row['final_ranges'] = [[1, 16]]
    if change == 'capacity': row['native_capacity'] = 16
    if change == 'unclosed': row['events'].pop()
    with pytest.raises(ValueError): trace_intervals(row)


def synthetic_capture(source, bw=200):
    root, _ = source
    modes = support.inventory(root, bw)
    matrix = support.declaration(modes)
    sizes = {m['id']: m['setup_frame_bytes'] for m in modes if m['kind'] == 'data'}
    rows = []
    for case in matrix['cases']:
        bound = case['bound']
        retained = sizes[case['from_mode']] if case['from_mode'] else 0
        fresh_host = case['entry'] in ('host-send', 'host-id', 'idle-resume')
        initial = 0 if fresh_host else bound
        q = Ledger(0, initial)
        r = dict(kit='besra', trace_version=2, case=case, queue_bound=bound, native_capacity=65536,
                 queue_origin=0, initial_admitted=initial, available=initial,
                 retained_ranges=[[0, retained]] if retained else [], actual_mode=case['mode'],
                 final_state='ISS', reads=0, retained=retained, pcm_hash='fixture', state_hash='fixture', tx_count=0)
        events = [host(bound, bound, bound-initial)]
        q.admit(bound-initial)
        consumed = 0
        if case['entry'] in support.FINAL_ENTRIES:
            removed = q.remove(retained)
            events.append(dict(event='retire', stage='RX', bytes=retained, offset=0,
                               ranges=removed, position='head'))
            r['final_state'] = 'IDLE' if case['entry'] == 'completion' else 'DISC'
        elif case['entry'] not in support.ZERO_ENTRIES:
            # Synthetic accounting evidence, not a substitute for native execution.
            consumed = 0 if retained else 1
            event = read(0, 1, consumed, case['mode'])
            event['payload_hex'] = original_payload(0, 1, case['pattern']).hex()
            events.append(event)
            events.append(dict(event='TX', stage='HOST', kind='data', mode=case['mode']))
            r['reads'] = r['tx_count'] = 1
        events.append(host(q.size, q.admitted))
        r.update(events=events, consumed_original=consumed, triggered_consumed=consumed,
                 native_host_free=65536-q.size, final_ranges=copy.deepcopy(q.ranges))
        rows.append(r)
    header = dict(schema='hfinterop.ardop-round-capture/2', provenance=dict(kit='besra'),
                  modes=modes, reference_bytes=support.REFERENCE_BYTES, matrix=matrix, gaps=[],
                  source_audit=support.source_audit(root), setting_hz=bw,
                  controls=[dict(mode=m['id'], consumed_original=0) for m in modes if m['kind'] == 'control'])
    return header, rows


def test_full_matrix_assessment_and_final_self_comparison(source):
    header, rows = synthetic_capture(source)
    result = assess(header, rows)
    assert result['coverage'] == COVERAGE
    assert len(result['high_reference_self_comparisons']) == 24
    assert result['maximum_bytes'] == 1
    assert not result['high_reference_differences']
    rows.pop()
    assert assess(header, rows)['coverage'] == 'incomplete'


def test_corrupt_audit_blocks_complete_capture(source):
    header, rows = synthetic_capture(source)
    header['source_audit']['references'][0]['line'] += 1
    assert assess(header, rows)['coverage'] == 'incomplete'


@pytest.mark.parametrize('entry', ['completion', 'close'])
@pytest.mark.parametrize('change', ['state', 'queue', 'read', 'refill'])
def test_final_requires_exhausted_feeder_and_native_drain(source, entry, change):
    _, rows = synthetic_capture(source)
    row = next(r for r in rows if r['case']['entry'] == entry)
    if change == 'state': row['final_state'] = 'ISS'
    if change == 'queue': row['final_ranges'] = [[0, row['queue_bound']]]
    if change == 'read': row['events'].insert(1, read(0, 1, 0))
    if change == 'refill': row['events'][-1]['added'] = 1
    with pytest.raises(ValueError): trace_intervals(row)


def test_coordinator_recording_off_and_48khz_perturbation(source, tmp_path, monkeypatch):
    import ardop.round_demand as demand
    header, rows = synthetic_capture(source)
    row = next(r for r in rows if r['case']['entry'] == 'host-send')
    header['matrix']['cases'] = [row['case']]
    import ardop.besra_demand_capture as coordinator
    import subprocess
    called = []
    changed = False
    def execute(argv, *, stdout, stderr, cwd):
        called.append(argv)
        manifest = json.loads(Path(argv[-1]).read_text())
        assert manifest == dict(setting_hz=header['setting_hz'], cases=[row['case']])
        baseline = {k: row[k] for k in ('pcm_hash', 'state_hash', 'tx_count')}
        if changed:
            baseline['state_hash'] = 'changed'
        stdout.write(json.dumps([row, baseline, row])+'\n')
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(coordinator.subprocess, 'run', execute)
    assert demand.capture_besra(['fixture'], header, tmp_path/'first.jsonl') == [row]
    assert len(called) == 1
    changed = True
    with pytest.raises(ValueError, match='observation changed'):
        demand.capture_besra(['fixture'], header, tmp_path/'second.jsonl')


def test_failed_besra_audit_refuses_before_build(source, tmp_path, monkeypatch):
    import ardop.round_demand as demand
    root, _ = source
    (root/support.MODEM).write_text('changed\n')
    descriptor = dict(status='ready', source_receipt=dict(source_copy=str(root)))
    monkeypatch.setattr('sweep_backends.resolve', lambda *args: descriptor)
    monkeypatch.setattr(demand, 'build_probe', lambda *args: pytest.fail('build before audit'))
    result = demand.probe('besra', 500, tmp_path/'probe')
    assert result['coverage'] == 'incomplete' and 'audit' in result['error']
    assert json.loads((tmp_path/'probe/first.jsonl').read_text())['source_audit']['complete'] is False


def test_fixture_stages_follow_worker_order_and_advance_between_hosts():
    from types import SimpleNamespace
    import numpy as np
    from ardop.besra_demand import Bench
    b = Bench.__new__(Bench)
    b.np, b.block, b.at, b.started, b.active = np, 480, 0, False, False
    calls = []
    b.station = SimpleNamespace(
        output=lambda n: calls.append(('pull', n)) or np.zeros(n),
        complete=lambda at: calls.append(('TX-COMPLETE', at)),
        rx=lambda samples, at: calls.append(('RX', at)),
        timer=lambda at: calls.append(('TIMERS', at)))
    b.sync = lambda: None
    b.host_stage = lambda: calls.append(('HOST', b.at))
    b.step(count=0)
    b.step(count=0)
    assert calls == [('TX-COMPLETE', 0), ('HOST', 0), ('TIMERS', 0),
                     ('pull', 1), ('TX-COMPLETE', 4), ('RX', 4), ('HOST', 4), ('TIMERS', 4)]


def test_fixture_marks_host_before_inline_read_and_preserves_unusable_total():
    from types import SimpleNamespace
    from ardop.besra_demand import Bench
    b = Bench.__new__(Bench)
    b.stage, b.command_at_host, b.at = '', None, 0
    b.bound, b.refill, b.final, b.active, b.pattern = 8, True, False, True, 0
    b.ledger, b.events, b.maximum, b.total = Ledger(), [], 0, 7
    b.sync = lambda **kw: None
    def data(payload, at):
        assert b.events[-1]['event'] == 'HOST'
        assert b.events[-1]['added'] == len(payload) == 8
        assert b.ledger.admitted == 8
        b.total += 8
        b.station.admitted += 8
    b.station = SimpleNamespace(flow=lambda: dict(native_free=65536), data=data, admitted=0)
    b.host_stage()
    assert b.maximum == 7 and b.total == 8
    b.station.flow = lambda: dict(native_free=0)
    b.host_stage()
    assert b.total == 8 and b.events[-1]['usable'] is False


def test_commit_selects_audit_readers_and_citations(source):
    from ardop.besra_demand import RecordingTransport
    root, _ = source
    readers = (576, 904, 920)
    modes = support.inventory(root, 200)
    baseline = support.declaration(modes)
    # The source fixture substitutes its audit, so inspect the selected shipped file.
    review = json.loads(support.review_files()[0].read_text())
    assert all(any(r['file'] == support.SESSION and r['line'] == line
                   for r in review['references']) for line in readers)
    assert support.reader_lines() == dict(zip(('tick', '_send_data', '_retransmit'), readers))
    assert RecordingTransport(None).readers == support.reader_lines()
    matrix = support.declaration(modes)
    assert matrix['cases'] == baseline['cases']
    import re
    lines = support.pinned_lines()
    for old, new in zip(baseline['unreachable'], matrix['unreachable']):
        path, numbers = old['source'].rsplit(':', 1)
        assert new == old | {'source': path+':'+re.sub(r'\d+', lambda m: str(lines[m[0]]), numbers)}
    row = basic_row()
    for line in readers:
        row['events'][1]['reader'] = f'session.py:{line}'
        assert trace_intervals(row)['maximum'] == 16
    for line in (602, 936, 952, 999):
        row['events'][1]['reader'] = f'session.py:{line}'
        with pytest.raises(ValueError, match='unknown Besra reader'):
            trace_intervals(row)


@pytest.mark.parametrize('operation', ['pinned_audit', 'reader_lines', 'declaration', 'trace'])
def test_unknown_commit_has_no_review_fallback(monkeypatch, operation):
    monkeypatch.setattr(support, 'pin', lambda kit: {'commit': 'unreviewed'})
    with pytest.raises(ValueError, match='no review for hfmodem commit unreviewed'):
        if operation == 'trace': trace_intervals(basic_row())
        elif operation == 'declaration': support.declaration([])
        else: getattr(support, operation)()


@pytest.mark.parametrize('resolved, message', [
    (None, 'run hfinterop --kit ardop setup besra'),
    ('c'*40, 'no review for hfmodem commit '+'c'*40),
])
def test_shipped_tag_pin_refuses_demand(tmp_path, monkeypatch, resolved, message):
    import ardop.round_demand as demand
    from ardop.sources import pins
    monkeypatch.delenv('HFMODEM_COMMIT', raising=False)
    monkeypatch.setenv('HFINTEROP_ARDOP_CACHE', str(tmp_path/'cache'))
    if resolved:
        receipt = tmp_path/'cache/sources/besra.json'
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps(dict(tag=pins()['besra']['tag'], commit=resolved,
                                           archive_sha256='a'*64, inventory_sha256='b'*64, file_count=1)))
    descriptor = dict(status='ready', source_receipt=dict(source_copy=str(tmp_path)))
    monkeypatch.setattr('sweep_backends.resolve', lambda *args: descriptor)
    monkeypatch.setattr(demand, 'build_probe', lambda *args: pytest.fail('build before review'))
    result = demand.probe('besra', 500, tmp_path/'probe')
    assert result['coverage'] == 'incomplete' and message in result['error']


@pytest.mark.parametrize('missing', [0, 1])
def test_missing_commit_review_fails_closed(v090, monkeypatch, missing):
    paths = list(support.review_files())
    paths[missing] = paths[missing].with_name('missing-review.json')
    monkeypatch.setattr(support, 'review_files', lambda: paths)
    with pytest.raises(FileNotFoundError):
        (support.pinned_audit if missing == 0 else support.reader_lines)()


@pytest.mark.parametrize('entry', ['ack-after-retry', 'retry-nak'])
def test_retry_completes_on_correct_side_of_measurement(monkeypatch, entry):
    import sys
    from types import SimpleNamespace
    from ardop import besra_demand as demand
    calls = []
    class FakeBench:
        def __init__(self, *args):
            self.session = SimpleNamespace(_sub=SimpleNamespace(name='ISS_CONACK'),
                                           _last_data_type=0x49, _rungs_worked=set())
            self.station = SimpleNamespace(modem=SimpleNamespace(connected=True))
        def peer_frame(self, ft, payload=b''): calls.append(('peer', ft))
        def fill_setup(self): calls.append('fill')
        def same_rung_nak(self): calls.append('completed-retry')
        def open(self, case): calls.append('open')
        def finish(self): return calls
    monkeypatch.setattr(demand, 'Bench', FakeBench)
    monkeypatch.setitem(sys.modules, 'hfmodem.besra.arq.session',
                        SimpleNamespace(CONACK={200: 0x39}, _DATA_LADDER={200: [(0x48, 82)]}))
    case = dict(entry=entry, mode='0x48', from_mode='0x49', bound=16, pattern=0)
    result = demand.run_declared('unused', 200, case, 480, True)
    expected = ['completed-retry', 'open', ('peer', 0xe0)] if entry == 'ack-after-retry' else ['open', 'completed-retry']
    assert result == [('peer', 0x39), ('peer', 0xff), 'fill', *expected]


@pytest.mark.parametrize('active', [False, True])
@pytest.mark.parametrize('frame', [0x48, 0x24])
def test_repeat_counter_counts_only_data_including_setup(active, frame):
    from types import SimpleNamespace
    import numpy as np
    from ardop.besra_demand import Bench
    b = Bench.__new__(Bench)
    b.station = SimpleNamespace(emit=lambda samples: None, ft=frame,
                               tx=SimpleNamespace(frames=[(0, 4, np.zeros(1), None)]))
    b.data_types = {0x48}
    b.active, b.data_tx_count, b.tx_count = active, 0, 0
    b.pcm, b.spans, b.events = hashlib.sha256(), [], []
    b.stage, b.at = 'TIMERS', 0
    b.emit(np.zeros(1))
    assert b.data_tx_count == int(frame == 0x48)
    assert b.tx_count == int(active)
