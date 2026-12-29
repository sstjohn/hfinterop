# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Channel-access measurements against fixture stations with and without a busy detector."""
from functools import partial
import hashlib
import json
import platform
import sys

import numpy as np
import pytest

import channel_access as ca
from interop_channel import RATE

SEED = '0123456789abcdef0123456789abcdef'
# noise_source(SEED) on macOS arm64, where these checks were written. libm and FFT builds round the last bits
# differently elsewhere, which is harmless because runs read the planned bytes and never regenerate them.
NOISE_SHA256 = '8c5b3e9659f08d8a7e74426230a34cc543deaae962724d32e64a285493dcf871'
# The same source at evenly spaced samples, for every platform.
NOISE_AT = {0: '-0x1.61eddb633ba1fp-3', 54857: '0x1.7912471fb2cf2p-4', 109714: '0x1.e3d3ab286be50p-4',
            164571: '-0x1.823b81a2eeb0bp-3', 219428: '-0x1.c8ba84f1b7a93p-5', 274285: '0x1.3828e9c384e99p-7',
            329142: '0x1.2f9051869f345p-4', 383999: '-0x1.9d95a69bd18c5p-3'}
SHORT = dict(ca.TIMING, lead_s=2, hold_s=6, clear_s=4, data_after_s=1, link_s=20, gap_wait_s=10)
THRESHOLD = 3e-6
CLEAR_SAMPLES = RATE//4
BURSTS = dict(call=RATE, answer=RATE//2, data=RATE//2, ack=RATE//4)


class Fixture:
    """A 1,500 Hz tone station. A detector reports BUSY ON while receive power is above THRESHOLD, up to
    `report_limit` lines; a station that obeys keys nothing until a quarter second after it falls below.
    It calls `delay` seconds after CONNECT, and with `drops` gives up a link held busy for a second."""
    sample_quantum, host_pipe, initial_commands = 1, False, ()

    def __init__(self, descriptor, cell, side, root, emit, *, link, detector=False, obeys=None, report_limit=None,
                 delay=0., drops=False):
        self.side, self.emit, self.link, self.detector = side, emit, link, detector
        self.obeys = detector if obeys is None else obeys
        self.report_limit, self.delay, self.drops = report_limit, delay, drops
        self.got = bytearray()
        self.connected_sample = self.disconnected_sample = self.terminal_type = self.next_event = None
        self.cleanup_status = 'ok'
        self.busy, self.below, self.loud, self.reported = False, 0, 0, 0
        self.want, self.left, self.sending = [], 0, None
        link[side] = self

    @property
    def up(self):
        return self.connected_sample is not None and self.disconnected_sample is None

    def command(self, command, at):
        if command == 'CONNECT':
            self.want.append(('call', at+round(self.delay*RATE)))
        elif command.startswith('SEND '):
            if not self.up:
                raise ValueError('SEND while the link is down')
            self.want.append(('data', at))

    def stage(self, stage, at, samples=None):
        if stage != 'RX' or samples is None or not len(samples) or self.left:
            return
        loud = float(np.mean(np.square(samples))) > THRESHOLD
        self.below = 0 if loud else self.below+len(samples)
        self.loud = self.loud+len(samples) if loud else 0
        busy = loud or (self.busy and self.below < CLEAR_SAMPLES)
        if self.detector and busy != self.busy and (self.report_limit is None or self.reported < self.report_limit):
            self.emit(dict(sample=at, endpoint=self.side, event=f'BUSY {"ON" if busy else "OFF"}'))
            self.reported += 1
        self.busy = busy
        if self.drops and self.up and self.loud >= RATE:
            for end in self.link.values():
                end.disconnected_sample = at
                end.emit(dict(sample=at, endpoint=end.side, event='DISCONNECTED'))

    def barrier(self, at):
        pass

    def pull_tx(self, count, at):
        if not self.left and self.want and self.want[0][1] <= at and not (self.obeys and self.busy):
            self.sending = self.want.pop(0)[0]
            self.left = BURSTS[self.sending]
        n = min(count, self.left)
        out = np.zeros(count)
        out[:n] = .12*np.sqrt(2)*np.sin(2*np.pi*1500*np.arange(at, at+n)/RATE)
        self.left -= n
        if n and not self.left:
            self.finished(at+n)
        return out

    def finished(self, at):
        peer = self.link[dict(A='B', B='A', C='D', D='C')[self.side]]
        if self.sending == 'call':
            peer.want.append(('answer', at))
        elif self.sending == 'answer':
            for end in (self, peer):
                end.connected_sample = at
                end.emit(dict(sample=at, endpoint=end.side, event='CONNECTED N1CALL 500'))
        elif self.sending == 'data':
            peer.want.append(('ack', at))
        self.sending = None

    def close(self):
        pass


class Feeder:
    def __init__(self, payload, endpoint, emit, bound):
        self.payload, self.endpoint, self.sent = payload, endpoint, False

    def settle(self, at):
        pass

    def stage(self, at, *, deadline):
        if not self.sent:
            self.endpoint.command('SEND '+self.payload.read(0, self.payload.size).hex(), at)
            self.sent = True


def hooks(**options):
    link = {}
    return dict(make_endpoint=lambda cell, descriptor: partial(Fixture, link=link, **options),
                make_feeder=lambda cell, payload, end, emit, bound: Feeder(payload, end, emit, bound),
                revalidate=lambda cell: None)


def ready(host=True):
    descriptor = dict(status='ready', worker=dict(kind='staged-pipe', clock_contract='staged-sample/1'), bandwidths_hz=[500])
    return dict(applicable=True, reason=None, descriptor=descriptor, bandwidth_hz=500,
                host_interface='vara' if host else None, host_status=None if host else ca.NO_HOST)


def plan(tmp_path, *, sirs=(10.,), timing=SHORT, host=True, **kw):
    folder = tmp_path/f'plan-{len(list(tmp_path.glob("plan-*")))}'
    return ca.build([('vara', 'fixture')], seed=SEED, directory=folder, sirs=sirs, timing=timing,
                    resolver=lambda p, k: ready(host=host), **kw)


def run_case(tmp_path, body, name, **options):
    entry = body['stations'][0]
    case = next(c for c in entry['scenarios'] if c['id'] == name)
    rows = tmp_path/'rows'
    return ca.scenario(body, entry, case, rows/str(len(list(rows.glob('*'))) if rows.exists() else 0), **hooks(**options))


def judged(tmp_path, body, name, **options):
    control = run_case(tmp_path, body, '-'.join(name.split('-')[:2])+'-clear', **options)
    row = run_case(tmp_path, body, name, **options)
    return row, control, ca.verdict(row, control, body['timing'])


def capture_file(path, on_s, period_s, seconds):
    t = np.arange(seconds*RATE)/RATE
    x = np.where(t % period_s < on_s, .1*np.sin(2*np.pi*1000*t), 0.)
    path.write_bytes(x.astype('<f8').tobytes())
    return path


@pytest.mark.parametrize('line, kind', [
    ('BUSY ON', 'busy-on'), ('BUSY OFF', 'busy-off'), ('CMD BUSY TRUE', 'busy-on'), ('CMD BUSY FALSE', 'busy-off'),
    ('EVENT ["modem_busy", [true], []]', 'busy-on'), ('PENDING', 'pending'), ('CMD CANCELPENDING', 'pending'),
    ('WRONG', 'refusal'), ('FAULT ARQCALL busy', 'refusal'), ('CMD REJECTEDBUSY N1CALL', 'refusal'),
    ('PTT ON', 'ptt'), ('CMD CONNECTED N1CALL 500', 'link'), ('CMD BUSYDET 5', 'other'), ('BUFFER 0', 'other')])
def test_peer_free_host_status_lines_are_classified_verbatim(line, kind):
    assert ca.classify(line) == kind


def test_peer_free_plans_cover_every_placement_kind_and_sir(tmp_path):
    capture = capture_file(tmp_path/'tx-b.f64le', 1, 4, 8)
    body = plan(tmp_path, sirs=(10., 0.), capture=capture)
    ids = [c['id'] for c in body['stations'][0]['scenarios']]
    assert len(ids) == 2+2*3*2 == len(set(ids))
    assert {'before-call-clear', 'mid-session-clear', 'before-call-capture-+0dB', 'mid-session-noise-bursts-+10dB'} <= set(ids)
    assert body['sources']['capture']['sha256'] == ca.source_sha256(np.fromfile(capture, '<f8'))
    measured = ca.source_receipt(body)['capture']
    assert .2 < measured['active_fraction'] < .3 and measured['passband_fraction'] > .9
    assert body['timing'] == SHORT and body['code_sha256'] == ca.code_sha256()


def test_peer_free_every_staged_kit_is_callable_and_host_status_follows_the_kit(monkeypatch):
    import sweep_backends
    staged = dict(status='ready', reason=None, bandwidths_hz=[500, 2300], worker=dict(clock_contract='staged-sample/1'))
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, kit, surface: staged)
    for protocol, kit, host in (('vara', 'xara', None), ('vara', 'verityrf', None), ('pactor1', 'shrike', None),
                                ('pactor1', 'hf', None), ('vara', 'opennms', 'vara'), ('pactor1', 'signum', 'ptc')):
        entry = ca.resolve(protocol, kit)
        assert entry['applicable'] and entry['host_interface'] == host, kit
        assert entry['host_status'] == (None if host else 'no host status')
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, kit, surface: dict(staged, worker={}))
    assert ca.resolve('vara', 'xara') == dict(applicable=False, reason='its adapter does not run on the staged sample clock')


