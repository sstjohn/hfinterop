# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Multi-station channels against fixture tone stations."""
from dataclasses import replace
from functools import partial
import json

import numpy as np
import pytest

import multi_station as ms
from interop_channel import RATE, Channel, ChannelSpec, Duplex, Network
from sweep_runner import SampleClock, station_calls

SEED = '0123456789abcdef0123456789abcdef'
BURSTS = dict(call=RATE//2, answer=RATE//4, data=RATE//2, bye=RATE//10)


def path(direction='A->B', **kw):
    values = dict(model='awgn/1', root_seed_hex=SEED, realization_group='multi/1', direction=direction, snr_db=20.,
                  receive_gain=.25, headroom_profile='fixed-rx-quarter/1', horizon_samples=RATE*20)
    return ChannelSpec(**values | kw)


def tone(hz, seconds, start=0.):
    t = np.arange(round(seconds*RATE))/RATE
    return np.where(t >= start, .12*np.sqrt(2)*np.sin(2*np.pi*hz*t), 0.)


def drive(network, signals):
    heard = [[] for _ in network.stations]
    for at in range(0, len(signals[0]), 480):
        for out, x in zip(heard, network.advance(*(s[at:at+480] for s in signals))):
            out.append(x)
    return [np.concatenate(h) for h in heard]


class Tone:
    """A tone station: CONNECT sends a call burst its peer answers; SEND bytes travel in one data burst and reach
    the peer when it ends; DISCONNECT sends a short burst that takes both down. Each station has its own tone."""
    sample_quantum, host_pipe, initial_commands = 1, False, ()

    def __init__(self, descriptor, cell, side, root, emit, *, link):
        self.side, self.emit, self.link = side, emit, link
        self.call, self.remote = station_calls(cell, side)
        self.hz = 600+300*'ABCDEFGHIJ'.index(side)
        self.got, self.data = bytearray(), bytearray()
        self.connected_sample = self.disconnected_sample = self.terminal_type = self.next_event = None
        self.cleanup_status = 'ok'
        self.want, self.left, self.sending = [], 0, None
        link[self.call] = self

    def command(self, command, at):
        if command == 'CONNECT':
            self.want.append(('call', at))
        elif command.startswith('SEND '):
            self.data.extend(bytes.fromhex(command[5:]))
            if not any(w == 'data' for w, _ in self.want):
                self.want.append(('data', at))
        elif command == 'DISCONNECT':
            self.want.append(('bye', at))

    def stage(self, stage, at, samples=None):
        pass

    def barrier(self, at):
        pass

    def pull_tx(self, count, at):
        if not self.left and self.want and self.want[0][1] <= at:
            self.sending = self.want.pop(0)[0]
            self.left = BURSTS[self.sending]
        n = min(count, self.left)
        out = np.zeros(count)
        out[:n] = .12*np.sqrt(2)*np.sin(2*np.pi*self.hz*np.arange(at, at+n)/RATE)
        self.left -= n
        if n and not self.left:
            self.finished(at+n)
        return out

    def finished(self, at):
        peer = self.link[self.remote]
        if self.sending == 'call':
            peer.want.append(('answer', at))
        elif self.sending == 'answer':
            for end in (self, peer):
                end.connected_sample = at
        elif self.sending == 'data':
            peer.got.extend(self.data)
            self.data.clear()
        elif self.sending == 'bye':
            for end in (self, peer):
                end.disconnected_sample = at
        self.sending = None

    def close(self):
        pass


def ready(protocol, kit):
    descriptor = dict(status='ready', worker=dict(kind='staged-pipe', clock_contract='staged-sample/1'), bandwidths_hz=[500])
    return dict(applicable=True, reason=None, descriptor=descriptor, bandwidth_hz=500)


def declaration(**kw):
    return dict(seconds=8, stations=dict(A='vara:fixture', B='vara:fixture', C='vara:fixture', D='vara:fixture'),
                sessions=[dict(caller='A', called='B', at_s=.5, bytes=300), dict(caller='C', called='D', at_s=.5, bytes=200)]) | kw


def run(tmp_path, body):
    link = {}
    folder = tmp_path/f'run-{len(list(tmp_path.glob("run-*")))}'
    return ms.execute(body, folder, make_endpoint=lambda cell, descriptor: partial(Tone, link=link), revalidate=lambda cell: None)


def test_peer_free_a_receiver_hears_the_sum_of_its_paths_against_one_noise():
    a, c = tone(1000, 3), tone(1800, 3, start=1)
    network = Network('ABC', {('A', 'B'): path(), ('C', 'B'): path(snr_db=14.), ('B', 'A'): path(), ('A', 'C'): path()})
    heard = drive(network, [a, np.zeros(len(a)), c])[1]
    ab, cb, alone = Channel(path('A->B')), Channel(path('C->B', snr_db=14., noise_enabled=False)), Channel(path('C->B', snr_db=14.))
    signal, noise, other, reference = [], [], [], []
    for at in range(0, len(a), 480):
        signal.append(ab.process(a[at:at+480]))
        noise.append(ab.last_noise)
        other.append(cb.process(c[at:at+480])*10**(-6/20))
        alone.process(c[at:at+480])
        reference.append((alone.last_signal, alone.last_noise))
    assert np.array_equal(heard, np.concatenate(signal)+np.concatenate(other))
    # C's SNR at B is the SNR the same path has as the only path into B.
    power = lambda x: np.mean(np.concatenate(x)[RATE+4800:]**2)
    snr = 10*np.log10(power(other)/power(noise))
    assert abs(snr-10*np.log10(power([s for s, _ in reference])/power([n for _, n in reference]))) < .2
    receipt = network.receipt()
    assert receipt['receivers']['B']['noise_path'] == 'A->B' and receipt['paths']['C->B']['gain_db'] == pytest.approx(-6)
    assert receipt['topology'] == {'A': {'B': receipt['topology']['A']['B'], 'C': receipt['topology']['A']['C']},
                                   'B': {'A': receipt['topology']['B']['A'], 'C': 'none'},
                                   'C': {'A': 'none', 'B': receipt['topology']['C']['B']}}
    assert receipt['topology']['C']['B']['direction'] == 'C->B' and receipt['topology']['C']['B']['snr_db'] == 14.


def test_peer_free_the_strongest_path_carries_the_noise_and_no_path_is_lifted():
    network = Network('ABC', {('A', 'B'): path(snr_db=10.), ('C', 'B'): path(snr_db=25.), ('B', 'A'): path(), ('B', 'C'): path()})
    receipt = network.receipt()
    assert receipt['receivers']['B']['noise_path'] == 'C->B' and receipt['paths']['A->B']['gain_db'] == pytest.approx(-15)
    assert receipt['paths']['C->B']['gain_db'] == 0 and receipt['paths']['C->B']['receiver_noise']
    tie = Network('ABC', {('A', 'B'): path(), ('C', 'B'): path(), ('B', 'A'): path(), ('B', 'C'): path()})
    assert tie.receipt()['receivers']['B']['noise_path'] == 'A->B'


def test_peer_free_every_path_has_its_own_realisation():
    fading = dict(model='watterson-flutter/1')
    paths = {(i, j): path(**fading) for i in 'ABC' for j in 'ABC' if i != j}
    network = Network('ABC', paths)
    keys = [c.noise_key for c in network.paths.values()] + [k for c in network.paths.values() for t in c.taps for k in t.keys.values()]
    assert len(keys) == len(set(keys)) == 6+6*2*2
    taps = {k: c.taps[0].samples(0, RATE*4) for k, c in network.paths.items()}
    for (p, x) in taps.items():
        for (q, y) in taps.items():
            if p < q:
                assert abs(np.corrcoef(x.real, y.real)[0, 1]) < .3, (p, q)
    # A third station that stays silent leaves the other paths' samples untouched.
    a = tone(1000, 1)
    alone = Network('AB', {('A', 'B'): path(**fading), ('B', 'A'): path(**fading)})
    assert np.array_equal(drive(network, [a, 0*a, 0*a])[1], drive(alone, [a, 0*a])[1])


def test_peer_free_two_stations_on_a_network_match_the_duplex_sample_for_sample():
    forward = path(model='watterson-poor-midlat/1', offset_hz=7., snr_db=12.)
    reverse = replace(forward, direction='B->A', snr_db=18., offset_hz=-3.)
    pair, network = Duplex(forward, reverse, staged=True), Network('AB', {('A', 'B'): forward, ('B', 'A'): reverse})
    a, b = tone(1000, 2), tone(1700, 2, start=.5)
    for at in range(0, len(a), 480):
        assert all(np.array_equal(x, y) for x, y in zip(pair.advance(a[at:at+480], b[at:at+480]),
                                                        network.advance(a[at:at+480], b[at:at+480])))
    assert pair.ab.receipt()['levels'] == network.paths['A', 'B'].receipt()['levels']


def test_peer_free_a_hidden_terminal_reaches_one_station_and_not_the_other():
    paths = {(i, j): path() for i in 'ABC' for j in 'ABC' if i != j and {i, j} != {'A', 'C'}}
    network = Network('ABC', paths)
    c = tone(1800, 2, start=.5)
    heard = drive(network, [0*c, 0*c, c])
    quiet = drive(Network('ABC', paths), [0*c, 0*c, 0*c])
    assert np.array_equal(heard[0], quiet[0]) and not np.array_equal(heard[1], quiet[1])
    assert network.heard_spans('A') == {'B': []} and network.heard_spans('B')['C'][0][0] > RATE//2
    assert network.topology['C']['A'] == network.topology['A']['C'] == 'none'


@pytest.mark.parametrize('paths, message', [
    ({('A', 'B'): path()}, 'station A hears no other station'),
    ({('A', 'B'): path(), ('B', 'A'): path(), ('A', 'D'): path()}, 'two different declared stations'),
    ({('A', 'B'): path(), ('B', 'A'): path(), ('C', 'B'): path(receive_gain=.5, headroom_profile='nominal/1'), ('B', 'C'): path()},
     'every path into B'),
    ({('A', 'B'): path(schema='hfinterop.channel/1'), ('B', 'A'): path(direction='B->A')}, None),
])
def test_peer_free_networks_refuse_paths_they_cannot_honour(paths, message):
    stations = sorted({s for pair in paths for s in pair} - {'D'}) or ['A', 'B']
    if message is None:
        Network(stations, paths)
        return
    with pytest.raises(ValueError, match=message):
        Network(stations, paths)


def test_peer_free_the_sample_clock_runs_every_station_and_keeps_each_keying():
    plan = ms.build(declaration(), seed=SEED, resolver=ready)
    link = {}
    ends = {side: Tone(None, ms.station_cell(plan, side), side, None, None, link=link) for side in 'ABCD'}
    records = []
    clock = SampleClock(ends, ms.network(plan), record=lambda *s: records.append(s))
    clock.command('A', 'CONNECT', 0)
    clock.command('C', 'CONNECT', 0)
    while clock.now < RATE:
        clock.step(RATE)
    assert all(len(r) == 9 for r in records) and ends['B'].connected_sample == ends['D'].connected_sample
    assert [e.call for e in ends.values()] == ['N0CALL', 'N1CALL', 'N2CALL', 'N3CALL']
    assert [e.remote for e in ends.values()] == ['N1CALL', 'N0CALL', 'N3CALL', 'N2CALL']


def test_peer_free_a_run_records_keyings_deliveries_and_collisions_as_heard(tmp_path):
    hidden = {'C->A': 'none', 'A->C': 'none', 'D->A': 'none', 'A->D': 'none', 'C->B': {'snr_db': 12}}
    body = ms.build(declaration(paths=hidden), seed=SEED, resolver=ready)
    result = run(tmp_path, body)
    assert result['outcome'] == 'ok', result['detail']
    assert [s['outcome'] for s in result['sessions']] == ['delivered', 'delivered']
    assert [s['delivered_bytes'] for s in result['sessions']] == [300, 200]
    assert result['sessions'][0]['called_s'] == .5 and result['sessions'][0]['closed_s'] is not None
    assert {k: len(v['keyings_s']) for k, v in result['stations'].items()} == dict(A=2, B=1, C=2, D=1)
    assert set(result['heard_s']['A']) == {'B'} and set(result['heard_s']['B']) == {'A', 'C', 'D'}
    assert result['collisions_s']['A'] == {}
    assert result['collisions_s']['B']['A+C'] > .4 and result['collisions_s']['C']['B+D'] >= 0
    assert result['paths']['C->B']['gain_db'] == pytest.approx(-8) and result['receivers']['B']['noise_path'] == 'A->B'
    assert result['topology']['C']['A'] == 'none' and result['topology']['C']['B']['snr_db'] == 12
    summary = ms.text(body, result)
    assert '  C     none     12      -     20' in summary and 'at B: A+C' in summary


def test_peer_free_a_corrupt_delivery_and_a_missing_link_are_told_apart(tmp_path):
    body = ms.build(declaration(sessions=[dict(caller='A', called='B', at_s=.5, bytes=300),
                                          dict(caller='C', called='D', at_s=7.9, bytes=200)], seconds=8), seed=SEED, resolver=ready)
    link = {}

    class Garbling(Tone):
        def finished(self, at):
            if self.sending == 'data':
                self.data[0] ^= 1
            super().finished(at)
    result = ms.execute(body, tmp_path/'r', make_endpoint=lambda cell, d: partial(Garbling, link=link), revalidate=lambda cell: None)
    assert [s['outcome'] for s in result['sessions']] == ['corrupt', 'no-link']
    assert result['sessions'][0]['delivered_bytes'] is None


def test_peer_free_plans_and_runs_are_deterministic(tmp_path):
    first, again = ms.build(declaration(), seed=SEED, resolver=ready), ms.build(declaration(), seed=SEED, resolver=ready)
    assert first == again and first['plan_sha256'] == ms.digest({k: v for k, v in first.items() if k != 'plan_sha256'})
    reordered = declaration(stations=dict(D='vara:fixture', C='vara:fixture', B='vara:fixture', A='vara:fixture'))
    assert ms.build(reordered, seed=SEED, resolver=ready)['plan_sha256'] == first['plan_sha256']
    assert ms.build(declaration(), seed='f'*32, resolver=ready)['plan_sha256'] != first['plan_sha256']
    assert ms.build(declaration(seed='f'*32), seed=SEED, resolver=ready)['root_seed'] == 'f'*32
    one, two = run(tmp_path, first), run(tmp_path, first)
    assert one == two and len(one['audio_sha256']) == 8


@pytest.mark.parametrize('change, message', [
    (dict(stations=dict(A='vara:fixture')), 'stations are A, B, C'),
    (dict(stations=dict(A='vara:fixture', C='vara:fixture')), 'stations are A, B, C'),
    (dict(stations=dict(A='vara', B='vara:fixture')), 'PROTOCOL:KIT'),
    (dict(sessions=[dict(caller='A', called='B', at_s=.5, bytes=1)]), 'have no session'),
    (dict(sessions=[dict(caller='A', called='B', at_s=.5, bytes=1), dict(caller='B', called='C', at_s=1, bytes=1)]), 'one session'),
    (dict(sessions=[dict(caller='A', called='A', at_s=.5, bytes=1)]), 'between two declared stations'),
    (dict(sessions=[dict(caller='A', called='B', at_s=9, bytes=1), dict(caller='C', called='D', at_s=1, bytes=1)]), 'within the run'),
    (dict(paths={'A->E': 'none'}), 'between two declared stations'),
    (dict(paths={'A->B': {'direction': 'B->A'}}), 'path fields'),
    (dict(paths={'C->B': {'receive_gain': .5}}), 'every path into B'),
    (dict(paths={'A->B': 'none', 'C->B': 'none', 'D->B': 'none'}), 'station B hears no other station'),
    (dict(front_end=dict(E='ideal/1')), 'front_end maps stations A, B, C, D'),
    (dict(extra=1), 'unknown declaration fields'),
])
def test_peer_free_declarations_are_checked_at_plan_time(change, message):
    with pytest.raises(ValueError, match=message):
        ms.build(declaration(**change), seed=SEED, resolver=ready)


def test_peer_free_inapplicable_kits_are_refused_by_name(monkeypatch):
    import sweep_backends
    staged = dict(status='ready', reason=None, bandwidths_hz=[500, 2300], worker=dict(kind='ardop-pipe', clock_contract='staged-sample/1'))
    monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, kit, surface: staged)
    assert ms.resolve('ardop1', 'ardopcf')['applicable'] and ms.resolve('ardop1', 'ardopcf')['bandwidth_hz'] == 2300
    for worker, reason in ((dict(kind='mercury-sample-ipc', clock_contract='staged-sample/1'), 'names only stations A and B'),
                           (dict(kind='staged-pipe', clock_contract='staged-sample/1', protocol='pactor'), 'names only stations A and B'),
                           (dict(kind='staged-pipe'), 'staged sample clock')):
        monkeypatch.setattr(sweep_backends, 'resolve', lambda protocol, kit, surface: dict(staged, worker=worker))
        assert reason in ms.resolve('x', 'y')['reason']
    with pytest.raises(ValueError, match=r'station A \(vara:fixture\) is inapplicable'):
        ms.build(declaration(), seed=SEED)


