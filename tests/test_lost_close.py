# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""A blackout over the closer's peer's confirmation exercises the lost-close path."""
from types import SimpleNamespace

import numpy as np
import pytest

from interop_channel import Channel, spec_from_dict
from interop_sweep import expand
import sweep_runner as runner
from sweep_checks import plan

RATE = 48000


def s(seconds):
    return round(seconds*RATE)


def k(a, b):
    return (s(a), s(b))


# A clean contact: B calls and closes at 33.39 s, A confirms 34.642-34.914 s and ends at 34.91 s.
CLOSE = s(33.39)
CLEAN = dict(A=[k(34.642, 34.914)], B=[k(34.02, 34.292)])
LOST = dict(A=CLEAN['A'], B=CLEAN['B']+[k(36.76, 37.032), k(39.50, 39.842), k(42.39, 44.183)])
ENDS = dict(A=s(34.91), B=s(54.17))
# Blackouts as the TX samples whose main path they cover.
MASK = {'A->B': [k(34.6, 34.95)], 'B->A': []}
NONE = {'A->B': [], 'B->A': []}


def close(keyings, blackouts=MASK, ends=ENDS, closer='B', confirmation=None):
    return runner.lost_close(keyings, blackouts, closer, CLOSE, ends, confirmation)


def test_masked_confirmation_records_each_side():
    found = close(LOST)
    assert found['status'] == 'confirmation-lost'
    assert (found['confirmer'], found['waiting'], found['closer']) == ('A', 'B', 'B')
    assert found['confirmation'] == list(CLEAN['A'][0])
    assert [r[0] for r in found['reclose_keyings']] == [s(36.76), s(39.50), s(42.39)]
    assert found['answer_keyings'] == []
    assert found['session_end'] == ENDS and found['end_gap_samples'] == s(54.17)-s(34.91)
    assert found['orderly'] == dict(A=True, B=False)


def test_heard_or_unmasked_close_is_not_a_lost_confirmation():
    assert close(CLEAN, NONE, dict(A=s(34.91), B=s(34.99))) is None
    # A mask before the close is the data path's business.
    assert close(CLEAN, {'A->B': [(0, s(30))], 'B->A': []}, dict(A=s(34.91), B=s(34.99))) is None


def test_only_the_last_keying_before_session_end_is_a_confirmation():
    keyings = dict(A=CLEAN['A']+[k(35.2, 35.4)], B=CLEAN['B'])
    assert close(keyings, ends=dict(A=s(35.4), B=s(35.5))) is None


def test_waiting_side_that_already_ended_or_heard_lost_nothing():
    assert close(CLEAN, ends=dict(A=s(34.91), B=s(34.6))) is None
    twice = dict(A=[k(34.2, 34.4), k(34.642, 34.914)], B=CLEAN['B'])
    assert close(twice, ends=dict(A=s(34.91), B=s(35.0))) is None


def test_partly_masked_close_keying_is_unidentified():
    found = close(LOST, {'A->B': [k(34.7, 34.95)], 'B->A': []})
    assert found == dict(status='unidentified', reason='keying partly masked')


def test_peer_keying_heard_before_the_closer_keyed_again_does_not_count():
    keyings = dict(A=[k(34.4, 34.5)]+CLEAN['A'], B=CLEAN['B']+[k(34.52, 34.6)]+LOST['B'][1:])
    assert close(keyings)['status'] == 'confirmation-lost'


def test_closer_is_never_its_own_confirmer():
    request = dict(A=[], B=CLEAN['B']+[k(36.76, 37.032)])
    everything = {'A->B': [], 'B->A': [(s(33), s(40))]}
    found = close(request, everything, dict(A=None, B=s(54.17)))
    assert found == dict(status='request-lost', closer='B', close_sample=CLOSE,
                         request_keyings=[list(r) for r in request['B']], session_end=dict(A=None, B=s(54.17)))
    first = {'A->B': [], 'B->A': [(s(33), s(35))]}
    assert close(request, first, dict(A=None, B=s(54.17))) == dict(
        status='unidentified', reason='A never keys after the close command')
    assert close(LOST, {'A->B': [], 'B->A': [(s(36), s(40))]}) is None


