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
V0102 = '29b09ea873e698f3b7d0d10c125d615cc6bfcbae'
V0103 = 'a80508fd987b25018a6fad008cbd956df489d784'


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


@pytest.mark.parametrize('behaviour', [set(), {'nak-shift-only'}])
@pytest.mark.parametrize('repeat', ['immediate', 'timer', 'missing'])
def test_same_rung_nak_observes_repeat_through_original_cutoff(repeat, behaviour):
    from types import SimpleNamespace
    from ardop.besra_demand import Bench
    b = Bench.__new__(Bench)
    b.session = SimpleNamespace(_next_data_repeat=10)
    b.data_tx_count = 1
    b.behaviour, b.differences = behaviour, []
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
    declared_inline = not behaviour
    assert b.differences == ([] if (repeat == 'immediate') == declared_inline else
                             ['same-rung NAK resent '+('at once' if repeat == 'immediate' else 'only by the repeat timer')])


def bare_bench(behaviour, keys_idle=True, hears=True, state='ISS'):
    from types import SimpleNamespace
    from ardop.besra_demand import Bench
    b = Bench.__new__(Bench)
    b.behaviour, b.at, calls = behaviour, 0, []
    b.session = SimpleNamespace(state=SimpleNamespace(value=state), _idle_unanswered=True)
    def step():
        calls.append('step')
        b.at += 480
        if keys_idle:
            b.session.state.value = 'IDLE'
    def peer_frame(ft):
        calls.append(('peer', ft))
        b.session._idle_unanswered = not hears
    b.step, b.peer_frame, b.drain = step, peer_frame, lambda: calls.append('drain')
    return b, calls


def test_answer_idle_waits_for_the_idle_then_answers_it():
    b, calls = bare_bench({'idle-held'})
    b.answer_idle()
    assert calls == ['step', 'drain', ('peer', 0xe0)] and not b.session._idle_unanswered


@pytest.mark.parametrize('state, expected', [('ISS', ['drain']), ('IDLE', ['drain', ('peer', 0xe0)])])
def test_answer_idle_answers_any_idle_but_waits_only_where_idle_holds(state, expected):
    b, calls = bare_bench(set(), keys_idle=False, state=state)
    b.answer_idle()
    assert calls == expected and b.session.state.value == state


@pytest.mark.parametrize('keys_idle, hears, message', [
    (False, True, 'native ISS keyed no IDLE to answer'),
    (True, False, 'native IDLE answer was not heard'),
])
def test_answer_idle_refuses_rather_than_measure_the_hold(keys_idle, hears, message):
    b, calls = bare_bench({'idle-held'}, keys_idle, hears)
    with pytest.raises(ValueError, match=message):
        b.answer_idle()
    assert b.at <= 48000*3 and ('peer', 0xe0) not in calls[:-1]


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
        fresh_host = case['entry'] in ('host-send', 'host-id', 'idle-resume', *support.IDLE_HELD)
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
    # The source fixture substitutes its audit, so inspect the selected shipped review.
    review = support.review()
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


@pytest.fixture
def releases(source, tmp_path, monkeypatch):
    root, review = source
    monkeypatch.undo()
    reviews = dict(schema=review['schema'], releases={
        tag: dict(commit=tag[1]*40, files=review['files'], references=review['references'], lines={})
        for tag in ('v1.0.0', 'v2.0.0')})
    (tmp_path/'reviews.json').write_text(json.dumps(reviews))
    monkeypatch.setattr(support, 'REVIEWS', tmp_path/'reviews.json')
    return root


@pytest.mark.parametrize('commit', ['1'*40, '2'*40])
def test_each_reviewed_release_accepts_its_source(releases, monkeypatch, commit):
    monkeypatch.setattr(support, 'pin', lambda kit: {'commit': commit})
    assert support.audit_complete(support.source_audit(releases))
    assert support.inventory(releases, 200)