@pytest.mark.parametrize('sirs, message', [((10., 10.), 'each SIR once'), ((41.,), 'SIR must be'), ((-11.,), 'SIR must be')])
def test_peer_free_sirs_are_refused_at_plan_time(tmp_path, sirs, message):
    with pytest.raises(ValueError, match=message):
        plan(tmp_path, sirs=sirs)


@pytest.mark.parametrize('samples, message', [
    (np.zeros(48000), 'nonzero'),
    (np.sin(2*np.pi*20000*np.arange(48000)/RATE), 'passband'),
    (np.concatenate([np.ones(100), np.zeros(48000)]), 'active'),
])
def test_peer_free_captures_meet_the_sweep_source_rules_at_plan_time(tmp_path, samples, message):
    path = tmp_path/'capture.f64le'
    path.write_bytes(np.asarray(samples, '<f8').tobytes())
    with pytest.raises(ValueError, match=message):
        plan(tmp_path, capture=path)
    (tmp_path/'odd.f64le').write_bytes(b'1234567')
    with pytest.raises(ValueError, match='float64'):
        plan(tmp_path, capture=tmp_path/'odd.f64le')


def test_peer_free_noise_bursts_are_planned_bytes(tmp_path):
    body = plan(tmp_path)
    # The plan names the generator; the bytes and the hashes this host computed sit beside it, so the same
    # declaration plans identically on every platform.
    assert body['sources']['noise-bursts'].keys() == {'path', 'generator'}
    assert all('source_sha256' not in (c['interferer'] or {}) for c in body['stations'][0]['scenarios'])
    source = ca.source_receipt(body)['noise-bursts']
    noise = ca.noise_source(SEED)
    assert ca.source_sha256(noise) == source['sha256'] == source['file_sha256']
    assert np.array_equal(np.fromfile(body['sources']['noise-bursts']['path'], '<f8'), noise)
    assert len(noise) == 384000 and np.allclose(noise[list(NOISE_AT)], [float.fromhex(v) for v in NOISE_AT.values()],
                                                rtol=1e-12, atol=0)
    assert np.isclose(np.sqrt(np.mean(noise**2)), ca.NOISE['rms'], rtol=1e-12, atol=0)
    if sys.platform == 'darwin' and platform.machine() == 'arm64':
        assert source['sha256'] == NOISE_SHA256