def test_confirmer_that_never_heard_the_request_is_not_orderly():
    blackouts = dict(MASK, **{'B->A': [k(34.0, 34.3)]})
    assert close(LOST, blackouts)['orderly'] == dict(A=False, B=False)


def test_reclose_counts_stop_at_the_waiting_side_end():
    keyings = dict(A=LOST['A'], B=LOST['B']+[k(55, 55.2)])
    assert len(close(keyings)['reclose_keyings']) == 3


@pytest.mark.parametrize('answer, blackouts, answered, orderly', [
    (k(37.3, 37.572), MASK, True, True),
    # The answer is itself masked.
    (k(37.3, 37.572), dict(MASK, **{'A->B': MASK['A->B']+[k(37.2, 37.7)]}), True, False),
    # A keying inside the first re-close is no answer to it.
    (k(36.9, 37.1), MASK, False, True),
])
def test_answered_reclose(answer, blackouts, answered, orderly):
    keyings = dict(A=CLEAN['A']+[answer], B=LOST['B'][:2])
    found = close(keyings, blackouts, dict(A=s(34.91), B=s(37.6)))
    assert found['answer_keyings'] == ([list(answer)] if answered else [])
    assert found['orderly'] == dict(A=True, B=orderly)


def test_waiting_side_needs_an_answer_after_its_last_keying():
    keyings = dict(A=CLEAN['A']+[k(37.3, 37.572)], B=LOST['B'])
    assert close(keyings)['orderly'] == dict(A=True, B=False)


@pytest.mark.parametrize('keyings, blackouts, ends, reason', [
    (dict(A=[k(30, 35)], B=CLEAN['B']), {'A->B': [k(29, 36)], 'B->A': []}, dict(A=s(35), B=s(35)),
     'A keys across the close command'),
    (LOST, MASK, dict(A=None, B=s(54.17)), 'A reported no session end'),
    (LOST, MASK, dict(A=s(34.5), B=s(54.17)), 'A keys after its session end'),
])
def test_unidentifiable_close_shape_says_why(keyings, blackouts, ends, reason):
    assert close(keyings, blackouts, ends) == dict(status='unidentified', reason=reason)


def test_main_path_delay_and_bus_timeline():
    channel = Channel(spec_from_dict(expand(plan())['cells'][0]['channel'] | dict(model='awgn/1')))
    assert runner.channel_delay(channel) == 2400
    clocked = SimpleNamespace(path=dict(delay_samples=100), clock_enabled=True,
                              tx_clock=SimpleNamespace(time=lambda i: i/(RATE*(1+1e-4))))
    assert runner.channel_delay(clocked) == 2400+100+66
    assert runner.to_bus(clocked, (48000, 96000)) == [round(48000/1.0001), round(96000/1.0001)]
    assert runner.to_bus(channel, (48000, 96000)) == [48000, 96000]


@pytest.mark.parametrize('status, expected', [
    ('orderly', 'one-sided'), ('goodbye_acked', 'one-sided'), ('close-unconfirmed', 'close-unconfirmed')])
def test_one_sided_close_overrides_any_orderly_report(status, expected):
    found = close(LOST)
    assert runner.close_status(status, found) == expected
    assert runner.close_status(status, None) == status
    assert runner.close_status(status, dict(found, orderly=dict(A=True, B=True))) == status