def test_peer_free_front_ends_sit_at_each_station_seam(tmp_path):
    body = ms.build(declaration(front_end=dict(C='ssb-narrow/1', D={'profile': 'data-wide/1', 'turnaround_ms': 0})),
                    seed=SEED, resolver=ready)
    assert set(body['front_end']['stations']) == {'C', 'D'}
    result = run(tmp_path, body)
    assert result['outcome'] == 'ok' and set(result['front_end']['applied']) == {'C', 'D'}
    assert result['front_end']['applied']['C']['keyings'] == len(result['stations']['C']['keyings_s'])


EXAMPLE = """seconds = 60
[channel]
snr_db = 20
[stations]
A = "vara:fixture"
B = "vara:fixture"
C = "vara:fixture"
D = "vara:fixture"
[[sessions]]
caller = "A"
called = "B"
at_s = 2
bytes = 512
[[sessions]]
caller = "C"
called = "D"
at_s = 3
bytes = 512
[paths]
"C->A" = "none"
"A->C" = "none"
"C->B" = {snr_db = 10}
"""


def test_peer_free_the_command_line_plans_and_runs(tmp_path, capsys, monkeypatch):
    toml = tmp_path/'four.toml'
    toml.write_text(EXAMPLE)
    monkeypatch.setattr(ms, 'resolve', ready)
    assert ms.main(['plan', str(toml), '--seed', SEED, '--out', str(tmp_path/'run')]) == 0
    plan = json.loads((tmp_path/'run'/'plan.json').read_text())
    assert plan['topology']['C']['A'] == 'none' and plan['topology']['C']['B']['snr_db'] == 10
    assert plan['root_seed'] == SEED and [s['caller'] for s in plan['sessions']] == ['A', 'C']
    with pytest.raises(SystemExit):
        ms.main(['plan', str(toml), '--out', str(tmp_path/'run')])
    execute, link = ms.execute, {}
    monkeypatch.setattr(ms, 'execute', lambda plan, directory: execute(
        plan, directory, make_endpoint=lambda cell, descriptor: partial(Tone, link=link), revalidate=lambda cell: None))
    assert ms.main(['run', str(tmp_path/'run')]) == 0
    assert 'A->B: delivered, 512/512 bytes' in (tmp_path/'run'/'summary.txt').read_text()
    assert ms.main(['run', str(tmp_path/'run')]) == 2 and 'already has a result' in capsys.readouterr().err
    toml.write_text(EXAMPLE.replace('"none"', '"nowhere"'))
    assert ms.main(['plan', str(toml), '--out', str(tmp_path/'bad')]) == 2


