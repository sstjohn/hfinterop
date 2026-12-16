# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Isolated PCM self-pairs with distinct draining and late-idle close outcomes."""
from contextlib import ExitStack
import json
from pathlib import Path
import time
import numpy as np
from interop_channel import ChannelSpec, Duplex
from interop_sweep import canonical, digest, exclusive_json
from shrike.contracts import setting
from shrike.endpoint import Endpoint
from shrike.paths import descriptor
from sweep_runner import SampleClock


def session(protocol, out, *, caller='A', close='acknowledged-close', block=480, fragment=0, reverse=False):
    if close not in ('acknowledged-close', 'p1-late-idle-close') or (close == 'p1-late-idle-close' and protocol != 'pactor1'):
        raise ValueError('invalid close scenario')
    if not 1 <= block <= 480:
        raise ValueError('block outside 1..480')
    out = Path(out); out.mkdir(parents=True, exist_ok=False)
    cfg = setting(protocol); desc = descriptor(protocol)
    cell = dict(protocol=protocol, caller=caller, bandwidth_hz=cfg['bandwidth_hz'],
                resolved=dict(native_controls=dict(registered=True, compression='OFF'),
                              deadlines=dict(wall_seconds=1800)))
    trace = {side: [] for side in ('A', 'B')}
    def emit(e):
        event = e.get('event', '')
        if event.startswith(('PACTOR-', 'PACTORTX ', 'CONNECTED ', 'DISCONNECTED', 'DATA:')):
            trace[e['endpoint']].append([e['sample'], event])
    channel = Duplex(ChannelSpec(model='identity/1', noise_enabled=False,
                     receive_gain=1., root_seed_hex='0' * 32, realization_group='pactor-replay/1'), staged=True)
    began = time.monotonic()
    with ExitStack() as stack:
        ends = {}
        for side in ('A', 'B'):
            ends[side] = Endpoint(desc, cell, side, out, emit)
            stack.callback(ends[side].close)
        if fragment:
            import sweep_runner
            writer = sweep_runner.write_all
            def fragmented(stream, data, deadline):
                for offset in range(0, len(data), fragment):
                    writer(stream, data[offset:offset+fragment], deadline)
            sweep_runner.write_all = fragmented
            stack.callback(setattr, sweep_runner, 'write_all', writer)
        streams = [stack.enter_context((out / f'{side}.f64le').open('xb')) for side in ('A', 'B')]
        def record(a, b, ha, hb, end):
            for stream, pcm in zip(streams, (a, b)):
                stream.write(np.asarray(pcm, '<f8').tobytes())
        clock = SampleClock(ends, channel, record=record)
        if reverse:
            clock.endpoints = {side: ends[side] for side in ('B', 'A')}
        def step(limit):
            if time.monotonic() - began > 1800:
                raise TimeoutError('replay wall watchdog')
            clock.step(min(limit, clock.now + block))
        def wait(predicate, seconds=180):
            # Decisions land on 480-sample boundaries, so a perturbed block size
            # changes only how audio is exchanged, never when the bench acts.
            limit = clock.now + seconds * 48000
            while clock.now < limit and not (clock.now % 480 == 0 and predicate()):
                step(min(limit, (clock.now // 480 + 1) * 480))
            if not predicate():
                clock.finish()
            if not predicate():
                raise RuntimeError('replay sample deadline: ' + str({s:e.pactor_state for s,e in ends.items()}))
        def host(side, command):
            if clock.finished:
                step(clock.now + 1)
            clock.command(side, command, clock.now)
        def send(side, payload):
            for offset in range(0, len(payload), 256):
                host(side, 'SEND ' + payload[offset:offset+256].hex())
        host(caller, 'CONNECT')
        wait(lambda: all(e.connected_sample is not None for e in ends.values()), 60)
        other = 'B' if caller == 'A' else 'A'
        first = bytes(range(256)) * (8 if protocol in ('pactor3', 'pactor4') else 1) + (b'' if protocol in ('pactor3', 'pactor4') else b'forward')
        second = bytes(reversed(range(256))) * (4 if protocol in ('pactor3', 'pactor4') else 1) + (b'' if protocol in ('pactor3', 'pactor4') else b'reverse')
        send(caller, first)
        wait(lambda: bytes(ends[other].got) == first and
             ends[caller].snapshot(clock.now)['host_pending'] + ends[caller].snapshot(clock.now)['native_arq'] == 0)
        send(other, second); host(caller, 'OVER')
        wait(lambda: bytes(ends[caller].got) == second)
        if close == 'p1-late-idle-close':
            wait(lambda: ends[other].snapshot(clock.now)['host_pending'] + ends[other].snapshot(clock.now)['native_arq'] == 0)
            until = clock.now + 10 * 60000
            while clock.now < until: step(until)
        host(other, 'DISCONNECT')
        try:
            wait(lambda: all(e.disconnected_sample is not None for e in ends.values()), 180)
            outcome = 'goodbye_acked' if ends[other].pactor_state['goodbye_acked'] else 'close-unconfirmed'
        except RuntimeError:
            if close != 'p1-late-idle-close': raise
            outcome = 'administrative-deadline'
        clock.finish()
        states = {s: e.pactor_state for s, e in ends.items()}
        flow = {s: e.snapshot(clock.now) for s, e in ends.items()}
        assert bytes(ends[other].got) == first and bytes(ends[caller].got) == second
        expected = 'PACTOR-' + protocol[-1]
        assert all(expected in e.delivered_levels for e in ends.values())
        if close == 'acknowledged-close':
            assert outcome == 'goodbye_acked'
            for side, payload in ((caller, first), (other, second)):
                assert flow[side]['admitted'] == flow[side]['confirmed'] == len(payload)
                assert flow[side]['host_pending'] == flow[side]['native_arq'] == 0
        if protocol == 'pactor3':
            details = [json.loads(event.split(' ', 1)[1]) for rows in trace.values() for _,event in rows
                       if event.startswith('PACTOR-EVENT ')]
            packets = [dict(e[3]) for e in details if e[:2] == ['tx-detail', 'waveform']]
            data = [p for p in packets if p.get('packet_kind') == 'DATA']
            assert len({p['speed_level'] for p in data}) >= 2
            assert {p['long_cycle'] for p in data} == {False, True}
            labels = [e[1] for e in details if e[0] == 'tx']
            assert any(label.startswith('CS6') for label in labels)
        result = dict(schema='hfinterop.pactor-replay/1', setting=cfg, source_build=desc['source_receipt'],
            pair_kind='self', interop='not-applicable', interop_reason='no-second-implementation',
            scenario=close, caller=caller, outcome=outcome, states=states, flow=flow,
            delivered={s: bytes(e.got).hex() for s,e in ends.items()}, trace=trace, samples=clock.now)
    from interop_ipc import worker_ok
    for side, e in ends.items():
        if not worker_ok(dict(e.cleanup_result or {}, returncode=e.process.returncode, cleanup_status=e.cleanup_status)):
            raise RuntimeError('replay worker cleanup failed: ' + side)
    exclusive_json(out / 'receipt.json', result)
    return result


def compare(first, second):
    a, b = (Path(p) for p in (first, second))
    ra, rb = (json.loads((p / 'receipt.json').read_text()) for p in (a,b))
    if ra != rb:
        raise ValueError('replay event/byte/outcome identity differs')
    for side in ('A', 'B'):
        if (a / f'{side}.f64le').stat().st_size != (b / f'{side}.f64le').stat().st_size:
            raise ValueError('replay PCM length differs')
        with (a / f'{side}.f64le').open('rb') as x, (b / f'{side}.f64le').open('rb') as y:
            while block := x.read(8 * 65536):
                # Same-build replay is exact; portable renderer references use tolerances.
                np.testing.assert_array_equal(np.frombuffer(block, '<f8'), np.frombuffer(y.read(len(block)), '<f8'))
    from interop_kit import sha256
    return dict(schema='hfinterop.pactor-repeat/1', first=str(a), second=str(b),
                pcm_sha256={side:sha256(a / f'{side}.f64le') for side in ('A','B')},
                setting_identity=ra['setting']['identity'], events='exact', pcm='exact',
                receipt_sha256=digest(ra))