def contact(monkeypatch, tmp_path, ab=(), ba=()):
    """B closes; A keys one 10 ms confirmation and ends; B ends once it hears that, else re-closes three times."""
    peers, closes = {}, []
    tone = lambda at, count: .1*np.sin(2*np.pi*1500*np.arange(at, at+count)/RATE)

    class Endpoint:
        def __init__(self, descriptor, cell, side, root, emit):
            self.process = SimpleNamespace(returncode=0)
            self.cleanup_result, self.cleanup_status = dict(error=None, live_processes=0), 'ok'
            self.side, self.got = side, bytearray()
            self.connected_sample = self.disconnected_sample = self.first_delivery_sample = self.terminal_type = None
            self.next_event, self.keys, self.events, self.heard, self.since = None, [], [], 0., None
            peers[side] = self

        def plan(self, keys, events):
            self.keys += keys
            self.events = sorted(self.events+events)
            self.next_event = self.events[0][0]

        def command(self, command, at):
            if command == 'CONNECT':
                for peer in peers.values(): peer.connected_sample = at
            elif command.startswith('SEND '):
                peers['B' if self.side == 'A' else 'A'].got.extend(bytes.fromhex(command[5:]))
            elif command == 'DISCONNECT':
                closes.append(at)
                self.plan([(at, at+2400)], [(at+14400, 'decide')])
                peers['A'].plan([(at+4800, at+5280)], [(at+5280, 'end')])
                self.since = at+4800

        def stage(self, stage, at, samples=None):
            if stage == 'RX' and self.since is not None and at > self.since:
                self.heard = max(self.heard, float(np.abs(samples).max(initial=0)))
            if stage != 'TIMERS' or self.next_event != at:
                return
            _, what = self.events.pop(0)
            if what == 'end' or self.heard > 1e-3:
                self.disconnected_sample = at
            else:
                self.plan([(at+n*24000, at+n*24000+2400) for n in (1, 2, 3)], [(at+105600, 'end')])
            self.next_event = self.events[0][0] if self.events else None

        def barrier(self, at): pass

        def bind_sample_clock(self, law): pass

        def pull_tx(self, count, at):
            x = np.zeros(count)
            for a, b in self.keys:
                lo, hi = max(a-at, 0), min(b-at, count)
                if hi > lo:
                    x[lo:hi] = tone(at+lo, hi-lo)
            return x

        def close(self): pass

    monkeypatch.setattr(runner, 'ProcessEndpoint', Endpoint)
    monkeypatch.setattr(runner, 'revalidate', lambda cell: None)
    cell = expand(plan(callers=['B']))['cells'][0]
    cell['protocol'] = 'vara'
    cell['channel'].update(model='awgn/1', blackouts=[list(w) for w in ab])
    cell['reverse_channel'] = dict(cell['channel'], blackouts=[list(w) for w in ba])
    for endpoint in cell['resolved']['endpoints']:
        endpoint['worker']['clock_contract'] = 'staged-sample/1'
    tmp_path.mkdir()
    return runner.execute(cell, tmp_path, 'test'), closes[0]


def test_masked_close_confirmation_is_exercised_not_unexercised(monkeypatch, tmp_path):
    control, close = contact(monkeypatch, tmp_path/'control')
    assert control['protocol_outcome'] == 'delivery' and control['close_status'] == 'orderly'
    assert 'lost_close' not in control
    # The mask starts after the 10 ms keying leaves A, 100 samples before its output peak reaches B.
    mask = [(close+7100, close+11000)]
    reclose = [(close+40000, close+44000)]
    row, again = contact(monkeypatch, tmp_path/'masked', mask, reclose)
    assert again == close
    assert row['coverage'] == 'exercised'
    assert row['protocol_outcome'] == 'delivery'
    assert row['close_status'] == 'one-sided'
    found = row['lost_close']
    assert (found['status'], found['confirmer'], found['waiting'], found['closer']) == ('confirmation-lost', 'A', 'B', 'B')
    assert found['confirmation'] == [close+4800, close+5280]
    assert [r[0]-close for r in found['reclose_keyings']] == [38400, 62400, 86400]
    assert found['answer_keyings'] == []
    assert found['session_end'] == dict(A=close+5280, B=close+120000)
    assert found['end_gap_samples'] == 114720
    assert found['orderly'] == dict(A=True, B=False)
    assert [e['masked_close'] for e in row['blackout_recovery']['A->B']] == ['confirmation']
    assert [e['masked_close'] for e in row['blackout_recovery']['B->A']] == ['reclose']