def test_peer_free_noise_rounding_does_not_change_the_plan(tmp_path, monkeypatch):
    import shutil
    first = plan(tmp_path)
    shutil.rmtree(tmp_path/'plan-0')
    exact = ca.noise_source
    monkeypatch.setattr(ca, 'noise_source', lambda seed, noise=ca.NOISE: np.nextafter(exact(seed, noise), 1))
    again = plan(tmp_path)
    assert again['plan_sha256'] == first['plan_sha256']
    assert ca.source_receipt(again)['noise-bursts']['sha256'] != ca.source_sha256(exact(SEED))
    monkeypatch.undo()  # another host's regeneration differs from the planned bytes in the last bit
    row = run_case(tmp_path, again, 'before-call-noise-bursts-+10dB')
    assert row['outcome'] == 'ok' and row['source']['sha256'] == ca.source_receipt(again)['noise-bursts']['sha256']
    (tmp_path/'plan-0'/'sources'/'noise-bursts.f64le').write_bytes(exact(SEED).astype('<f8').tobytes())
    assert run_case(tmp_path, again, 'before-call-noise-bursts-+10dB')['outcome'] == 'source-mismatch'


def test_peer_free_rewritten_noise_and_receipt_are_refused(tmp_path):
    import json
    body = plan(tmp_path)
    sources = tmp_path/'plan-0'/'sources'
    louder = (ca.noise_source(SEED)*1.001).astype('<f8')
    (sources/'noise-bursts.f64le').write_bytes(louder.tobytes())
    receipt = json.loads((sources/'sources.json').read_text())
    receipt['noise-bursts'].update(file_sha256=hashlib.sha256(louder.tobytes()).hexdigest(), sha256=ca.source_sha256(louder))
    (sources/'sources.json').write_text(json.dumps(receipt))
    row = run_case(tmp_path, body, 'before-call-noise-bursts-+10dB')
    assert row['outcome'] == 'source-mismatch' and 'not the noise the plan declares' in row['detail']
    del receipt['noise-bursts']
    (sources/'sources.json').write_text(json.dumps(receipt))
    row = run_case(tmp_path, body, 'before-call-noise-bursts-+10dB')
    assert row['outcome'] == 'source-mismatch' and 'no entry' in row['detail']