def test_peer_free_multi_station_is_a_listed_command():
    from pathlib import Path
    here = Path(ms.__file__).parent
    for name in ('cli.py', 'console.py'):
        assert 'multi-station' in (here/name).read_text()
    assert 'multi_station_checks.py' in (here/'interop_kit.py').read_text()


def test_peer_free_a_session_between_two_kits_passes_the_real_revalidation(tmp_path, monkeypatch):
    import sweep_backends
    from sweep_runner import station_kit

    def resolve(protocol, kit, surface, receipt=None):
        return dict(status='ready', reason=None, bandwidths_hz=[500], build=kit,
                    worker=dict(kind='staged-pipe', clock_contract='staged-sample/1'))
    monkeypatch.setattr(sweep_backends, 'resolve', resolve)
    body = ms.build(declaration(stations=dict(A='vara:one', B='vara:two', C='vara:two', D='vara:one')), seed=SEED)
    link = {}
    result = ms.execute(body, tmp_path/'r', make_endpoint=lambda cell, descriptor: partial(Tone, link=link))
    assert result['outcome'] == 'ok', result['detail']
    assert [s['outcome'] for s in result['sessions']] == ['delivered', 'delivered']
    cell = ms.station_cell(body, 'D')
    assert (cell['a'], cell['b']) == ('two', 'one') and station_kit(cell, 'D') == 'one'
    assert station_kit(ms.station_cell(body, 'C'), 'C') == 'two'