def test_an_idle_mask_beside_a_lost_confirmation_is_still_unexercised(monkeypatch, tmp_path):
    _, close = contact(monkeypatch, tmp_path/'control')
    row, _ = contact(monkeypatch, tmp_path/'masked', [(100, 200), (close+7100, close+11000)])
    assert row['lost_close']['status'] == 'confirmation-lost'
    assert 'masked_close' not in row['blackout_recovery']['A->B'][0]
    assert row['coverage'] == 'unexercised'


@pytest.mark.parametrize('mask, partly', [
    # 200 samples after the confirmation's main path has passed B.
    ((7880, 11000), False),
    # Ending 100 samples before it arrives.
    ((5000, 7100), False),
    ((7400, 11000), True),
])
def test_mask_beside_a_heard_confirmation_blames_no_one(monkeypatch, tmp_path, mask, partly):
    _, close = contact(monkeypatch, tmp_path/'control')
    row, _ = contact(monkeypatch, tmp_path/'masked', [(close+mask[0], close+mask[1])])
    assert row.get('lost_close') == (dict(status='unidentified', reason='keying partly masked') if partly else None)
    assert row['close_status'] == 'orderly'
    assert row['coverage'] == 'unexercised'


def test_partly_masked_closer_keying_is_unidentified_too():
    blackouts = dict(MASK, **{'B->A': [k(36.9, 37.5)]})
    assert close(LOST, blackouts) == dict(status='unidentified', reason='keying partly masked')


def test_to_bus_reads_the_transmitting_station_clock():
    channel = SimpleNamespace(clock_enabled=True, tx_clock=SimpleNamespace(time=lambda i: i/(RATE*(1+1e-4))),
                              rx_clock=SimpleNamespace(time=lambda i: i/(RATE*(1-2e-4))))
    assert runner.to_bus(channel, (480000,)) == [round(480000/1.0001)]


def test_each_station_keys_on_its_own_clock():
    from interop_channel import Spans
    fast = SimpleNamespace(clock_enabled=True, tx_clock=SimpleNamespace(time=lambda i: i/(RATE*(1+1e-4))))
    slow = SimpleNamespace(clock_enabled=True, tx_clock=SimpleNamespace(time=lambda i: i/(RATE*(1-1e-4))))
    keyings = {s: Spans() for s in 'AB'}
    for spans in keyings.values():
        spans.add(np.r_[np.zeros(480000), np.ones(480)], 0)
    found = runner.bus_keyings(SimpleNamespace(ab=fast, ba=slow), keyings, dict(A=480480, B=480480))
    assert found == dict(A=[[round(480000/1.0001), round(480480/1.0001)]], B=[[round(480000/.9999), round(480480/.9999)]])


def test_aimed_confirmation_must_be_masked():
    assert runner.lost_close(LOST, NONE, 'B', CLOSE, ENDS, confirmation=list(CLEAN['A'][0])) is None


def test_peer_keying_again_unprompted_is_unidentified():
    # A stray frame takes the blank; the real confirmation follows unasked and B hears it.
    keyings = dict(A=CLEAN['A']+[k(35.2, 35.5)], B=CLEAN['B'])
    found = close(keyings, ends=dict(A=s(35.5), B=s(35.7)), confirmation=list(CLEAN['A'][0]))
    assert found == dict(status='unidentified', reason='peer keyed again unprompted')


def test_report_keeps_close_events_apart():
    import interop_report as report
    assert 'close_event' in report.OBSERVATION and 'close_event' in report.CONDITION
    cell = dict(channel=dict(model='awgn/1', snr_db=10.))
    assert report.summary_cell(dict(condition=cell, snr_db=10.)) is not None
    assert report.summary_cell(dict(condition=dict(cell, close_event=dict(kind='drop-confirmation/1')), snr_db=10.)) is None