def test_unreviewed_release_is_refused_by_name(releases, monkeypatch):
    monkeypatch.setattr(support, 'pin', lambda kit: {'commit': '3'*40})
    with pytest.raises(ValueError, match='no review for hfmodem commit 3{40}; reviewed releases: v1.0.0, v2.0.0'):
        support.source_audit(releases)


def test_reviewed_release_refuses_a_changed_file(releases, monkeypatch):
    monkeypatch.setattr(support, 'pin', lambda kit: {'commit': '1'*40})
    (releases/support.MODEM).write_text('accepted_total = confirmed_total = discarded_total = 1\n')
    assert not support.audit_complete(support.source_audit(releases))
    with pytest.raises(ValueError, match='inventory source differs: '+support.MODEM):
        support.inventory(releases, 200)


def test_v0102_review_is_selected_with_its_own_readers(monkeypatch):
    from ardop.besra_demand import RecordingTransport
    monkeypatch.setattr(support, 'pin', lambda kit: {'commit': V0102})
    review = support.review()
    assert review['commit'] == V0102 and support.reviewed_behaviour() == {'idle-held', 'nak-shift-only'}
    assert set(review['files']) == set(json.loads(support.REVIEWS.read_text())['releases']['v0.9.0']['files'])
    assert support.reader_lines() == {'tick': 792, '_send_data': 1154, '_retransmit': 1170}
    assert RecordingTransport(None).readers == support.reader_lines()
    row = basic_row()
    for line in (792, 1154, 1170):
        row['events'][1]['reader'] = f'session.py:{line}'
        assert trace_intervals(row)['maximum'] == 16
    for line in (576, 904, 920):
        row['events'][1]['reader'] = f'session.py:{line}'
        with pytest.raises(ValueError, match='unknown Besra reader'):
            trace_intervals(row)


@pytest.mark.parametrize('commit', ['eca35a122c0bd892538ca3823eeaa01f32f09e2c',
                                    '10daaba9c168132609891ecbb64feaaf3f682539'])
def test_unreviewed_hfmodem_releases_are_refused(monkeypatch, commit):
    monkeypatch.setattr(support, 'pin', lambda kit: {'commit': commit})
    with pytest.raises(ValueError, match=f'no review for hfmodem commit {commit}; '
                                         'reviewed releases: v0.9.0, v0.10.2, v0.10.3'):
        support.review()


def test_v0102_declares_idle_held_entries_in_its_own_lines(source, monkeypatch):
    root, _ = source
    modes = support.inventory(root, 500)
    old = support.declaration(modes)
    monkeypatch.setattr(support, 'pin', lambda kit: {'commit': V0102})
    new = support.declaration(modes)
    held = [c for c in new['cases'] if c['entry'] in support.IDLE_HELD]
    assert held and all(c['from_mode'] is None and c['window'] != 'final' for c in held)
    assert len(held) == 2*len([c for c in new['cases'] if c['entry'] == 'idle-resume'])
    assert [c for c in new['cases'] if c['entry'] not in support.IDLE_HELD] == old['cases']
    claims = {u['entry']: u['source'] for u in new['unreachable'] if 'entry' in u}
    assert 'idle-ack' not in claims and 'idle-ack' in {u['entry'] for u in old['unreachable'] if 'entry' in u}
    assert claims == {'ack-down': support.SESSION+':996-1009,1252-1279',
                      'nak-up': support.SESSION+':998-1009,1234-1247',
                      'connect-break': support.SESSION+':981-993',
                      'tx-complete-read': support.SESSION+':789-793,1154,1170'}
    assert {u['source'] for u in new['unreachable'] if 'case' in u} == {
        support.SESSION+':'+lines for lines in ('516-534,981-990,1175-1181', '1197-1229', '1234-1247',
                                                '1203-1214', '1218-1225', '1205-1219,1264-1279')}
    assert {b['topic']: b['source'] for b in new['behaviour']} == {
        'nak': support.SESSION+':998-1009', 'idle': support.SESSION+':641-649,806-817,1087-1090'}