def test_peer_free_reverse_paths_mirror_the_oscillator_as_a_duplex_does():
    body = ms.build(declaration(stations=dict(A='vara:fixture', B='vara:fixture'), sessions=[dict(caller='A', called='B', at_s=.5, bytes=1)],
                                channel=dict(model='watterson-moderate/1', offset_hz=5., drift_hz_per_s=.001, phase0_rad=.5)),
                    seed=SEED, resolver=ready)
    assert body['paths']['B']['A']['offset_hz'] == -5. and body['paths']['A']['B']['offset_hz'] == 5.
    pair = Duplex(ms.path_spec(body, 'A', 'B', body['paths']['A']['B']), staged=True)
    network = ms.network(body)
    a, b = tone(1000, 2), tone(1700, 2)
    for at in range(0, len(a), 480):
        assert all(np.array_equal(x, y) for x, y in zip(pair.advance(a[at:at+480], b[at:at+480]),
                                                        network.advance(a[at:at+480], b[at:at+480])))


@pytest.mark.parametrize('change', [dict(channel='x'), dict(channel=dict(snr_db='x')), dict(channel=dict(signal_band_hz=5)),
                                    dict(sessions='x'), dict(paths={'C->B': {'snr_db': None}})])
def test_peer_free_malformed_declarations_are_refused_with_a_message(change, tmp_path, capsys, monkeypatch):
    with pytest.raises(ValueError, match='malformed declaration'):
        ms.build(declaration(**change), seed=SEED, resolver=ready)
    monkeypatch.setattr(ms, 'resolve', ready)
    (tmp_path/'d.json').write_text(json.dumps(declaration(**change)))
    assert ms.main(['plan', str(tmp_path/'d.json'), '--out', str(tmp_path/'p')]) == 2
    assert 'malformed declaration' in capsys.readouterr().err


