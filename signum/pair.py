# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Conformance receipts preserve differences, partial progress and unreachable checks."""
from contextlib import ExitStack
from dataclasses import asdict
import json
import math
from pathlib import Path
import time
import numpy as np
from interop_channel import ChannelSpec, Duplex
from interop_kit import sha256
from interop_sweep import canonical, exclusive_json
from sweep_runner import SampleClock

RATE = 48000
SCENARIOS = ('baseline', 'speed-down', 'irs-close')
CASES = tuple((peer, protocol, caller) for peer, modes in
              (('shrike', ('pactor1', 'pactor2', 'pactor3')), ('hf', ('pactor1',)))
              for protocol in modes for caller in ('signum', peer))


def channel_specs(calling, scenario, blackout=None):
    common = dict(noise_enabled=False, receive_gain=1., root_seed_hex='0' * 32,
                  realization_group='signum-conformance/1')
    faded = 'A->B' if calling == 'A' else 'B->A'
    specs = {direction: ChannelSpec(model='awgn/1' if scenario == 'speed-down' else 'identity/1',
             direction=direction, blackouts=(tuple(blackout or (780000, 1080000)),)
             if scenario == 'speed-down' and direction == faded else (), **common)
             for direction in ('A->B', 'B->A')}
    for spec in specs.values():
        spec.validate()
    return specs


def expected_findings(peer, protocol, caller, sides):
    if caller not in sides.values():
        raise ValueError('caller is not a pair participant')
    if peer != 'shrike' or protocol != 'pactor2':
        return []
    return [dict(id='shrike-v0.8.4-p2-known-broken', caller=caller,
                 caller_side=next(s for s in sides if sides[s] == caller),
                 scope='protocol observations only; adapter failures are not expected',
                 source='operator brief; P2 interoperation is unqualified')]


def byte_findings(rows, expected):
    chunks = [(row[0], bytes.fromhex(row[1][5:])) for row in rows if row[1].startswith('DATA:')]
    got = b''.join(data for _, data in chunks)
    if got == expected:
        return []
    offset = next((i for i, (a, b) in enumerate(zip(got, expected)) if a != b), min(len(got), len(expected)))
    count, at = 0, None
    for sample, data in chunks:
        count += len(data)
        if count > offset:
            at = sample
            break
    return [dict(kind='byte-mismatch', offset=offset, sample=at,
                 received_bytes=len(got), expected_bytes=len(expected),
                 received=got[offset:offset + 64].hex(), expected=expected[offset:offset + 64].hex())]


def evidence(rows, sample, total):
    at = total if sample is None else sample
    indices = [i for i, row in enumerate(rows) if row[0] <= at]
    return dict(trace_indices=indices[-12:],
                pcm_window=dict(start=max(0, at - 4 * RATE), end=min(total, at + RATE),
                                format='f64le', sample_rate=RATE),
                native_diagnostics='adapter.log and scratch/native-*.s16le when present',
                attribution='observation boundary; physical cause requires inspection of retained frames/PCM')


