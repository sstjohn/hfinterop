# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Contact steps against fixture ARQ stations: lost keyings, host-commanded and channel-driven speed changes."""
from functools import partial
import json

import numpy as np
import pytest

import contact_steps as cs
from interop_channel import RATE

SEED = '00112233445566778899aabbccddeeff'
SHORT = dict(cs.TIMING, link_s=10, transfer_s=20, idle_s=.2, idle_cap_s=5, close_s=10, after_close_s=1, wall_s=600)
DATA = 256
# Frame lengths in samples, far enough apart to tell by ear.
FRAMES = dict(call=4800, answer=3840, data0=7200, data1=8640, ack0=2400, ack1=2880, disc=6240, discack=5280)
LOUD = .006
QUIET = 96
RETRY = RATE
RETRIES = 4
# Silence a station leaves between its own frames: longer than the PTT hang plus the channel filter's half length,
# so no frame's filter response reaches a neighbour's span.
GAP = 2400


class Station:
    """A tone ARQ station. It names each frame by the length of the burst it hears, sends `per_frame` bytes in
    alternating data0/data1 frames, repeats a frame unanswered for a second, and gives up after RETRIES repeats. It
    reports its host buffer as `BUFFER n`. `BW500` makes its frames carry a quarter as much and reports the new speed;
    other BW lines are WRONG."""
    sample_quantum, host_pipe, initial_commands = 1, False, ()

    def __init__(self, descriptor, cell, side, root, emit, *, link, per_frame=64):
        self.side, self.emit, self.link, self.per_frame = side, emit, link, per_frame
        self.got, self.outgoing = bytearray(), bytearray()
        self.connected_sample = self.disconnected_sample = self.terminal_type = self.next_event = None
        self.cleanup_status = 'ok'
        self.queue, self.sending, self.left, self.free = [], None, 0, 0
        self.waiting, self.deadline, self.tries = None, None, 0
        self.run, self.last = None, None
        self.seq = self.expect = self.carrying = 0
        self.closing = False
        link[side] = self

    @property
    def peer(self):
        return self.link['B' if self.side == 'A' else 'A']

    @property
    def up(self):
        return self.connected_sample is not None and self.disconnected_sample is None

    def say(self, at, line):
        self.emit(dict(sample=at, endpoint=self.side, event=line))

    def command(self, command, at):
        if command == 'CONNECT':
            self.send('call', 'answer')
        elif command.startswith('SEND '):
            self.outgoing.extend(bytes.fromhex(command[5:]))
            self.say(at, f'BUFFER {len(self.outgoing)}')
        elif command == 'DISCONNECT':
            self.closing = True
        elif command == 'BW500':
            self.per_frame //= 4
            self.say(at, f'BITRATE ({self.per_frame}) {self.per_frame*8*RATE//FRAMES["data0"]} bps')
        else:
            self.say(at, 'WRONG')

    def send(self, frame, reply=None):
        self.queue.append(frame)
        self.waiting, self.tries = reply, 0

    def stage(self, stage, at, samples=None):
        if stage != 'RX' or samples is None or not len(samples):
            return
        loud = at+np.flatnonzero(abs(samples) > LOUD)
        if len(loud):
            self.run = int(loud[0]) if self.run is None else self.run
            self.last = int(loud[-1])
        if self.run is not None and at+len(samples)-1-self.last >= QUIET:
            length = self.last-self.run+1
            self.run = None
            heard = min(FRAMES, key=lambda f: abs(FRAMES[f]-length))
            if abs(FRAMES[heard]-length) < 240:
                self.hear(heard, at+len(samples))

    def hear(self, frame, at):
        if frame == 'call' and self.side == 'B':
            if self.connected_sample is None:
                self.connected_sample = at
                self.say(at, 'CONNECTED N0CALL N1CALL 500')
            self.queue.append('answer')
        elif frame == self.waiting:
            self.waiting = self.deadline = None
            if frame == 'answer':
                self.connected_sample = at
                self.say(at, 'CONNECTED N0CALL N1CALL 500')
            elif frame.startswith('ack'):
                del self.outgoing[:self.carrying]
                self.say(at, f'BUFFER {len(self.outgoing)}')
                self.seq ^= 1
            elif frame == 'discack':
                self.down(at)
        elif frame.startswith('data'):
            if int(frame[-1]) == self.expect:
                self.got.extend(self.peer.outgoing[:self.peer.carrying])
                self.expect ^= 1
            self.queue.append(f'ack{frame[-1]}')
        elif frame == 'disc':
            self.queue.append('discack')
            self.closing = 'answered'

    def down(self, at):
        if self.disconnected_sample is None:
            self.disconnected_sample = at
            self.say(at, 'DISCONNECTED')

    def barrier(self, at):
        pass

    def pull_tx(self, count, at):
        if not self.left and self.waiting and not self.queue and self.deadline is not None and at >= self.deadline:
            if self.tries == RETRIES:
                self.waiting = self.deadline = None
                self.down(at)
            else:
                self.tries += 1
                self.queue.append(self.resend)
        if not self.left and not self.queue and not self.waiting and self.up:
            if self.closing is True:
                self.send('disc', 'discack')
            elif self.outgoing:
                self.carrying = min(self.per_frame, len(self.outgoing))
                self.send(f'data{self.seq}', f'ack{self.seq}')
        if not self.left and self.queue and at >= self.free:
            self.sending = self.queue.pop(0)
            self.left = FRAMES[self.sending]
        n = min(count, self.left)
        out = np.zeros(count)
        out[:n] = .12*np.sqrt(2)*np.sin(2*np.pi*1500*np.arange(at, at+n)/RATE)
        self.left -= n
        if n and not self.left:
            self.free = at+n+GAP
            if self.waiting:
                self.resend, self.deadline = self.sending, at+n+RETRY
            if self.sending == 'discack':
                self.down(at+n)
        return out

    def close(self):
        pass