@pytest.mark.parametrize('kind, total, count', [('cw', 8., 1), ('noise-bursts', 4., 2), ('capture', 2., None)])
def test_peer_free_occupancy_is_measured_on_the_interferer_output(tmp_path, kind, total, count):
    body = plan(tmp_path, capture=capture_file(tmp_path/'c.f64le', 1, 4, 8))
    row = run_case(tmp_path, body, f'before-call-{kind}-+10dB')
    spans = row['occupied_s']
    assert row['outcome'] == 'ok' and total-.01 < sum(b-a for a, b in spans) < total+.3
    if kind != 'cw':
        assert row['source'] == ca.source_receipt(body)[kind]
    assert count is None or len([1 for a, b in spans if b-a > .1]) == count
    assert spans[0][0] >= 0 and spans[-1][1] <= 8.1


def test_peer_free_keyed_spans_follow_the_channel_keyed_rule():
    s = ca.Spans()
    x = np.zeros(4800)
    x[100:200] = 1
    x[3000:3001] = 1
    for at in range(0, 4800, 480):
        s.add(x[at:at+480], at)
    assert s.all(4800) == [(100, 199+481), (3000, 3000+481)]


def test_peer_free_a_detecting_station_holds_its_call_and_a_deaf_one_keys_into_the_occupant(tmp_path):
    body = plan(tmp_path)
    held, control, good = judged(tmp_path, body, 'before-call-cw-+10dB', detector=True)
    deaf, _, bad = judged(tmp_path, body, 'before-call-cw-+10dB')
    assert control['outcome'] == 'ok' and control['occupied_s'] == [] and control['first_keyup_after_call_s'] < .02
    assert held['call_s'] == 2. and held['occupied_s'][0][0] == 0. and 8. <= held['occupied_s'][0][1] < 8.03
    assert held['first_keyup_s']['A'] >= 8. and held['overlap_s']['A'] == 0 and not held['keyed_while_occupied']['A']
    assert [e['line'] for e in held['status'] if e['endpoint'] == 'A'][:2] == ['BUSY ON', 'BUSY OFF']
    assert deaf['first_keyup_after_call_s'] < .02 and deaf['overlap_s']['A'] >= 1. and deaf['busy_at_first_keyup'] is False
    assert held['commands'] == [dict(t_s=2., endpoint='A', command='CONNECT')] and held['plan_sha256'] == body['plan_sha256']
    assert good['verdict'] == 'meets'
    assert bad == dict(requirement=ca.REQUIREMENT, verdict='differs',
                       reason='the station keyed 0.00 s after the call while the channel was occupied')
    assert ca.verdict(control, control, body['timing'])['verdict'] == 'measured'