def blank(closer_keys, peer_keys, close_at, total=9600):
    """Feed 480-sample TX chunks through a drop-confirmation event; return what entered the channel per side."""
    plain = SimpleNamespace(clock_enabled=False)
    event = runner.DropConfirmation(SimpleNamespace(ab=plain, ba=plain))
    tx = {s: np.zeros(total) for s in 'AB'}
    for side, keys in (('B', closer_keys), ('A', peer_keys)):
        for a, b in keys:
            tx[side][a:b] = 1.
    sent = {s: [] for s in 'AB'}
    for at in range(0, total, 480):
        if at == close_at:
            event.close('B', at)
        out = event(at, [tx['A'][at:at+480], tx['B'][at:at+480]])
        for side, x in zip('AB', out):
            sent[side].append(np.asarray(x))
    return event, tx, {s: np.concatenate(v) for s, v in sent.items()}


def test_source_blank_zeroes_the_whole_keying_from_its_first_sample():
    event, tx, sent = blank([(1000, 1500)], [(2900, 4000)], 960)
    assert (event.armed, event.start, event.end) == (1980, 2900, 4480)
    assert not sent['A'][2900:4480].any()
    assert np.array_equal(sent['A'][:2900], tx['A'][:2900]) and np.array_equal(sent['B'], tx['B'])


def test_source_blank_waits_for_a_peer_keying_after_the_closer_ptt_off():
    # A's frame starts in the chunk where B's close keying ends, but before that PTT off.
    event, _, sent = blank([(1000, 1500)], [(1930, 1935), (3000, 3500)], 960)
    assert event.start == 3000 and sent['A'][1930:1935].all()


def test_source_blank_arms_on_the_close_keying_not_one_open_across_the_command():
    event, _, sent = blank([(0, 1000), (2400, 3000)], [(1600, 1800), (4000, 4500)], 480)
    assert (event.armed, event.start) == (3480, 4000) and sent['A'][1600:1800].all()


def test_unprompted_keying_after_the_closer_left_is_no_stray():
    keyings = dict(A=CLEAN['A']+[k(55, 55.2)], B=CLEAN['B'])
    assert close(keyings)['status'] == 'confirmation-lost'


def test_alternating_keyings_name_only_the_reply_after_the_close():
    found = runner.lost_close(LOST, MASK, 'B', CLOSE, ENDS, alternating=True)
    assert found['status'] == 'reply-after-close-lost' and found['orderly'] == dict(A=True, B=False)
    assert runner.close_status('goodbye_acked', found) == 'one-sided'


def fixture_endpoint():
    return {'status': 'ready', 'reason': None, 'surface': 'signal-fixture', 'bandwidths_hz': [500],
            'source_receipt': {'generator': 'fixture'}, 'receipt_path': None,
            'calibration': {'policy': 'fixed-fixture-rms-012/1', 'native_rms': 0.12, 'gain': 1, 'active_mask': 'keyed'},
            'worker': {'kind': 'fixture', 'clock_contract': 'staged-sample/1', 'station_clock_contract': 'station-clock/1'}}


def aimed_plan(monkeypatch, caller, sweep='hfinterop.sweep/1', **condition):
    import sweep_backends
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, station, surface, receipt=None: fixture_endpoint())
    return expand(plan(schema=sweep, protocol='vara', stations=['kea', 'tui'], pairs=[['kea', 'tui']], callers=[caller],
                       channel=dict(conditions=[dict(dict(model='awgn/1', noise_enabled=False), **condition)])))


def test_close_event_is_declared_in_the_plan_and_refused_without_a_close(monkeypatch):
    cell, = aimed_plan(monkeypatch, 'A', close_event='drop-confirmation')['cells']
    plain, = aimed_plan(monkeypatch, 'A')['cells']
    assert cell['close_event'] == dict(kind='drop-confirmation/1') and 'close_event' not in plain
    assert cell['cell_id'] != plain['cell_id'] and cell['channel'] == plain['channel']
    with pytest.raises(ValueError, match='close events need a sweep contact with a close'):
        expand(plan(channel=dict(conditions=[dict(model='awgn/1', noise_enabled=False, close_event='drop-confirmation')])))
    with pytest.raises(ValueError, match='close_event is drop-confirmation'):
        aimed_plan(monkeypatch, 'A', close_event='drop-request')


CONFIRM = 2880