def hooks(**options):
    link = {}
    return dict(make_endpoint=lambda cell, descriptor: partial(Station, link=link, **options), make_feeder=None,
                revalidate=lambda cell: None)


def ready(interfaces=('vara', 'vara'), reasons=(None, None)):
    descriptor = dict(status='ready', worker=dict(kind='fixture', clock_contract='staged-sample/1'), bandwidths_hz=[500, 2300])
    return dict(applicable=True, reason=None, descriptors=[descriptor, descriptor], bandwidth_hz=2300, bandwidths_hz=[500, 2300],
                host_interfaces=list(interfaces), host_reasons=list(reasons))


def plan(kits=('opennms', 'opennms'), **kw):
    resolver = kw.pop('resolver', lambda protocol, kits: ready())
    return cs.build([('vara', list(kits))], seed=SEED, timing=SHORT, data_bytes=DATA, resolver=resolver, **kw)


class Recorder:
    """What each transmitter sent and what each receiver heard of its signal, around the bench."""
    def __init__(self, monkeypatch):
        self.tx, self.sent, self.signal, self.noise = ({k: [] for k in 'AB'} for _ in range(4))
        advance = cs.Bench.advance

        def wrapped(bench, a, b):
            heard = advance(bench, a, b)
            for side, raw, channel in (('A', a, bench.ab), ('B', b, bench.ba)):
                self.tx[side].append(np.array(raw))
                self.signal[side].append(channel.last_signal.copy())
                self.noise[side].append(channel.last_noise.copy())
            return heard
        monkeypatch.setattr(cs.Bench, 'advance', wrapped)
        process = cs.Script.process

        def sent(script, samples):
            out = process(script, samples)
            self.sent[script.side].append(out.copy())
            return out
        monkeypatch.setattr(cs.Script, 'process', sent)
        original = cs.Bench.__init__

        def named(bench, plan):
            original(bench, plan)
            for side, script in bench.scripts.items():
                script.side = side
        monkeypatch.setattr(cs.Bench, '__init__', named)

    def joined(self, what, side):
        return np.concatenate(getattr(self, what)[side])


def run_case(tmp_path, body, name, **options):
    entry = body['pairs'][0]
    case = next(c for c in entry['scenarios'] if c['id'] == name)
    rows = tmp_path/'rows'
    folder = rows/str(len(list(rows.glob('*'))) if rows.exists() else 0)
    return cs.scenario(body, entry, case, folder, **hooks(**options)), folder