def test_peer_free_the_wall_limit_is_the_bench_s_own_outcome(tmp_path):
    result = run(tmp_path, ms.build(declaration(wall_s=1e-9), seed=SEED, resolver=ready))
    assert result['outcome'] == 'wall-limit' and 'wall-clock limit' in result['detail']


@pytest.mark.parametrize('suspended', [False, True])
def test_peer_free_a_watchdog_across_a_host_suspension_is_its_own_outcome(tmp_path, monkeypatch, suspended):
    from interop_ipc import HostSuspended
    def stalled(*args, **kwargs):
        raise (HostSuspended if suspended else TimeoutError)('adapter did not reply')
    monkeypatch.setattr(ms, 'Run', stalled)
    result = run(tmp_path, ms.build(declaration(), seed=SEED, resolver=ready))
    assert result['outcome'] == ('host-suspended' if suspended else 'ipc-watchdog')


def test_peer_free_bytes_arriving_as_the_link_drops_are_delivered(tmp_path):
    body = ms.build(declaration(), seed=SEED, resolver=ready)
    link = {}

    class Abrupt(Tone):
        def finished(self, at):
            data = self.sending == 'data'
            super().finished(at)
            if data:
                for end in (self, self.link[self.remote]):
                    end.disconnected_sample = at
    result = ms.execute(body, tmp_path/'r', make_endpoint=lambda cell, d: partial(Abrupt, link=link), revalidate=lambda cell: None)
    assert [s['outcome'] for s in result['sessions']] == ['delivered', 'delivered']
    assert all(s['dropped_s'] is None and s['delivered_s'] == s['closed_s'] for s in result['sessions'])


def test_peer_free_a_leftover_run_directory_is_refused_by_name(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(ms, 'resolve', ready)
    (tmp_path/'d.json').write_text(json.dumps(declaration()))
    assert ms.main(['plan', str(tmp_path/'d.json'), '--seed', SEED, '--out', str(tmp_path/'p')]) == 0
    (tmp_path/'p'/'run').mkdir()
    capsys.readouterr()
    assert ms.main(['run', str(tmp_path/'p')]) == 2
    assert 'left from a run that did not finish' in capsys.readouterr().err