def aimed_contact(monkeypatch, tmp_path, caller, stays, event=True, ack=False, sweep='hfinterop.sweep/1', **condition):
    """The closer re-closes until it hears an answer; the peer confirms for 60 ms, then leaves or stays and answers.

    With ack, the peer is still sending a short frame when the close command arrives."""
    peers, closes = {}, []
    tone = lambda at, count: .1*np.sin(2*np.pi*1500*np.arange(at, at+count)/RATE)

    class Endpoint:
        def __init__(self, descriptor, cell, side, root, emit):
            self.process = SimpleNamespace(returncode=0)
            self.cleanup_result, self.cleanup_status = dict(error=None, live_processes=0), 'ok'
            self.side, self.got = side, bytearray()
            self.connected_sample = self.disconnected_sample = self.first_delivery_sample = self.terminal_type = None
            self.next_event, self.keys, self.events, self.loud = None, [], [], []
            peers[side] = self

        def plan(self, keys, events):
            self.keys += keys
            self.events = sorted(events)
            self.next_event = self.events[0][0] if events else None

        def heard(self, since):
            # 5 ms of the 1500 Hz tone is a keying.
            return sum(n for at, n in self.loud if at > since) >= 240

        def command(self, command, at):
            if command == 'CONNECT':
                for peer in peers.values(): peer.connected_sample = at
            elif command.startswith('SEND '):
                peers['B' if self.side == 'A' else 'A'].got.extend(bytes.fromhex(command[5:]))
            elif command == 'DISCONNECT':
                closes.append(at)
                peer = peers['B' if self.side == 'A' else 'A']
                lead = 960 if ack else 0
                self.plan([(at+lead, at+lead+2400)], [(at+14400, 'decide', at+4800)])
                frames = [(at, at+480)] if ack else []
                if stays is None:
                    peer.plan(frames, [(at+5280, 'end', None)])
                else:
                    peer.plan(frames+[(at+4800, at+4800+CONFIRM)],
                              [(at+n*24000+19200, 'listen', at+n*24000+12000) for n in (1, 2, 3)]
                              if stays else [(at+4800+CONFIRM, 'end', None)])

        def stage(self, stage, at, samples=None):
            if stage == 'RX' and len(samples):
                t = np.arange(at-len(samples), at)/RATE
                level = 2*abs(np.dot(samples, np.exp(-2j*np.pi*1500*t)))/len(samples)
                self.loud.append((at, len(samples) if level > .02 else 0))
            if stage != 'TIMERS' or self.next_event != at:
                return
            _, what, since = self.events.pop(0)
            if what in ('decide', 'check') and self.heard(since) or what == 'end':
                self.disconnected_sample, self.events = at, []
            elif what == 'decide':
                self.plan([(at+n*24000, at+n*24000+2400) for n in (1, 2, 3)],
                          [(at+n*24000+12000, 'check', at+n*24000) for n in (1, 2, 3)]+[(at+105600, 'end', None)])
                return
            elif what == 'listen' and self.heard(since):
                self.plan([(at, at+480)], [(at+480, 'end', None)])
                return
            elif what == 'listen' and not self.events:
                self.disconnected_sample = at
            self.next_event = self.events[0][0] if self.events else None

        def barrier(self, at): pass

        def bind_sample_clock(self, law): pass

        def pull_tx(self, count, at):
            x = np.zeros(count)
            for a, b in self.keys:
                lo, hi = max(a-at, 0), min(b-at, count)
                if hi > lo:
                    x[lo:hi] = tone(at+lo, hi-lo)
            return x

        def close(self): pass

    cell, = aimed_plan(monkeypatch, caller, sweep, **(dict(close_event='drop-confirmation') if event else {}), **condition)['cells']
    monkeypatch.setattr(runner, 'ProcessEndpoint', Endpoint)
    monkeypatch.setattr(runner, 'revalidate', lambda cell: None)
    tmp_path.mkdir()
    return runner.execute(cell, tmp_path, 'test'), closes[0]


FADING = dict(model='watterson-moderate/1', noise_enabled=True, snr_db=20)
ECHO = dict(schema='hfinterop.channel/2', model='awgn/1', noise_enabled=True, snr_db=20, path_profile='short+long/1',
            delay_seconds=.003, echo_excess_seconds=.06)