def test_peer_free_the_control_contact_connects_moves_data_both_ways_and_closes(tmp_path):
    row, _ = run_case(tmp_path, plan(), 'control')
    assert row['outcome'] == 'ok' and row['step']['outcome'] == 'control', row['detail']
    assert [t['direction'] for t in row['transfers']] == ['A->B', 'B->A']
    assert all(t['byte_identical'] and t['delivered'] == DATA for t in row['transfers'])
    assert [p['phase'] for p in row['phases']] == ['connect', 'data-A->B', 'data-B->A', 'idle', 'close']
    idle = row['idle_before_close']
    assert idle['settled'] and idle['buffers_reported'] == dict(A=True, B=True)
    assert SHORT['idle_s'] <= idle['seconds'] < SHORT['idle_cap_s']
    # A's last ACK is still on the air when B's data completes, so the wait holds its tail and nothing else.
    assert idle['keyings']['A']['count'] == 1 and 0 < idle['keyings']['A']['seconds'] <= (FRAMES['ack1']+480)/RATE
    assert idle['keyings']['B'] == dict(count=0, seconds=0)
    last = max(t['deliveries_s'][-1][0] for t in row['transfers'])
    start = next(p['start_s'] for p in row['phases'] if p['phase'] == 'close')
    assert start == pytest.approx(last+SHORT['idle_s'], abs=.011)
    sends = [c['command'] for c in row['commands'] if c['command'].startswith('SEND')]
    assert sends == ['SEND (256 bytes)']*2
    assert row['channels']['A->B']['script']['lost'] == [] and row['channels']['B->A']['script']['lost'] == []


@pytest.mark.parametrize('name, side, phase', [
    ('lose-connect-A1', 'A', 'connect'), ('lose-connect-B1', 'B', 'connect'), ('lose-data-A1', 'A', 'data-A->B'),
    ('lose-ack-B1', 'B', 'data-A->B'), ('lose-close-A1', 'A', 'close'), ('lose-any-B3', 'B', 'data-A->B')])