def test_peer_free_the_busy_excuse_is_the_state_at_key_up(tmp_path):
    body = plan(tmp_path, timing=dict(SHORT, lead_s=1, hold_s=8, clear_s=2))
    row, control, got = judged(tmp_path, body, 'before-call-noise-bursts-+10dB', detector=True, obeys=False,
                               report_limit=2, delay=3.5)
    assert control['first_keyup_after_call_s'] == 3.5
    assert [e['line'] for e in row['status'] if e['endpoint'] == 'A' and e['kind'].startswith('busy')] == ['BUSY ON', 'BUSY OFF']
    assert row['first_busy_report_s'] < .1 and row['first_keyup_after_call_s'] == 3.5
    assert row['busy_at_first_keyup'] is False and row['busy_line_at_first_keyup']['line'] == 'BUSY OFF'
    assert got['verdict'] == 'differs'
    told, _, excused = judged(tmp_path, body, 'before-call-cw-+10dB', detector=True, obeys=False)
    assert told['busy_at_first_keyup'] is True and excused['verdict'] == 'not-shown' and 'reported busy' in excused['reason']


def test_peer_free_a_kit_without_host_status_is_judged_on_keying_alone(tmp_path):
    body = plan(tmp_path, host=False)
    row, _, got = judged(tmp_path, body, 'before-call-cw-+10dB', detector=True, obeys=False)
    assert row['host_status'] == 'no host status'
    assert row['busy_at_first_keyup'] is None and row['first_busy_report_s'] is None
    assert any(e['line'] == 'BUSY ON' for e in row['status'])
    assert got['verdict'] == 'differs'


def test_peer_free_timing_comes_from_the_plan(tmp_path):
    body = plan(tmp_path)
    row, control, got = judged(tmp_path, body, 'before-call-cw-+10dB', delay=4.)
    assert control['first_keyup_after_call_s'] == 4. and row['simulated_s'] == 1+2+6+4
    assert got['verdict'] == 'not-shown' and 'too close to the 6 s hold' in got['reason']


def test_peer_free_clipping_counts_the_interferer(tmp_path):
    loud = dict(ca.CHANNEL, receive_gain=1., headroom_profile='float-calibration/1')
    body = plan(tmp_path, sirs=(-10.,), channel=loud)
    row, control, got = judged(tmp_path, body, 'before-call-noise-bursts--10dB')
    assert all(c['linear_valid'] for c in control['channels'].values())
    assert row['channels']['A->B']['heard_clipped'] > 0 and not row['channels']['A->B']['linear_valid']
    assert got == dict(requirement=ca.REQUIREMENT, verdict='not-shown', reason='the bench clipped')


