# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""hf staged endpoint contracts; peer-free tests drive a scripted kernel."""
import io
import json
import os
import struct
import numpy as np
import pytest


class ScriptedKernel:
    """Kernel stand-in: one fragment ahead, like the sample-clock driver."""
    def __init__(self, script=()):
        self.calls, self.events, self.fragments = [], [], []
        self.ahead = (False, None, np.zeros(64, dtype=np.int16))
        self.script = dict(script)
        self.clock = 0

    def step(self, rx):
        rx = np.asarray(rx, dtype=np.int16)
        assert len(rx) in (0, 64)
        if len(rx):
            out = self.ahead[2]
            self.fragments.append(rx)
            self.clock += 64
            n = len(self.fragments)
            self.ahead = self.script.get(('ahead', n), (False, None, np.zeros(64, dtype=np.int16)))
            self.events.extend((self.clock, *e) for e in self.script.get(('events', n), ()))
            return out
        return np.zeros(0, dtype=np.int16)

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        return lambda *args, **kw: self.calls.append((name, args, kw))

    def close(self):
        return 0


def owner(script=()):
    from hf.staged import PipeOwner
    return PipeOwner(None, 'N0CALL', 'N1CALL', kernel=ScriptedKernel(script))


def ask(o, line, samples=None):
    stream = io.BytesIO(b'' if samples is None else np.asarray(samples, '<f8').tobytes())
    events, pcm = o.request(line, stream)
    return events.decode().splitlines(), np.frombuffer(pcm, '<f8')


def boundary(o, at, rx):
    out = []
    for stage in ('COMPLETE', 'TX-COMPLETE'):
        out += ask(o, f'STAGE {at} {stage} 0')[0]
    return out + ask(o, f'STAGE {at} RX {len(rx)}', rx)[0]


def settle(o, at):
    return [e for stage in ('HOST', 'TIMERS') for e in ask(o, f'STAGE {at} {stage} 0')[0]] + ask(o, f'BARRIER {at}')[0]


def interval(o, at, rx):
    """One shared-clock round: completion stages and RX, then host stage, timers and barrier."""
    return boundary(o, at, rx) + settle(o, at)


def test_peer_free_station_starts_standby_with_peer_tones_and_no_key_delay():
    o = owner()
    names = [(n, a, k) for n, a, k in o.kernel.calls]
    assert names == [('set_pactor', ('N1CALL', 'N0CALL'), dict(txdelay_ms=0)), ('pactor_standby', (), {}),
                     ('set_fsk', (1600, 1400), {}), ('pactor_standby', (), {})]


def test_peer_free_barrier_names_next_fragment_edge_and_tx_stays_inside_it():
    o = owner()
    events = interval(o, 0, [])
    assert events[-1] == 'BARRIER-ACK 0 384'
    with pytest.raises(ValueError, match='fragment'):
        ask(o, 'TX 0 385')
    _, pcm = ask(o, 'TX 0 137')
    assert len(pcm) == 137 and not pcm.any()
    assert interval(o, 137, np.zeros(137))[-1] == 'BARRIER-ACK 137 384'