def session(out, *, peer='shrike', protocol='pactor1', caller='signum', scenario='baseline',
            threads=4, block=480, reverse=False, swap_sides=False, blackout=None):
    from signum.paths import descriptor, shrike_descriptor
    from signum.hf_peer import descriptor as hf_descriptor
    from shrike.endpoint import Endpoint
    if (peer, protocol, caller) not in CASES or scenario not in SCENARIOS or not 1 <= block <= 480:
        raise ValueError('invalid pair selection')
    if blackout is not None and (scenario != 'speed-down' or len(blackout) != 2 or
                                 not 0 <= blackout[0] < blackout[1]):
        raise ValueError('blackout requires an increasing speed-down sample window')
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    sides = dict(A=peer if swap_sides else 'signum', B='signum' if swap_sides else peer)
    calling = next(s for s in sides if sides[s] == caller)
    answering = 'B' if calling == 'A' else 'A'
    expectations = expected_findings(peer, protocol, caller, sides)
    cfg = dict(peer=peer, protocol=protocol, caller=caller, sides=sides, scenario=scenario,
               decode_threads=threads, block=block, reverse=reverse, blackout=blackout,
               sample_rate=RATE, payload_policy='raw-byte-alphabet/1', comparison='no-ident-or-greeting-removal')
    desc, ends, trace = {}, {}, dict(A=[], B=[])
    findings, phases, commands = [], {}, []
    expected = dict(A=b'', B=b'')
    pcm_files = ('A.f64le', 'B.f64le', 'heard-A.f64le', 'heard-B.f64le')
    now, failure, infrastructure, close_sample = 0, None, 'ok', None
    clock = None
    started = time.monotonic()
    with ExitStack() as stack:
        journal = stack.enter_context((out / 'events.jsonl').open('xb'))
        def emit(event):
            text = event.get('event', '')
            # Per-sample transport acknowledgements would obscure the native observations.
            if text.startswith(('STAGE-ACK ', 'HOST-ACK ', 'BARRIER-ACK ')):
                return
            journal.write(canonical(event) + b'\n')
            trace[event['endpoint']].append([event['sample'], text, event.get('command')])
        streams = [stack.enter_context((out / name).open('xb')) for name in pcm_files]
        def record(a, b, heard_a, heard_b, end):
            for file, samples in zip(streams, (a, b, heard_a, heard_b)):
                file.write(np.asarray(samples, '<f8').tobytes())

        try:
            for side, name in sides.items():
                desc[side] = (descriptor(protocol, threads) if name == 'signum' else
                              shrike_descriptor(protocol) if name == 'shrike' else hf_descriptor())
            grid = math.lcm(*(d['worker'].get('host_quantum', 1) for d in desc.values()))
            cell = dict(protocol=protocol, caller=calling, bandwidth_hz=desc['A']['setting']['bandwidth_hz'],
                        resolved=dict(native_controls=dict(registered=True, compression='OFF'),
                                      workload=dict(journal_bytes=2**31), deadlines=dict(wall_seconds=86400)))
            for side in 'AB':
                ends[side] = Endpoint(desc[side], cell, side, out, emit)
            specs = channel_specs(calling, scenario, blackout)
            cfg['channel'] = {d: asdict(spec) for d, spec in specs.items()}
            clock = SampleClock(ends, Duplex(specs['A->B'], specs['B->A'], staged=True), record=record)
            if reverse:
                clock.endpoints = {s: ends[s] for s in 'BA'}

            def until(limit):
                while clock.now < limit:
                    if time.monotonic() - started > 86400:
                        raise TimeoutError('administrative wall watchdog; protocol observation incomplete')
                    clock.step(min(limit, clock.now + block))

            def host(side, command):
                at = ((clock.now // grid + 1) * grid if clock.finished or clock.now % grid else clock.now)
                until(at)
                clock.command(side, command, at)
                commands.append(dict(sample=at, side=side, command=command))
                return at

            def wait(name, predicate, seconds):
                begin, limit = clock.now, clock.now + seconds * RATE
                while not predicate() and clock.now < limit:
                    until(min(limit, clock.now + block))
                clock.finish()
                reached = bool(predicate())
                phases[name] = dict(start=begin, end=clock.now, status='observed' if reached else 'not-observed')
                if not reached:
                    findings.append(dict(kind=name + '-not-observed', sample=clock.now, side=None))
                return reached

            until(RATE // grid * grid + grid)
            host(calling, 'CONNECT')
            connected = wait('connect', lambda: all(e.connected_sample is not None for e in ends.values()), 60)
            if connected:
                text = b'THE QUICK BROWN FOX 0123456789\r' + bytes(range(256)) * (3 if protocol == 'pactor3' else 1)
                reply = b'PACK MY BOX 9876543210\r' + bytes(range(255, -1, -1))
                tail = b'BREAKIN\r' + bytes((0, 14, 15, 16, 20, 21, 22, 23, 30, 170, 255))
                expected[answering] += text
                host(calling, 'SEND ' + text.hex())
                wait('caller-transfer', lambda: bytes(ends[answering].got).endswith(text), 120)
                expected[calling] += reply
                host(answering, 'SEND ' + reply.hex())
                host(calling, 'OVER')
                wait('changeover-transfer', lambda: bytes(ends[calling].got).endswith(reply), 120)
                expected[answering] += tail
                host(calling, 'SEND ' + tail.hex())
                host(calling, 'BREAKIN')
                wait('breakin-transfer', lambda: bytes(ends[answering].got).endswith(tail), 120)
                closer = answering if scenario == 'irs-close' else calling
                close_sample = host(closer, 'DISCONNECT')
                wait('qrt', lambda: all(e.disconnected_sample is not None for e in ends.values()), 120)
                until(clock.now + 5 * RATE)
                clock.finish()
            else:
                for phase in ('caller-transfer', 'changeover-transfer', 'breakin-transfer', 'qrt'):
                    phases[phase] = dict(status='unreached', reason='both stations did not report connection')
            now = clock.now
        except Exception as exc:
            infrastructure = 'error'
            failure = f'{type(exc).__name__}: {exc}'.replace(str(out), '<RUN>')
            now = clock.now if clock else 0
            findings.append(dict(kind='adapter-or-prerequisite-failure', sample=now, side=None, error=failure))
        finally:
            for side, endpoint in ends.items():
                try:
                    endpoint.close()
                    if endpoint.cleanup_status != 'ok':
                        raise RuntimeError(str(endpoint.cleanup_result))
                except Exception as exc:
                    infrastructure = 'error'
                    findings.append(dict(kind='cleanup-failure', side=side, sample=now,
                                         error=f'{type(exc).__name__}: {exc}'.replace(str(out), '<RUN>')))

    delivered = {s: bytes(ends[s].got) if s in ends else b'' for s in 'AB'}
    for side in 'AB':
        if expected[side] or delivered[side]:
            findings.extend(dict(item, side=side) for item in byte_findings(trace[side], expected[side]))
        for at, text, _ in trace[side]:
            if text.startswith('HOST-REJECTED '):
                findings.append(dict(kind='host-command-rejected', side=side, sample=at,
                                     response_hex=text.split(' ', 1)[1]))
    observed_levels = {s: sorted(ends[s].delivered_levels - {None}) if s in ends else [] for s in 'AB'}
    if phases.get('connect', {}).get('status') == 'observed':
        for side in 'AB':
            if 'PACTOR-' + protocol[-1] not in observed_levels[side]:
                findings.append(dict(kind='requested-mode-delivery-not-observed', side=side, sample=now))
    speed = {s: [dict(sample=at, event=text) for at, text, _ in trace[s]
                 if text.startswith('SIGNUM-STATE ') or 'SPEED' in text or 'tx-detail' in text or
                 text.startswith('PACTOR-STATE ')] for s in 'AB'}
    coverage = dict(phases)
    levels = set()
    for rows in trace.values():
        for at, text, _ in rows:
            if text.startswith('SIGNUM-STATE '):
                state = json.loads(text.split(' ', 1)[1])
                if state['level'] == int(protocol[-1]) and state['speed']:
                    levels.add(state['speed'])
    coverage['speed-changes'] = dict(status='observed' if len(levels) > 1 else
                                    'not-observed' if phases.get('connect', {}).get('status') == 'observed' else 'unreached',
                                    signum_reported_speeds=sorted(levels), evidence='speed_observations')
    if coverage['speed-changes']['status'] == 'not-observed':
        findings.append(dict(kind='speed-change-not-observed', side=None, sample=now))
    for item in findings:
        item['caller'] = caller
        item['expected_context'] = [e['id'] for e in expectations] if item['kind'] not in (
            'adapter-or-prerequisite-failure', 'cleanup-failure') else []
        item['evidence'] = {s: evidence(trace[s], item.get('sample'), now) for s in 'AB'}
    result = dict(schema='hfinterop.signum-pair/1', configuration=cfg,
                  sources={s: d['source_receipt'] for s, d in desc.items()},
                  settings={s: d['setting'] for s, d in desc.items()}, infrastructure_status=infrastructure,
                  calibration={s: d['calibration'] for s, d in desc.items()},
                  rig={s: d['rig'] for s, d in desc.items()},
                  outcome='infrastructure-error' if infrastructure != 'ok' else 'findings' if findings else 'observed',
                  failure=failure, samples=now, close_request_sample=close_sample, coverage=coverage,
                  connected={s: ends[s].connected_sample if s in ends else None for s in 'AB'},
                  disconnected={s: ends[s].disconnected_sample if s in ends else None for s in 'AB'},
                  final_native_state={s: ends[s].pactor_state if s in ends else None for s in 'AB'},
                  qrt_semantics='native disconnect reports and retained control trace; no inferred acknowledgement',
                  delivered={s: data.hex() for s, data in delivered.items()},
                  expected={s: data.hex() for s, data in expected.items()},
                  exact={s: delivered[s] == expected[s] if expected[s] else None for s in 'AB'},
                  delivered_levels=observed_levels, speed_observations=speed,
                  commands=commands, expected_findings=expectations, findings=findings)
    exclusive_json(out / 'trace.json', trace)
    result['trace_sha256'] = sha256(out / 'trace.json')
    result['pcm_sha256'] = {name: sha256(out / name) for name in pcm_files}
    for side in 'AB':
        for file in sorted((out / side / 'scratch').glob('native-*.s16le')):
            result['pcm_sha256'][str(file.relative_to(out))] = sha256(file)
    exclusive_json(out / 'receipt.json', result)
    exclusive_json(out / 'evidence.json', dict(files={str(p.relative_to(out)): sha256(p)
                   for p in sorted(out.rglob('*')) if p.is_file() and p.name != 'evidence.json'}))
    return result


def compare(first, second):
    paths = [Path(first), Path(second)]
    receipts = [json.loads((path / 'receipt.json').read_text()) for path in paths]
    integrity = []
    for path, receipt in zip(paths, receipts):
        for name, wanted in receipt['pcm_sha256'].items():
            file = (path / name).resolve()
            if not file.is_relative_to(path.resolve()) or not file.is_file() or sha256(file) != wanted:
                integrity.append(str(path / name))
        if not (path / 'trace.json').is_file() or sha256(path / 'trace.json') != receipt['trace_sha256']:
            integrity.append(str(path / 'trace.json'))
    different = sorted(k for k in receipts[0].keys() | receipts[1].keys() if receipts[0].get(k) != receipts[1].get(k))
    valid = all(r['infrastructure_status'] == 'ok' for r in receipts)
    return dict(schema='hfinterop.signum-repeat/1', identical=not different and not integrity and valid,
                differs=different, corrupt_or_missing=integrity, valid_protocol_runs=valid,
                receipt_sha256=[sha256(path / 'receipt.json') for path in paths],
                scope='entire protocol receipt, retained trace and all recorded bus/native PCM; diagnostics separate')


def matrix(out, *, threads=4, scenarios=('baseline',)):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    results = []
    for peer, protocol, caller in CASES:
        for scenario in scenarios:
            name = f'{peer}-{protocol}-caller-{caller}-{scenario}'
            receipts = [session(out / f'{name}-{n}', peer=peer, protocol=protocol, caller=caller,
                                scenario=scenario, threads=threads) for n in (1, 2)]
            repeated = compare(out / f'{name}-1', out / f'{name}-2')
            exclusive_json(out / f'{name}-repeat.json', repeated)
            results.append(dict(case=name, outcomes=[r['outcome'] for r in receipts], repeat=repeated))
    summary = dict(schema='hfinterop.signum-matrix/1', cases=results,
                   deterministic=all(r['repeat']['identical'] for r in results),
                   infrastructure_ok=all('infrastructure-error' not in r['outcomes'] for r in results))
    exclusive_json(out / 'matrix.json', summary)
    return summary