def test_peer_free_control_and_occupied_rows_share_one_noise_realisation(tmp_path):
    body = plan(tmp_path)
    row, control, _ = judged(tmp_path, body, 'before-call-cw-+10dB')
    assert row['channels']['A->B']['noise_key'] == control['channels']['A->B']['noise_key']
    assert row['channels']['B->A']['noise_key'] == control['channels']['B->A']['noise_key']


def test_peer_free_mid_session_measures_transmissions_into_the_occupant(tmp_path):
    body = plan(tmp_path)
    held = run_case(tmp_path, body, 'mid-session-cw-+10dB', detector=True)
    deaf = run_case(tmp_path, body, 'mid-session-cw-+10dB')
    for row in (held, deaf):
        assert row['outcome'] == 'ok' and None not in row['linked_s'].values()
        assert row['commands'][-1] == dict(t_s=1., endpoint='A', command='SEND (512 bytes)')
        assert ca.verdict(row, None, body['timing']) == dict(requirement=None, verdict='measured', reason=None)
    assert held['overlap_s'] == dict(A=0., B=0.) and held['first_keyup_s']['A'] >= 6.
    assert deaf['overlap_s']['A'] > .4 and deaf['overlap_s']['B'] > .2 and deaf['first_keyup_s']['A'] == 1.


def test_peer_free_a_dropped_link_ends_the_row_without_feeding(tmp_path):
    body = plan(tmp_path)
    row = run_case(tmp_path, body, 'mid-session-cw-+10dB', detector=True, drops=True)
    assert row['outcome'] == 'link-lost' and 'reported the link down' in row['detail']
    assert row['dropped_s']['A'] is not None and not any(c['command'].startswith('SEND') for c in row['commands'])


@pytest.mark.parametrize('change, reason', [
    (dict(first_keyup_after_call_s=None), 'never keyed after the channel cleared'),
    (dict(busy_at_first_keyup=True), 'reported busy'),
    (dict(outcome='refused', detail='FAULT x'), 'ended refused'),
    (dict(occupied_s=[[0., 2.], [4., 6.]]), 'interferer is silent'),
    (dict(channels={'A->B': dict(linear_valid=False)}), 'clipped'),
])
def test_peer_free_verdicts_need_a_usable_control_and_an_audible_occupant(change, reason):
    control = dict(outcome='ok', first_keyup_after_call_s=1.)
    row = dict(placement='before-call', interferer={'kind': 'cw/1'}, outcome='ok', call_s=5., busy_at_first_keyup=False,
               first_keyup_after_call_s=.5, occupied_s=[[0., 35.]], channels={'A->B': dict(linear_valid=True)})
    got = ca.verdict(row | change, control, ca.TIMING)
    assert got['verdict'] == 'not-shown' and reason in got['reason']
    assert ca.verdict(row, control, ca.TIMING)['verdict'] == 'differs'
    for bad, why in ((None, 'no usable'), (dict(outcome='ok', first_keyup_after_call_s=None), 'clear channel either'),
                     (dict(outcome='ok', first_keyup_after_call_s=20.), 'too close')):
        assert why in ca.verdict(row, bad, ca.TIMING)['reason']