def test_peer_free_rx_feeds_whole_native_fragments_regardless_of_split():
    from hf.staged import FRAGMENT
    rng = np.random.default_rng(7)
    bus = rng.normal(0, .1, 3 * FRAGMENT)
    fragments = {}
    for split in (FRAGMENT, 137):
        o = owner()
        interval(o, 0, [])
        at = 0
        while at < len(bus):
            n = min(split, (at // FRAGMENT + 1) * FRAGMENT - at)
            ask(o, f'TX {at} {n}')
            at += n
            interval(o, at, bus[at - n:at])
        fragments[split] = np.concatenate(o.kernel.fragments)
        assert len(o.kernel.fragments) == 3
    np.testing.assert_array_equal(fragments[FRAGMENT], fragments[137])


def test_peer_free_tx_is_the_announced_fragment_at_calibrated_level():
    from hf.staged import FRAGMENT, GAIN
    from single_impl.audio import Convert
    tone = np.rint(32767 * np.sin(2 * np.pi * 1400 / 8000 * np.arange(64))).astype(np.int16)
    o = owner({('ahead', 1): (True, 0, tone)})
    interval(o, 0, [])
    ask(o, f'TX 0 {FRAGMENT}')
    events = interval(o, FRAGMENT, np.zeros(FRAGMENT))
    assert 'HFTX-KEY {"key": 384, "start": 384}' in events
    _, pcm = ask(o, f'TX {FRAGMENT} {FRAGMENT}')
    up = Convert()
    up.up(np.zeros(64))
    np.testing.assert_array_equal(pcm, up.up(tone / 32768) * GAIN)
    assert abs(np.sqrt(np.mean(pcm[-120:] ** 2)) - .12) < .01


def test_peer_free_key_start_and_completion_come_from_l1_announcements():
    from hf.staged import FRAGMENT
    script = {('ahead', 1): (True, 1000, np.zeros(64, dtype=np.int16)),
              ('ahead', 2): (True, 0, np.zeros(64, dtype=np.int16))}
    o = owner(script)
    interval(o, 0, [])
    seen = []
    for k in range(3):
        ask(o, f'TX {k * FRAGMENT} {FRAGMENT}')
        seen += interval(o, (k + 1) * FRAGMENT, np.zeros(FRAGMENT))
    assert [e for e in seen if e.startswith(('HFTX', 'TX-COMPLETE'))] == [
        'HFTX-KEY {"key": 384, "start": 432}',
        'TX-COMPLETE {"key": 384, "start": 432, "unkey": 1152}']


def test_peer_free_host_commands_reach_the_kernel_at_fragment_edges():
    from hf.staged import FRAGMENT
    o = owner()
    interval(o, 0, [])
    ask(o, 'TX 0 200')
    boundary(o, 200, np.zeros(200))
    assert ask(o, 'HOST 200 0 CONNECT')[0] == ['HOST-ACK 200 0']
    settle(o, 200)
    assert len(o.kernel.calls) == 4
    ask(o, f'TX 200 {FRAGMENT - 200}')
    boundary(o, FRAGMENT, np.zeros(FRAGMENT - 200))
    ask(o, f'STAGE {FRAGMENT} HOST 0')
    assert o.kernel.calls[4][0] == 'pactor_arq'
    o, _ = connected_owner()
    for sequence, line in enumerate(('SEND 4142', 'OVER', 'BREAKIN', 'DISCONNECT'), 1):
        assert ask(o, f'HOST {FRAGMENT} {sequence} {line}')[0][-1] == f'HOST-ACK {FRAGMENT} {sequence}'
    assert [(n, a) for n, a, _ in o.kernel.calls[4:]] == [
        ('pactor_arq', ()), ('transmit', (b'AB',)), ('irs', ()), ('iss', ()), ('qrt', ())]
    with pytest.raises(ValueError, match='unsupported'):
        ask(o, f'HOST {FRAGMENT} 5 ABORT')
    settle(o, FRAGMENT)
    with pytest.raises(ValueError, match='admission'):
        ask(o, f'HOST {FRAGMENT} 6 OVER')


@pytest.mark.parametrize(('kind', 'caller'), [(550, 'N0CALL N1CALL'), (551, 'N1CALL N0CALL')])
def test_peer_free_session_reports_follow_upstream_messages(kind, caller):
    from hf.staged import FRAGMENT
    script = {('events', 1): [(kind, 0, b''), (4, 0, b'HI\r'), (552, 0, b'')]}
    o = owner(script)
    interval(o, 0, [])
    ask(o, f'TX 0 {FRAGMENT}')
    events = interval(o, FRAGMENT, np.zeros(FRAGMENT))
    assert f'CONNECTED {caller} 500' in events
    assert 'DATA:' + b'HI\r'.hex() in events and 'DISCONNECTED' in events
    from hf.hfapp import NAMES
    assert {json.loads(e.split(' ', 1)[1])['type'] for e in events if e.startswith('HF-EVENT ')} <= set(NAMES.values())


def test_peer_free_tx_frame_parses_into_the_fragment_ahead():
    from hf.hfapp import Kernel, frame, TX, STEP
    k = Kernel.__new__(Kernel)
    k.events, k.clock = [], 0
    pcm = np.arange(64, dtype=np.int16)
    k.rfile = io.BytesIO(frame(TX, struct.pack('>ii', 1, 250) + pcm.tobytes()) + frame(STEP))
    k.sock = type('S', (), {'sendall': lambda self, data: None})()
    k.step(np.zeros(0))
    keyed, after, ahead = k.ahead
    assert keyed and after == 250 and (ahead == pcm).all() and k.events == []
    k.rfile = io.BytesIO(frame(TX, struct.pack('>ii', 0, 2**31 - 1) + bytes(128)) + frame(STEP))
    k.step(np.zeros(0))
    assert k.ahead[:2] == (False, None)


def test_peer_free_descriptor_is_a_staged_pipe_on_the_fragment_grid(monkeypatch):
    from hf import paths
    from interop_kit import rig
    monkeypatch.setattr(paths, 'validate', lambda: None)
    monkeypatch.setattr(paths, 'selection', lambda: dict(schema='hfinterop.hf-build/1'))
    d = paths.descriptor('pactor1')
    assert d['worker']['kind'] == 'staged-pipe' and d['worker']['host_quantum'] == 384
    assert d['worker']['protocol'] == 'pactor' and d['setting_identity'] == 'hf-p1-sampleclock-v1'
    # The clock-wide quantum stays 1: rounding every interval to 384 would
    # step a sample-exact peer past its own events.
    assert d['worker']['sample_quantum'] == 1 and not d['worker']['same_sample_rounds']
    assert d['worker']['argv'][-2:] == ['{call}', '{remote}'] and d['rig'] == rig('hf')
    assert [d['rig'][k] for k in ('settle_ms', 'tail_ms', 'recovery_ms')] == [0, 0, 0]
    with pytest.raises(ValueError):
        paths.descriptor('pactor3')


def test_peer_free_kit_is_registered():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    assert '"hf"' in (root / 'console.py').read_text()
    # Installed selftests have no pyproject.toml; the shipped C sources prove the package data.
    assert {p.suffix for p in (root / 'hf').iterdir()} >= {'.py', '.c', '.h'}


def monitor(text):
    return (5, 0, text.encode())


def connected_owner(script=()):
    """A caller whose connect report arrives with its first fragment; left open for HOST at that edge."""
    from hf.staged import FRAGMENT
    o = owner({('events', 1): [(550, 0, b'')], **dict(script)})
    boundary(o, 0, [])
    ask(o, 'HOST 0 0 CONNECT')
    settle(o, 0)
    ask(o, f'TX 0 {FRAGMENT}')
    return o, boundary(o, FRAGMENT, np.zeros(FRAGMENT))


def advance(o, edges):
    from hf.staged import FRAGMENT
    events = []
    for k in edges:
        ask(o, f'TX {k * FRAGMENT} {FRAGMENT}')
        events += interval(o, (k + 1) * FRAGMENT, np.zeros(FRAGMENT))
    return events


def test_peer_free_pactor_state_follows_the_link_and_close_ownership():
    from hf.staged import FRAGMENT
    o, events = connected_owner({('events', 2): [(556, 0, b'')], ('events', 3): [(552, 0, b'')]})
    states = [json.loads(e.split(' ', 1)[1]) for e in events if e.startswith('PACTOR-STATE ')]
    assert [s['state'] for s in states] == ['CONNECTED'] and states[0]['protocol'] == 'PACTOR-1'
    ask(o, f'HOST {FRAGMENT} 1 DISCONNECT')
    settle(o, FRAGMENT)
    events = advance(o, (1, 2))
    final = json.loads([e for e in events if e.startswith('PACTOR-STATE ')][-1].split(' ', 1)[1])
    # The QRT was requested while the peer held the link: the close is not this station's goodbye.
    assert final['state'] == 'LISTENING' and not final['goodbye_acked'] and 'DISCONNECTED' in events


def test_peer_free_flow_ledger_follows_framing_and_acknowledgement():
    from hf.staged import FRAGMENT, QUEUE
    o, _ = connected_owner({
        ('events', 2): [monitor('PACTOR: TX: C:1 DATA: "1N0CALL."\n')],
        ('events', 3): [(3, 0, b'1N0CALL\r'), monitor('PACTOR: TX: C:2 DATA: "ABCDEF"\n')],
        ('events', 4): [(3, 0, b'ABCDEF'), monitor('PACTOR: TX: C:3 DATA: "GHIJ"\n')]})
    def flow(at):
        return json.loads(ask(o, f'FLOWJSON {at}')[0][0].split(' ', 1)[1])
    with pytest.raises(ValueError, match='stale'):
        flow(0)
    assert flow(FRAGMENT)['native_free'] == QUEUE - len('1N0CALL\r')
    assert ask(o, f'HOST {FRAGMENT} 1 SEND ' + b'ABCDEFGHIJ'.hex())[0][-1] == f'HOST-ACK {FRAGMENT} 1'
    admissions = json.loads(ask(o, f'ADMISSIONS {FRAGMENT}')[0][0].split(' ', 1)[1])
    assert admissions == [dict(sample=FRAGMENT, bytes=10, sequence=1)]
    assert json.loads(ask(o, f'ADMISSIONS {FRAGMENT}')[0][0].split(' ', 1)[1]) == []
    settle(o, FRAGMENT)
    seen = []
    for k in (1, 2, 3):
        advance(o, (k,))
        state = flow((k + 1) * FRAGMENT)
        seen.append((state['host_pending'], state['native_arq'], state['confirmed']))
    # The ident packet frames none of the host bytes; acknowledgements retire them in order.
    assert seen == [(10, 0, 0), (4, 6, 0), (0, 4, 6)]
    assert state['host_pending'] + state['native_arq'] + state['native_free'] == QUEUE


def test_peer_free_send_needs_a_link_and_free_queue():
    from hf.staged import FRAGMENT, QUEUE
    o = owner()
    boundary(o, 0, [])
    with pytest.raises(ValueError, match='connected'):
        ask(o, 'HOST 0 0 SEND 41')
    o, _ = connected_owner()
    with pytest.raises(ValueError, match='free capacity'):
        ask(o, f'HOST {FRAGMENT} 1 SEND ' + bytes(QUEUE + 1).hex())


def test_peer_free_send_between_edges_is_reserved_until_the_edge():
    from hf.staged import FRAGMENT, QUEUE
    o, _ = connected_owner()
    settle(o, FRAGMENT)
    ask(o, f'TX {FRAGMENT} 100')
    boundary(o, FRAGMENT + 100, np.zeros(100))
    ask(o, f'HOST {FRAGMENT + 100} 1 SEND ' + b'XYZ'.hex())
    flow = json.loads(ask(o, f'FLOWJSON {FRAGMENT + 100}')[0][0].split(' ', 1)[1])
    assert (flow['host_reserved'], flow['host_pending'], flow['admitted']) == (3, 3, 0)
    assert flow['native_free'] == QUEUE - len('1N0CALL\r') - 3
    assert json.loads(ask(o, f'ADMISSIONS {FRAGMENT + 100}')[0][0].split(' ', 1)[1]) == []
    settle(o, FRAGMENT + 100)
    ask(o, f'TX {FRAGMENT + 100} {FRAGMENT - 100}')
    interval(o, 2 * FRAGMENT, np.zeros(FRAGMENT - 100))
    assert json.loads(ask(o, f'ADMISSIONS {2 * FRAGMENT}')[0][0].split(' ', 1)[1]) == [
        dict(sample=2 * FRAGMENT, bytes=3, sequence=1)]
    assert ('transmit', (b'XYZ',), {}) in o.kernel.calls


@pytest.mark.parametrize(('got', 'kinds'), [
    (b'1n1call\rTEXT', []),
    (b'TEXT', []),
    (b'TEXTzz', ['qrt-residue']),
    (b'1n1call\rTEXTzz', ['qrt-residue']),
    (b'TEXz', ['text-mismatch'])])
def test_peer_free_findings_annotate_past_the_ident_without_stripping(got, kinds):
    from hf.pair import findings
    rows = [[100, 'DATA:' + got[:4].hex(), None], [900, 'DATA:' + got[4:].hex(), None]]
    out = findings(rows, b'TEXT', b'1N1CALL\r', 500)
    assert [f['kind'] for f in out] == kinds
    assert all(bytes.fromhex(f['bytes']) == got[f['offset']:] for f in out)


@pytest.mark.parametrize(('got', 'ident', 'rest'), [
    (b'1n1call\rTEXT', b'1n1call\r', b'TEXT'),
    (b'TEXT', b'', b'TEXT'),
    (b'1N1CAL', b'', b'1N1CAL')])
def test_peer_free_a_leading_ident_is_set_apart_from_the_delivery(got, ident, rest):
    from hf.pair import split_ident
    assert split_ident(got, b'1N1CALL\r', b'TEXT') == (ident, rest)
    assert split_ident(b'1N1CALL\rX', b'1N1CALL\r', b'1N1CALL\rX') == (b'', b'1N1CALL\rX')


def test_peer_free_hf_is_a_pactor1_station_for_the_shared_runners(monkeypatch):
    from types import SimpleNamespace as NS
    from interop_kit import rig
    import sweep_backends
    from hf import paths
    kits = dict(hf=NS(descriptor=lambda p, s, r: dict(protocol=p, kit='hf'),
                      THROUGHPUT_CAPABILITY=paths.THROUGHPUT_CAPABILITY))
    monkeypatch.setattr(sweep_backends, 'load_kit', kits.__getitem__)
    assert sweep_backends.resolve('pactor1', 'hf', 'core-session') == dict(protocol='pactor1', kit='hf', rig=rig('hf'))
    assert sweep_backends.resolve('pactor3', 'hf', 'core-session')['status'] == 'not-applicable'
    with pytest.raises(ValueError):
        sweep_backends.resolve('pactor1', 'kestrel', 'core-session')
    capability = sweep_backends.saturation_capability('pactor1', 'hf', dict(status='ready'))
    assert capability['status'] == 'ready' and capability['semantics'] == 'aggregate-host-pending-excludes-arq/1'


def test_peer_free_mixed_pactor1_cells_are_interop_and_route_to_the_pactor_endpoint(monkeypatch):
    import interop_sweep
    import sweep_backends
    import throughput_runner
    from shrike.endpoint import Endpoint
    identities = dict(hf='hf-p1-sampleclock-v1', shrike='p1-staged-v1')
    def resolve(protocol, station, surface, receipt=None):
        return dict(status='ready', reason=None, surface='core-session', bandwidths_hz=[500],
                    setting_identity=identities[station],
                    worker=dict(kind='staged-pipe', protocol='pactor', clock_contract='staged-sample/1'))
    monkeypatch.setattr(sweep_backends, 'resolve', resolve)
    spec = dict(schema='hfinterop.sweep/1', protocol='pactor1', stations=['hf', 'shrike'],
                pairs=[['hf', 'shrike'], ['shrike', 'shrike']], callers=['A'], bandwidths_hz=[500],
                bandwidth_policy='forced-both', scenarios=['smoke-bidi'], root_seed_hex='0' * 32,
                replicates=1, realization_group='hf-test', disk_budget_bytes=2**40,
                channel=dict(conditions=[dict(model='identity/1', noise_enabled=False)]))
    cells = {(c['a'], c['b']): c for c in interop_sweep.expand(spec)['cells']}
    mixed, own = cells['hf', 'shrike'], cells['shrike', 'shrike']
    assert (mixed['pair_kind'], mixed['interop'], mixed['capability']['status']) == ('mixed', 'exercised', 'ready')
    assert mixed['resolved']['setting_identity'] == 'hf-p1-sampleclock-v1/p1-staged-v1'
    assert (own['pair_kind'], own['resolved']['setting_identity']) == ('self', 'p1-staged-v1')
    assert throughput_runner.endpoint_class(mixed['resolved']['endpoints'][0]) is Endpoint


def native():
    if os.environ.get('HFINTEROP_TEST_NATIVE_HF') != '1':
        pytest.skip('explicit prepared hfkernel run required')
    from hf import paths
    paths.validate()
    return paths


def test_native_loopback_is_delivered_and_split_independent(tmp_path):
    paths = native()
    from hf.loopback import main
    assert main(paths.BINARY, tmp_path, [480, 137]) == 0
    verdict = json.loads((tmp_path / 'verdict.json').read_text())
    assert verdict['identical_events'] and verdict['identical_pcm'] and all(verdict['delivered'].values())
    assert all(verdict['closed'].values())


@pytest.mark.parametrize('scenario', ['baseline', 'irs-close', 'speed-down'])
@pytest.mark.parametrize('caller', ['hf', 'shrike'])
def test_native_shrike_pair_is_split_independent(tmp_path, caller, scenario):
    """Receipts record what each station did; a run reproduces whatever that was."""
    native()
    if os.environ.get('HFINTEROP_TEST_NATIVE_FLOW') != '1':
        pytest.skip('prepared Shrike build required')
    from hf.pair import session, compare
    blackout = (780000, 1080000) if scenario == 'speed-down' else None
    first = session(tmp_path / 'first', caller=caller, block=480, scenario=scenario, blackout=blackout)
    session(tmp_path / 'second', caller=caller, block=137, reverse=True, scenario=scenario, blackout=blackout)
    assert compare(tmp_path / 'first', tmp_path / 'second')['identical']
    assert first['schema'] == 'hfinterop.hf-shrike-pair/3'


@pytest.mark.parametrize('sender', ['A', 'B'])
def test_native_mixed_pactor1_feeder_short_run(tmp_path, sender):
    """hf (A) calls Shrike (B) through the shared plan, endpoint routing, feeder and prefix check."""
    native()
    if os.environ.get('HFINTEROP_TEST_NATIVE_FLOW') != '1':
        pytest.skip('prepared Shrike build required')
    from interop_channel import Duplex, spec_from_dict
    from interop_sweep import expand
    from sweep_runner import SampleClock
    from throughput_runner import endpoint_class
    from throughput_workload import Feeder, Payload, PrefixCheck
    spec = dict(schema='hfinterop.sweep/1', protocol='pactor1', stations=['hf', 'shrike'],
                pairs=[['hf', 'shrike']], callers=['A'], bandwidths_hz=[500],
                bandwidth_policy='forced-both', scenarios=['smoke-bidi'], root_seed_hex='0' * 32,
                replicates=1, realization_group='hf-test', disk_budget_bytes=2**40,
                channel=dict(conditions=[dict(model='identity/1', noise_enabled=False)]))
    cell, = expand(spec)['cells']
    assert cell['pair_kind'] == 'mixed' and cell['capability']['status'] == 'ready'
    events = []
    ends = {s: endpoint_class(d)(d, cell, s, tmp_path, events.append)
            for s, d in zip('AB', cell['resolved']['endpoints'])}
    receiver = 'B' if sender == 'A' else 'A'
    checker = PrefixCheck(Payload(sender, 4096))
    feeder = None
    def refill(endpoint, at):
        if feeder is not None and endpoint is ends[sender]:
            feeder.settle(at)
            feeder.stage(at, deadline=10**9)
    def check():
        if ends[receiver].got:
            checker.accept(bytes(ends[receiver].got), clock.now)
            ends[receiver].got.clear()
    try:
        clock = SampleClock(ends, Duplex(spec_from_dict(cell['channel']), staged=True), check=check,
                            before_endpoint_host=refill,
                            after_round=lambda e, at: feeder and e is ends[sender] and feeder.settle(at))
        def run(until):
            while clock.now < until:
                clock.step(until)
        run(48000)
        clock.command('A', 'CONNECT', clock.now)
        run(48000 + 30 * 48000)
        assert all(e.connected_sample is not None for e in ends.values())
        if sender != 'A':
            clock.command('A', 'OVER', clock.now)
        feeder = Feeder(checker.payload, ends[sender], events.append, native_bound=65536)
        run(clock.now + 60 * 48000)
        clock.finish()
        states = [e for e in events if e.get('event') == 'FLOW-OBSERVATION']
    finally:
        for e in ends.values():
            e.close()
    assert feeder.first_admission is not None and states
    if sender == 'A':
        from hf.staged import QUEUE
        assert max(s['host_pending'] + s['native_arq'] for s in states) <= QUEUE