def test_v0103_declares_what_v0102_does_in_its_own_lines(source, monkeypatch):
    from ardop.besra_demand import RecordingTransport
    root, _ = source
    modes = support.inventory(root, 500)
    matrices = {}
    for commit in (V0102, V0103):
        monkeypatch.setattr(support, 'pin', lambda kit: {'commit': commit})
        matrices[commit] = support.declaration(modes)
    assert support.reviewed_behaviour() == {'idle-held', 'nak-shift-only'}
    assert support.reader_lines() == {'tick': 785, '_send_data': 1153, '_retransmit': 1169}
    assert RecordingTransport(None).readers == support.reader_lines()
    old, new = matrices[V0102], matrices[V0103]
    assert new['cases'] == old['cases']
    strip = lambda items: [{k: v for k, v in i.items() if k != 'source'} for i in items]
    assert strip(new['unreachable']) == strip(old['unreachable']) and strip(new['behaviour']) == strip(old['behaviour'])
    claims = {u['entry']: u['source'] for u in new['unreachable'] if 'entry' in u}
    assert claims == {'ack-down': support.SESSION+':995-1008,1251-1278',
                      'nak-up': support.SESSION+':997-1008,1233-1246',
                      'connect-break': support.SESSION+':980-992',
                      'tx-complete-read': support.SESSION+':782-786,1153,1169'}
    assert {u['source'] for u in new['unreachable'] if 'case' in u} == {
        support.SESSION+':'+lines for lines in ('509-527,980-989,1174-1180', '1196-1228', '1233-1246',
                                                '1202-1213', '1217-1224', '1204-1218,1263-1278')}
    assert {b['topic']: b['source'] for b in new['behaviour']} == {
        'nak': support.SESSION+':997-1008', 'idle': support.SESSION+':634-642,799-810,1086-1089'}


def test_v090_declares_no_idle_held_cases(source):
    root, _ = source
    matrix = support.declaration(support.inventory(root, 500))
    assert support.reviewed_behaviour() == set()
    assert not [c for c in matrix['cases'] if c['entry'] in support.IDLE_HELD]
    assert any(u.get('entry') == 'idle-ack' for u in matrix['unreachable'])
    assert matrix['behaviour'] == [dict(topic='nak', reason='every NAK resends at once at the rung then in force',
                                        source=support.SESSION+':758-766')]


def test_releases_differ_only_where_idle_holds(source, monkeypatch):
    root, _ = source
    modes = support.inventory(root, 500)
    claims = {}
    for commit in (V090, V0102):
        monkeypatch.setattr(support, 'pin', lambda kit: {'commit': commit})
        matrix = support.declaration(modes)
        claims[commit] = ({u['entry'] for u in matrix['unreachable'] if 'entry' in u},
                          {u['reason'] for u in matrix['unreachable'] if 'case' in u},
                          {b['topic'] for b in matrix['behaviour']})
    (old_entries, old_reasons, old_topics), (new_entries, new_reasons, new_topics) = claims[V090], claims[V0102]
    # idle-ack is a case where IDLE holds bytes, so its unreachable claim becomes the idle behaviour.
    assert old_entries - new_entries == {'idle-ack'} and new_entries <= old_entries
    assert old_reasons == new_reasons
    assert new_topics - old_topics == {'idle'} and old_topics == {'nak'}