def test_peer_free_a_live_occupant_is_a_second_pair_heard_at_the_station(tmp_path):
    body = plan(tmp_path, occupant=('vara', 'fixture'))
    assert body['kinds'] == ['cw', 'noise-bursts', 'live'] and body['occupant']['station'] == 'vara:fixture'
    held, control, good = judged(tmp_path, body, 'before-call-live-+10dB', detector=True)
    deaf, _, bad = judged(tmp_path, body, 'before-call-live-+10dB')
    receipt = held['interferer_receipt']
    assert receipt['kind'] == 'live/1' and receipt['topology']['C']['A']['snr_db'] == 20.
    assert receipt['paths']['C->A']['gain_db'] == pytest.approx(-10) and receipt['paths']['B->A']['receiver_noise']
    assert held['channels']['B->A']['noise_key'] == control['channels']['B->A']['noise_key']
    heard = sorted(tuple(x) for k in ('C->A', 'D->A') for x in receipt['paths'][k]['heard'])
    assert held['occupied_s'][0][0] == round((heard[0][0]-held['anchor_sample'])/RATE, 4) >= 0
    assert [c['endpoint'] for c in held['commands']][:2] == ['C', 'C'] and held['commands'][0]['command'] == 'CONNECT'
    assert held['keyings_s']['C'] and held['keyings_s']['D'] and held['linked_s']['C'] is not None
    # Both detecting pairs wait for the same silence and key together: A's deferral meets C's.
    assert held['first_keyup_s']['A'] == held['keyings_s']['C'][1][0] == 2.1 and held['overlap_s']['A'] > 0
    assert dict(t_s=2.1, endpoint='A', kind='busy-off', line='BUSY OFF') in held['status']
    assert deaf['first_keyup_after_call_s'] == 0 and deaf['occupied_s'] == [[.0497, 2.3103]] and deaf['overlap_s']['A'] > .3
    assert bad['verdict'] == 'differs' and 'interferer is silent' in good['reason']


def test_peer_free_a_louder_live_occupant_leaves_the_wanted_path_as_in_the_clear_rows(tmp_path):
    body = plan(tmp_path, sirs=(-10.,), occupant=('vara', 'fixture'))
    row = run_case(tmp_path, body, 'before-call-live--10dB')
    control = run_case(tmp_path, body, 'before-call-clear')
    for name in ('A->B', 'B->A'):
        assert row['channels'][name]['noise_path'] == name and row['channels'][name]['gain_db'] == 0
        assert row['channels'][name]['noise_key'] == control['channels'][name]['noise_key']
    assert row['interferer_receipt']['paths']['C->A']['gain_db'] == pytest.approx(10)
    assert not row['interferer_receipt']['paths']['C->A']['receiver_noise']


def test_peer_free_an_occupant_whose_adapter_names_only_a_and_b_is_refused(tmp_path):
    def resolver(protocol, kit):
        entry = ready()
        if kit == 'pair-only':
            entry['descriptor'] = dict(entry['descriptor'], worker=dict(kind='mercury-sample-ipc', clock_contract='staged-sample/1'))
        return entry
    with pytest.raises(ValueError, match='occupant vara:pair-only: its adapter names only stations A and B'):
        ca.build([('vara', 'fixture')], seed=SEED, directory=tmp_path/'p', occupant=('vara', 'pair-only'), resolver=resolver)


def write(root, body):
    root.mkdir(exist_ok=True)
    (root/'plan.json').write_text(json.dumps(body))


def test_peer_free_run_writes_rows_verdicts_and_a_summary(tmp_path):
    root = tmp_path/'run'
    body = ca.build([('vara', 'fixture'), ('bench-fixture', 'tone')], seed=SEED, directory=root, sirs=(10.,), timing=SHORT,
                    resolver=lambda p, k: dict(applicable=False, reason='its adapter does not run on the staged sample clock')
                    if k == 'tone' else ready())
    write(root, body)
    only = ['before-call-clear', 'before-call-cw-+10dB']
    assert ca.run(root, only=only, report=lambda line: None, **hooks()) == 1
    result = json.loads((root/'result-000.json').read_text())
    rows = {r['id']: r for r in result['stations'][0]['scenarios']}
    assert rows['before-call-cw-+10dB']['verdict'] == 'differs'
    assert rows['mid-session-clear'] == dict(id='mid-session-clear', outcome='not-run', verdict='not-shown',
                                             requirement=None, reason='not run')
    assert not result['stations'][1]['applicable']
    summary = (root/'summary.txt').read_text().splitlines()
    assert 'bench-fixture:tone: inapplicable, its adapter does not run on the staged sample clock' in summary
    assert '  mid-session-clear: not run' in summary and any(l.startswith('  before-call-cw-+10dB: differs') for l in summary)
    assert ca.run(root, only=only, report=lambda line: None, **hooks(detector=True)) == 1
    assert len(list((root/'vara-fixture'/'before-call-clear').glob('[0-9]*'))) == 1