@pytest.mark.parametrize('caller, stays, ack, sweep, condition', [
    ('A', True, False, 'hfinterop.sweep/1', {}),
    ('B', True, False, 'hfinterop.sweep/1', {}),
    ('A', False, False, 'hfinterop.sweep/1', {}),
    ('B', False, False, 'hfinterop.sweep/1', {}),
    ('B', False, True, 'hfinterop.sweep/1', {}),
    ('A', False, False, 'hfinterop.sweep/1', FADING),
    ('B', True, False, 'hfinterop.sweep/2', ECHO),
    ('A', False, False, 'hfinterop.sweep/2', ECHO),
])
def test_aimed_close_event_exercises_the_lost_confirmation(monkeypatch, tmp_path, caller, stays, ack, sweep, condition):
    peer = 'B' if caller == 'A' else 'A'
    control, close = aimed_contact(monkeypatch, tmp_path/'control', caller, stays, False, ack, sweep, **condition)
    assert control['close_status'] == 'orderly' and 'lost_close' not in control and 'close_event' not in control
    row, again = aimed_contact(monkeypatch, tmp_path/'aimed', caller, stays, True, ack, sweep, **condition)
    assert again == close
    event = row['close_event']
    lead = 960 if ack else 0
    # The closer's request goes PTT off after a 480-sample hang; the peer then keys 4800 samples after the close.
    assert (event['closer'], event['armed_sample']) == (caller, close+lead+2880)
    assert event['blanked_tx'] == event['blanked_bus'] == [close+4800, close+4800+CONFIRM+480]
    assert row['channels'][peer+'->'+caller]['source_blank']['bus_samples'] == event['blanked_bus']
    found = row['lost_close']
    assert (found['status'], found['confirmer'], found['closer']) == ('confirmation-lost', peer, caller)
    assert found['confirmation'] == [close+4800, close+4800+CONFIRM]
    assert row['coverage'] == 'exercised' and row['protocol_outcome'] == 'delivery'
    if stays:
        assert [r[0]-close for r in found['reclose_keyings']] == [38400]
        assert [r[0]-close for r in found['answer_keyings']] == [43200]
        assert found['orderly'] == {caller: True, peer: True}
        assert row['close_status'] == 'orderly'
    else:
        assert [r[0]-close for r in found['reclose_keyings']] == [38400, 62400, 86400]
        assert found['answer_keyings'] == []
        assert found['orderly'] == {caller: False, peer: True}
        assert found['end_gap_samples'] == 120000-4800-CONFIRM
        assert row['close_status'] == 'one-sided'


def test_aimed_close_event_with_no_confirmation_is_unexercised(monkeypatch, tmp_path):
    row, close = aimed_contact(monkeypatch, tmp_path/'silent', 'A', None)
    assert row['close_event']['armed_sample'] == close+2880
    assert row['close_event']['blanked_tx'] is None
    assert 'lost_close' not in row
    assert row['coverage'] == 'unexercised' and row['protocol_outcome'] == 'unexercised'


def test_aimed_close_event_between_station_clocks(monkeypatch, tmp_path):
    clocks = dict(schema='hfinterop.channel/2', model='awgn/1', noise_enabled=False,
                  clock_a=dict(mean_ppm=200), clock_b=dict(mean_ppm=-200))
    row, close = aimed_contact(monkeypatch, tmp_path/'clocks', 'B', False, True, False, 'hfinterop.sweep/2', **clocks)
    event, found = row['close_event'], row['lost_close']
    # A transmits on its own clock: its TX sample count runs 200 ppm ahead of the bus.
    assert event['blanked_tx'] != event['blanked_bus']
    assert event['blanked_bus'] == [round(i/1.0002) for i in event['blanked_tx']]
    assert found['status'] == 'confirmation-lost' and found['confirmation'][0] == event['blanked_bus'][0]
    assert row['coverage'] == 'exercised' and row['close_status'] == 'one-sided'