def test_shipped_citations_resolve_in_every_release(source, monkeypatch):
    import re
    root, _ = source
    reviews = json.loads(support.REVIEWS.read_text())['releases']
    readers = {}
    for tag, release in reviews.items():
        monkeypatch.setattr(support, 'pin', lambda kit: {'commit': release['commit']})
        # Mapping raises on any cited line the release's review does not map.
        matrices = [support.declaration(support.inventory(root, bw)) for bw in (200, 500, 1000, 2000)]
        sources = {u['source'] for m in matrices for u in m['unreachable'] + m['behaviour']}
        assert sources
        for s in sources:
            for start, end in re.findall(r'(\d+)-(\d+)', s):
                assert int(start) < int(end), (tag, s)
        lines = release['lines']
        # Readers are audit references, so their text is pinned by hash in each release.
        hashes = {r['line']: r['sha256'] for r in release['references'] if r['file'] == support.SESSION}
        readers[tag] = [hashes[lines[str(n)]] for n in (576, 904, 920)]
    assert len({tuple(r) for r in readers.values()}) == 1


def test_every_release_maps_the_same_v090_keys_in_order():
    reviews = json.loads(support.REVIEWS.read_text())['releases']
    keys = reviews['v0.9.0']['lines']
    assert all(int(k) == v for k, v in keys.items())
    for tag, release in reviews.items():
        lines = release['lines']
        # A key in another numbering would be missing from v0.9.0 or break the order of the remap.
        assert set(lines) == set(keys), tag
        mapped = [lines[k] for k in sorted(lines, key=int)]
        assert mapped == sorted(set(mapped)), tag


def test_review_difference_reaches_the_demand_summary(source, tmp_path, monkeypatch, capsys):
    import subprocess
    import ardop.round_demand as demand
    import ardop.besra_demand_capture as coordinator
    root, _ = source
    header, rows = synthetic_capture(source, 500)
    target = next(r for r in rows if r['case']['entry'] == 'retry-nak')
    target['observed_differences'] = ['same-rung NAK resent only by the repeat timer']
    by_case = {json.dumps(r['case'], sort_keys=True): r for r in rows}
    def execute(argv, *, stdout, stderr, cwd):
        for case in json.loads(Path(argv[-1]).read_text())['cases']:
            row = by_case[json.dumps(case, sort_keys=True)]
            stdout.write(json.dumps([row, {k: row[k] for k in ('pcm_hash', 'state_hash', 'tx_count')}, row])+'\n')
        return subprocess.CompletedProcess(argv, 0)
    monkeypatch.setattr(coordinator.subprocess, 'run', execute)
    monkeypatch.setattr('sweep_backends.resolve', lambda *args: dict(status='ready', source_receipt=dict(source_copy=str(root))))
    monkeypatch.setattr(demand, 'build_probe', lambda *args: (['fixture'], {}))
    monkeypatch.setattr(demand, 'identity', lambda descriptor, setting, kit: dict(kit=kit))
    assert demand.main(['--protocol', 'ardop1', '--kit', 'besra', '--bandwidth', '500', '--out', str(tmp_path/'out')]) == 2
    summary, listed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert summary['coverage'] == 'differs-from-review' and summary['reason_code'] == 'native-differs-from-review'
    assert listed == dict(kit='besra', setting_hz=500, status='differs-from-review', case=target['case'],
                          differences=['same-rung NAK resent only by the repeat timer'])
    saved = json.loads((tmp_path/'out/ardop1-besra-500/round-demand.json').read_text())
    assert saved['review_differences'] == [{k: v for k, v in listed.items() if k not in ('kit', 'setting_hz')}]


def test_shipped_reviews_name_their_commits_and_every_citation():
    reviews = json.loads(support.REVIEWS.read_text())
    commits = [release['commit'] for release in reviews['releases'].values()]
    assert len(set(commits)) == len(commits)
    for release in reviews['releases'].values():
        assert len(release['commit']) == 40 and set(release['files']) >= {support.SESSION, support.MODEM}
        assert set(release['lines']) >= {'576', '904', '920'}