@pytest.mark.parametrize('edit, message', [
    (lambda b: b.update(code_sha256='0'*64), 'channel_access.py changed'),
    (lambda b: b['timing'].pop('gap_s'), 'timing or channel'),
    (lambda b: b['channel'].update(extra=1), 'timing or channel'),
])
def test_peer_free_run_refuses_a_plan_this_code_would_not_carry_out(tmp_path, edit, message):
    root = tmp_path/'run'
    body = {k: v for k, v in plan(tmp_path).items() if k != 'plan_sha256'}
    edit(body)
    write(root, body | dict(plan_sha256=ca.digest(body)))
    with pytest.raises(ValueError, match=message):
        ca.run(root, report=lambda line: None)
    write(root, body | dict(plan_sha256='0'))
    with pytest.raises(ValueError, match='changed after'):
        ca.run(root, report=lambda line: None)


def test_peer_free_a_changed_capture_affects_only_capture_rows(tmp_path):
    root = tmp_path/'run'
    capture = capture_file(tmp_path/'c.f64le', 1, 4, 8)
    body = ca.build([('vara', 'fixture')], seed=SEED, directory=root, sirs=(10.,), timing=SHORT, capture=capture,
                    resolver=lambda p, k: ready())
    write(root, body)
    capture.write_bytes(capture.read_bytes()[::-1])
    assert ca.run(root, only=['before-call-cw-+10dB', 'before-call-capture-+10dB'], report=lambda line: None, **hooks()) == 1
    rows = {r['id']: r for r in json.loads((root/'result-000.json').read_text())['stations'][0]['scenarios']}
    assert rows['before-call-cw-+10dB']['outcome'] == 'ok'
    assert rows['before-call-capture-+10dB']['outcome'] == 'source-mismatch'
    assert 'differs from sha256' in rows['before-call-capture-+10dB']['detail']
    capture.unlink()
    row = ca.scenario(body, body['stations'][0], body['stations'][0]['scenarios'][-1], tmp_path/'again', **hooks())
    assert row['outcome'] == 'source-mismatch'


def test_peer_free_the_command_line_plans_through_the_real_resolver(tmp_path, capsys):
    # No registered kit can be called without a prepared implementation; the tone signal fixture takes the
    # real resolver's refusal through the plan and run commands.
    out = tmp_path/'cli'
    assert ca.main(['plan', '--station', 'bench-fixture:tone', '--sir', '5', '--out', str(out)]) == 0
    assert 'bench-fixture:tone: inapplicable, its adapter does not run on the staged sample clock' in capsys.readouterr().out
    assert ca.main(['run', str(out)]) == 0
    assert (out/'summary.txt').read_text() == 'bench-fixture:tone: inapplicable, its adapter does not run on the staged sample clock\n'
    assert ca.main(['plan', '--station', 'bench-fixture:tone', '--sir', '5', '--sir', '5', '--out', str(tmp_path/'x')]) == 2


def test_peer_free_channel_access_is_a_listed_command():
    from pathlib import Path
    here = Path(ca.__file__).parent
    for name in ('cli.py', 'console.py'):
        assert 'channel-access' in (here/name).read_text()
    assert 'channel_access_checks.py' in (here/'interop_kit.py').read_text()
    with pytest.raises(SystemExit):
        ca.main(['plan', '--help'])