def test_peer_free_a_lost_keying_is_silent_at_its_receiver_and_only_there(tmp_path, monkeypatch, name, side, phase):
    # A repeats what went unanswered; B only answers, so after a lost B keying A repeats its own.
    seen = Recorder(monkeypatch)
    row, _ = run_case(tmp_path, plan(), name)
    step = row['step']
    assert step['outcome'] == 'lost' and step['phase'] == phase, step
    k = step['keying']
    tx, sent = seen.joined('tx', side), seen.joined('sent', side)
    lost = np.zeros(len(tx), bool)
    lost[k['start_sample']:k['end_sample']] = True
    # Only the lost keying's samples differ from what the station sent; the other station is untouched.
    assert np.array_equal(np.flatnonzero(tx != sent), np.flatnonzero(lost & (tx != 0)))
    other = 'B' if side == 'A' else 'A'
    assert np.array_equal(seen.joined('tx', other), seen.joined('sent', other))
    signal = seen.joined('signal', side)
    lo, hi = k['silent_at_receiver_samples']
    assert np.abs(signal[lo:hi]).max() < 1e-9 < np.abs(seen.joined('noise', side)[lo:hi]).max()
    assert np.abs(signal[lo-RATE//10:lo]).max() > 1e-3 or np.abs(signal[hi:hi+2*RATE]).max() > 1e-3
    assert row['outcome'] == 'ok' and step['result'] == 'completed', row['detail']
    assert step['resumed_by'] == 'A' and step['repeats_before_reply'] == (side == 'A')
    # Both stations are quiet before the close, so A's first keying after DISCONNECT is its disc, repeated unanswered.
    if side == 'A':
        assert step['waited_s']['A'] == pytest.approx((RETRY-480)/RATE, abs=.02)
    assert step['next_keyings_s']['A'][0][0] == pytest.approx(k['end_s']+step['waited_s']['A'], abs=1e-3)


def test_peer_free_losing_a_keying_beyond_its_phase_is_not_reached(tmp_path):
    body = plan(losses=(dict(phase='connect', side='A', ordinal=9),))
    row, _ = run_case(tmp_path, body, 'lose-connect-A9')
    assert row['outcome'] == 'ok' and row['step']['outcome'] == 'not-reached'
    assert row['channels']['A->B']['script']['lost'] == []


def test_peer_free_contacts_rerun_byte_identical(tmp_path, monkeypatch):
    body = plan()
    for name in ('lose-ack-B1', 'snr-30-to-10dB', 'speed-host-A'):
        (a, fa), (b, fb) = run_case(tmp_path, body, name), run_case(tmp_path, body, name)
        assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
        assert (fa/'events.jsonl').read_bytes() == (fb/'events.jsonl').read_bytes()


def test_peer_free_the_host_speed_command_follows_what_each_adapter_takes():
    entry = dict(ready(), kits=['opennms', 'opennms'])
    assert cs.speed_command(entry) == ('BW500', None)
    assert cs.speed_command(dict(entry, kits=['ardopcf', 'm0lte'], bandwidths_hz=[200, 500, 2000], bandwidth_hz=2000)) == \
        ('ARQBW 200MAX', None)
    assert cs.speed_command(dict(entry, kits=['kestrel', 'opennms'])) == \
        (None, 'kestrel: its adapter takes only CONNECT, SEND, DISCONNECT and ABORT')
    assert cs.speed_command(dict(entry, kits=['signum', 'signum'], host_interfaces=['ptc', 'ptc']))[1] == \
        'signum: its adapter takes only CONNECT, SEND, OVER, BREAKIN and DISCONNECT'
    assert cs.speed_command(dict(entry, kits=['opennms', 'xara'], host_interfaces=['vara', None],
                                 host_reasons=[None, 'its kit has no host server'])) == \
        (None, 'xara: its kit has no host server')
    assert cs.speed_command(dict(entry, kits=['shrike', 'shrike'], host_interfaces=['ptc', 'ptc']))[1] == \
        'shrike: its host interface has no speed or bandwidth command'
    assert cs.speed_command(dict(entry, bandwidths_hz=[2300])) == (None, 'the kits share only the 2300 Hz setting')


def test_peer_free_not_applicable_steps_carry_their_reason_into_the_result(tmp_path):
    body = plan(kits=('xara', 'xara'), resolver=lambda p, k: ready((None, None), ('its kit has no host server',)*2))
    [case] = [c for c in body['pairs'][0]['scenarios'] if c['id'] == 'speed-host-A']
    assert not case['applicable'] and case['reason'] == 'xara: its kit has no host server' and case['step']['command'] is None
    root = tmp_path/'run'
    root.mkdir()
    (root/'plan.json').write_text(json.dumps(body))
    assert cs.run(root, only=['control'], report=lambda line: None, **hooks()) == 0
    result = json.loads(next(root.glob('result-*.json')).read_text())
    rows = {r['id']: r for r in result['pairs'][0]['scenarios']}
    assert all(rows[f'speed-host-{x}']['outcome'] == 'not-applicable' and rows[f'speed-host-{x}']['reason'] == case['reason']
               for x in 'AB')
    assert rows['control']['outcome'] == 'ok' and rows['lose-data-A1']['outcome'] == 'not-run'
    assert 'speed-host-B: not-applicable, xara: its kit has no host server' in (root/'summary.txt').read_text()


def test_peer_free_a_host_speed_change_is_recorded_with_rates_and_reports(tmp_path):
    row, _ = run_case(tmp_path, plan(), 'speed-host-A', per_frame=32)
    s = row['step']
    assert row['outcome'] == 'ok' and s['outcome'] == 'applied' and s['command'] == 'BW500'
    first, second = (at for at, _ in row['transfers'][0]['deliveries_s'][:2])
    assert s['before_window_s'] == [first, second] and s['at_s'] == second
    assert s['bit_rate_before'] == pytest.approx(8*32/(second-first), abs=1e-3)
    after = min(a for a, _ in row['keyings_s']['A'] if a >= s['at_s'])
    assert s['after_window_s'] == [after, row['transfers'][0]['completed_s']]
    assert s['bit_rate_after'] < s['bit_rate_before']
    assert [r['line'] for r in row['speed_reports']['A'] if r['line'].startswith('BITRATE')] == ['BITRATE (8) 426 bps']
    assert [(c['endpoint'], c['command']) for c in row['commands'] if c['command'] == 'BW500'] == [('A', 'BW500')]


def test_peer_free_each_station_takes_the_speed_command_alone(tmp_path):
    row, _ = run_case(tmp_path, plan(), 'speed-host-B', per_frame=32)
    s = row['step']
    assert row['outcome'] == 'ok' and s['sides'] == ['B'] and s['outcome'] == 'applied'
    assert [(c['endpoint'], c['command']) for c in row['commands'] if c['command'] == 'BW500'] == [('B', 'BW500')]
    assert [r['line'] for r in row['speed_reports']['A'] if r['line'].startswith('BITRATE')] == []
    assert [r['line'] for r in row['speed_reports']['B'] if r['line'].startswith('BITRATE')] == ['BITRATE (8) 426 bps']


def test_peer_free_a_refused_speed_command_is_recorded_as_refused(tmp_path, monkeypatch):
    monkeypatch.setitem(cs.SPEED, 'opennms', 'BW{hz}0')
    row, _ = run_case(tmp_path, plan(), 'speed-host-A', per_frame=16)
    assert row['step']['outcome'] == 'refused' and [r['line'] for r in row['step']['host_replies']][:1] == ['WRONG']


def test_peer_free_a_step_after_the_transfer_is_not_reached(tmp_path):
    row, _ = run_case(tmp_path, plan(), 'snr-30-to-10dB', per_frame=DATA)
    assert row['step']['outcome'] == 'not-reached' and row['step']['reason'] == 'the A->B transfer completed before the step'


def test_peer_free_a_step_needs_two_deliveries_before_it(tmp_path, monkeypatch):
    pull = Station.pull_tx

    def stalled(station, count, at):
        if station.side == 'A' and station.seq == 1 and station.carrying and not station.left and not station.queue:
            raise ValueError('station stopped after one frame')
        return pull(station, count, at)
    monkeypatch.setattr(Station, 'pull_tx', stalled)
    row, _ = run_case(tmp_path, plan(), 'speed-host-A', per_frame=32)
    assert row['outcome'] == 'station-fault' and row['transfers'][0]['delivered'] == 32
    assert row['step'] == dict(row['step'], outcome='not-reached',
                               reason='station B delivered A->B data once before the contact ended station-fault')


@pytest.mark.parametrize('name, before, after', [('snr-30-to-20dB', 0., -10.), ('snr-20-to-30dB', -10., 0.)])
def test_peer_free_the_snr_step_takes_effect_at_the_declared_sample(tmp_path, monkeypatch, name, before, after):
    seen = Recorder(monkeypatch)
    body = plan(snr_steps=(dict(from_db=30., to_db=20.), dict(from_db=20., to_db=30.)))
    row, _ = run_case(tmp_path, body, name, per_frame=8)
    s = row['step']
    assert s['outcome'] == 'applied'
    at = row['channels']['A->B']['script']['fades'][-1]['start']
    assert row['channels']['B->A']['script']['fades'][-1] == dict(start=at, gain_db=after)
    for side in 'AB':
        tx, sent = seen.joined('tx', side), seen.joined('sent', side)
        gain = np.where(np.arange(len(tx)) < at, 10**(before/20), 10**(after/20))
        assert np.array_equal(sent, tx*gain)
        noise = seen.joined('noise', side)
        assert np.std(noise[at-RATE:at]) == pytest.approx(np.std(noise[at+2400:at+2400+RATE]), rel=.1)
    assert s['heard_at_s']-s['at_s'] == pytest.approx(2400/RATE, abs=2e-4)
    assert row['outcome'] == 'ok' and s['result'] == 'completed'


def test_peer_free_a_fault_after_the_step_is_recorded_with_the_step(tmp_path, monkeypatch):
    pull = Station.pull_tx

    def broken(station, count, at):
        if station.per_frame == 8:
            raise ValueError('station broke after the step')
        return pull(station, count, at)
    monkeypatch.setattr(Station, 'pull_tx', broken)
    row, _ = run_case(tmp_path, plan(), 'speed-host-A', per_frame=32)
    assert row['outcome'] == 'station-fault' and row['step']['outcome'] == 'applied'
    [t] = row['transfers']
    assert t['direction'] == 'A->B' and t['completed_s'] is None and 0 < t['delivered'] < DATA and t['byte_identical']
    assert row['step']['bit_rate_after'] is None and row['step']['after_window_s'][0] is None


def test_peer_free_corrupt_delivery_marks_only_its_direction(tmp_path, monkeypatch):
    hear = Station.hear

    def flipped(station, frame, at):
        hear(station, frame, at)
        if station.side == 'B' and station.got and not hasattr(station, 'flipped'):
            station.flipped = True
            station.got[0] ^= 1
    monkeypatch.setattr(Station, 'hear', flipped)
    row, _ = run_case(tmp_path, plan(), 'control')
    assert row['outcome'] == 'integrity-failure' and [t['byte_identical'] for t in row['transfers']] == [False]


def test_peer_free_the_close_waits_for_queued_bytes(tmp_path, monkeypatch):
    say = Station.say

    def stuck(station, at, line):
        say(station, at, 'BUFFER 5' if line == 'BUFFER 0' and station.side == 'B' else line)
    monkeypatch.setattr(Station, 'say', stuck)
    row, _ = run_case(tmp_path, plan(), 'control')
    idle = row['idle_before_close']
    assert row['outcome'] == 'ok' and not idle['settled'] and idle['seconds'] == pytest.approx(SHORT['idle_cap_s'], abs=.011)


@pytest.mark.parametrize('zeros', [479, 480, 481])
def test_peer_free_script_and_keyed_count_the_same_transmissions(zeros):
    from interop_channel import Keyed, Script
    burst = np.ones(100)
    x = np.r_[burst, np.zeros(zeros), burst, np.zeros(2000)]
    keyed = Keyed().mask(x)
    runs = np.count_nonzero(np.diff(np.r_[0, keyed.astype(int)]) == 1)
    script = Script()
    script.process(x)
    assert len(script.keyings) == runs == (1 if zeros <= 480 else 2)


def test_peer_free_plans_declare_every_step(tmp_path):
    body = plan()
    ids = [c['id'] for c in body['pairs'][0]['scenarios']]
    assert ids == ['control', 'lose-connect-A1', 'lose-connect-B1', 'lose-data-A1', 'lose-ack-B1', 'lose-close-A1',
                   'lose-any-B3', 'speed-host-A', 'speed-host-B', 'snr-30-to-10dB', 'snr-10-to-30dB']
    assert body['code_sha256'] == cs.code_sha256() and cs.check(body) is body
    with pytest.raises(ValueError, match='changed after'):
        cs.check(dict(body, data_bytes=1))
    assert cs.selector('ack:B:2') == dict(phase='ack', side='B', ordinal=2)
    assert cs.selector('A:4') == dict(phase='any', side='A', ordinal=4)
    for bad in ('ack:A:1', 'data:B:1', 'connect:C:1', 'close:A:0', 'idle:A:1'):
        with pytest.raises(ValueError):
            cs.selector(bad)
    with pytest.raises(ValueError, match='within'):
        plan(snr_steps=(dict(from_db=30., to_db=40.),))
    with pytest.raises(ValueError, match='once'):
        plan(losses=(cs.LOSSES[0], cs.LOSSES[0]))


def test_peer_free_a_commanded_bandwidth_change_is_recorded_and_any_other_still_ends_the_session():
    from types import SimpleNamespace
    from ardop.pair import Endpoint as Native
    from sweep_runner import ArdopEndpoint, ProcessEndpoint

    def native(commanded):
        n = object.__new__(Native)
        vars(n).update(events=[], admissions=[], connected=True, bandwidth=2000, state=None, frames={}, burst=[], got=bytearray())
        n.bandwidth_commanded = commanded
        n.handle(dict(clips=0, at=480, events=['BW 500']))
        return n
    with pytest.raises(ValueError, match='contradictory ARDOP bandwidth report'):
        native(False)
    assert native(True).bandwidth_changes == [dict(at=480, report='BW 500')]

    def reconnected(commanded, line='CMD CONNECTED N1CALL 500'):
        n = native(True)
        n.bandwidth_commanded, n.remote = commanded, 'N1CALL'
        n.handle(dict(clips=0, at=960, events=[line]))
        return n
    with pytest.raises(ValueError, match='duplicate ARDOP connection report'):
        reconnected(False)
    with pytest.raises(ValueError, match='duplicate ARDOP connection report'):
        reconnected(True, 'CMD CONNECTED N9CALL 500')
    n = reconnected(True)
    assert n.bandwidth_changes[-1] == dict(at=960, report='CMD CONNECTED N1CALL 500') and n.bandwidth == 500

    def ardop(commanded, event, burst):
        e = object.__new__(ArdopEndpoint)
        reply = dict(at=0, events=[event])
        e.native = SimpleNamespace(process=SimpleNamespace(request=lambda *a, **k: (reply, b'')), handle=lambda r: None,
                                   got=bytearray(), clips=0, expected_bandwidth=2000)
        vars(e).update(now=0, sequence=0, side='A', emit=lambda event: None, burst=burst, cell=dict(bandwidth_hz=2000, resolved={}),
                       got=e.native.got, connected_sample=0, first_delivery_sample=None, burst_width=None,
                       remote='N1CALL', terminal_type=None, bandwidth_commanded=commanded,
                       connected_report='CMD CONNECTED N1CALL 2000', disconnected_sample=None)
        e.request({})
        return e
    burst = lambda commanded: ardop(commanded, 'CMD BW 500', True)
    with pytest.raises(ValueError, match='Burst width differs'):
        burst(False)
    assert burst(True).bandwidth_changes == [dict(at=0, report='CMD BW 500')]

    connected = lambda commanded: ardop(commanded, 'CMD CONNECTED N1CALL 500', False)
    with pytest.raises(ValueError, match='lacks expected remote/bandwidth'):
        connected(False)
    assert connected(True).connected_report == 'CMD CONNECTED N1CALL 2000'

    def piped(commanded):
        e = object.__new__(ProcessEndpoint)
        vars(e).update(now=960, sequence=0, side='A', emit=lambda event: None, cell=dict(caller='A', bandwidth_hz=2300, resolved={}),
                       got=bytearray(), first_delivery_sample=None, connected_sample=480, connected_report='CONNECTED N0CALL N1CALL 2300',
                       negotiated_bandwidth=2300, disconnected_sample=None, terminal_type=None, call='N0CALL', remote='N1CALL',
                       bandwidth_commanded=commanded)
        e.exchange = lambda command, samples, reply: (['CONNECTED N0CALL N1CALL 500'], b'')
        e.request('TX 960 0')
        return e
    with pytest.raises(ValueError, match='mismatch'):
        piped(False)
    e = piped(True)
    assert e.bandwidth_changes == [dict(at=960, report='CONNECTED N0CALL N1CALL 500')]
    assert e.negotiated_bandwidth == 500 and e.connected_sample == 480


@pytest.mark.parametrize('line, speed', [
    ('CMD ARQBW now 2000FORCED', True), ('CMD ARQBW now 200MAX', True), ('CMD CONNECTED N1CALL 2000', True),
    ('CMD STATUS ARQ CONNECTION ESTABLISHED WITH N1CALL, SESSION BW = 2000 HZ', True),
    ('CMD STATUS ARQ CONNECTION FROM N0CALL: SESSION BW = 2000 HZ', True), ('TX 61', True),
    ('CMD STATUS BREAK received from Protocol State IDLE, new state IRS', False),
    ('CMD STATUS INITIATING ARQ DISCONNECT', False), ('CMD STATUS ARQ CONNECTION ENDED WITH N1CALL', False),
    ('CMD NEWSTATE ISS', False), ('CMD BUFFER 768', False), ('PTT 1', False), ('CMD BUSY TRUE', False)])
def test_peer_free_speed_reports_follow_the_lines_ardopcf_emits(line, speed):
    assert bool(cs.REPORTS.fullmatch(line)) is speed