@pytest.fixture
def fake_bench(monkeypatch):
    import sys
    from types import SimpleNamespace
    from ardop import besra_demand as demand
    calls = []
    class FakeBench:
        def __init__(self, *args):
            self.session = SimpleNamespace(_sub=SimpleNamespace(name='ISS_CONACK'), _last_data_type=0x49,
                                           _rungs_worked=set(), _next_chirp=2.0,
                                           state=SimpleNamespace(value='IDLE'))
            self.station = SimpleNamespace(modem=SimpleNamespace(connected=True))
            self.differences = calls
        def peer_frame(self, ft, payload=b''): calls.append(('peer', ft))
        def answer_idle(self): calls.append('answer')
        def fill_setup(self): calls.append('fill')
        def same_rung_nak(self): calls.append('completed-retry')
        def wait_until(self, seconds): calls.append('wait')
        def drain(self): calls.append('drain')
        def open(self, case):
            calls.append('open')
            self.session._last_data_type = -1
        def finish(self): return calls
    monkeypatch.setattr(demand, 'Bench', FakeBench)
    monkeypatch.setitem(sys.modules, 'hfmodem.besra.arq.session',
                        SimpleNamespace(CONACK={200: 0x39}, _DATA_LADDER={200: [(0x48, 82)]}))
    return lambda entry, from_mode: demand.run_declared(
        'unused', 200, dict(entry=entry, mode='0x48', from_mode=from_mode, bound=16, pattern=0), 480, True)


@pytest.mark.parametrize('entry', ['ack-after-retry', 'retry-nak'])
def test_retry_completes_on_correct_side_of_measurement(fake_bench, entry):
    expected = ['completed-retry', 'open', ('peer', 0xe0)] if entry == 'ack-after-retry' else ['open', 'completed-retry']
    assert fake_bench(entry, '0x49') == [('peer', 0x39), ('peer', 0xff), 'answer', 'fill', *expected]


@pytest.mark.parametrize('entry, expected', [
    ('idle-resume', ['answer', 'open']),
    ('idle-ack', ['open', ('peer', 0xe0)]),
    ('idle-timer', ['open', 'wait']),
])
def test_idle_entries_trigger_after_the_queue_is_held(fake_bench, entry, expected):
    assert fake_bench(entry, None) == [('peer', 0x39), ('peer', 0xff), 'answer', 'wait', 'drain', *expected]


@pytest.mark.parametrize('entry', support.IDLE_HELD)
def test_idle_held_entry_records_an_inline_send(fake_bench, monkeypatch, entry):
    from ardop import besra_demand as demand
    opened = demand.Bench.open
    def sent(self, case):
        opened(self, case)
        self.session._last_data_type = 0x48
    monkeypatch.setattr(demand.Bench, 'open', sent)
    assert fake_bench(entry, None)[-2:] == [
        'open', 'queue not held after an unanswered IDLE: state IDLE, data frame outstanding']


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


@pytest.mark.parametrize('differences', [[], ['same-rung NAK resent at once']])
def test_finish_reports_observed_differences(monkeypatch, differences):
    import hashlib
    from types import SimpleNamespace
    from ardop import besra_demand as demand
    monkeypatch.setattr(demand, 'native_fingerprint', lambda station: 'state')
    monkeypatch.setattr('ardop.besra_demand_trace.trace_intervals', lambda row: None)
    b = demand.Bench.__new__(demand.Bench)
    b.drain = b.step = lambda **kw: None
    b.events = [dict(event='HOST', usable=True)]
    b.pcm = b.pulled = hashlib.sha256()
    b.station = SimpleNamespace(flow=lambda: dict(native_free=1))
    b.session = SimpleNamespace(_in_process=0, host_buffer_limit=65536, state=SimpleNamespace(value='ISS'))
    b.tx_count = b.maximum = b.reads = 0
    b.recording, b.initial, b.case, b.bound = True, {}, dict(mode='0x48'), 1
    b.ledger = SimpleNamespace(ranges=[])
    b.differences = list(differences)
    result = b.finish()
    assert result.get('observed_differences') == (differences or None)
