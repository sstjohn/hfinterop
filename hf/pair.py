# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""PACTOR-1 between hf (side A) and Shrike (side B) on the shared sample clock.

The caller connects and sends its text; the caller hands the link over with
OVER and the answerer replies with its text; then a station closes. Every host
command is stamped on hf's fragment grid. Scenarios:

  baseline     identity channel; the station holding the link closes.
  speed-down   noise-free filtered channel and a longer caller text; with
               BLACKOUT the caller->answerer direction is silent over that
               window, so the receiving station demands 100 Bd with CS4.
  irs-close    identity channel; the station NOT holding the link closes.

A calling station opens its link with a "1<call>\r" identification line, which
the receiving station may hand to its host or keep. A side's leading ident is
recorded apart, and its delivery is byte-exact when what follows matches the
expected text. Findings annotate anything else it delivered.
"""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import time
import numpy as np
from interop_channel import ChannelSpec, Duplex
from interop_sweep import canonical, digest, exclusive_json
from sweep_runner import SampleClock

RATE = 48000
TEXT = dict(caller=b'THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG 0123456789\r',
            answerer=b'PACK MY BOX WITH FIVE DOZEN LIQUOR JUGS 9876543210\r')
SCENARIOS = {
    'baseline': dict(closer='answerer', repeat=1, wait_seconds=120),
    'speed-down': dict(closer='answerer', repeat=8, wait_seconds=600),
    'irs-close': dict(closer='caller', repeat=1, wait_seconds=120),
}


def split_ident(got, ident, expected):
    """A leading ident line and the delivery after it."""
    if got[:len(ident)].upper() == ident.upper() and not expected.upper().startswith(ident.upper()):
        return got[:len(ident)], got[len(ident):]
    return b'', got


def findings(rows, expected, ident, close_sample):
    """What one side delivered past its ident beyond the expected text."""
    data = [(sample, bytes.fromhex(text[5:])) for sample, text, _ in rows if text.startswith('DATA:')]
    got = b''.join(chunk for _, chunk in data)
    def sample_of(offset):
        end = 0
        for sample, chunk in data:
            end += len(chunk)
            if offset < end:
                return sample
    out, at = [], len(split_ident(got, ident, expected)[0])
    body = got[at:at + len(expected)]
    if body != expected:
        first = next((i for i, (x, y) in enumerate(zip(body, expected)) if x != y), len(body))
        out.append(dict(kind='text-mismatch', offset=at + first, bytes=got[at + first:].hex(),
                        sample=sample_of(at + first)))
        return out
    at += len(expected)
    if at < len(got):
        sample = sample_of(at)
        late = close_sample is not None and sample >= close_sample
        out.append(dict(kind='qrt-residue' if late else 'trailing-data', offset=at,
                        bytes=got[at:].hex(), sample=sample))
    return out


def session(out, *, caller='hf', block=480, reverse=False, scenario='baseline', blackout=None):
    from hf.paths import descriptor as hf_descriptor
    from shrike.paths import descriptor as shrike_descriptor
    from shrike.endpoint import Endpoint
    if caller not in ('hf', 'shrike') or not 1 <= block <= 480:
        raise ValueError('caller is hf or shrike; block within 1..480')
    if scenario not in SCENARIOS or (blackout is not None and scenario != 'speed-down'):
        raise ValueError('only speed-down takes a blackout window')
    plan = SCENARIOS[scenario]
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    descriptors = dict(A=hf_descriptor('pactor1'), B=shrike_descriptor('pactor1'))
    grid = descriptors['A']['worker']['host_quantum']
    side = dict(caller='A' if caller == 'hf' else 'B')
    side['answerer'] = 'B' if side['caller'] == 'A' else 'A'
    closer = side[plan['closer']]
    text = dict(caller=TEXT['caller'] * plan['repeat'], answerer=TEXT['answerer'])
    cell = dict(protocol='pactor1', caller=side['caller'], bandwidth_hz=500,
                resolved=dict(native_controls=dict(registered=True, compression='OFF'),
                              deadlines=dict(wall_seconds=1800)))
    journal = (out / 'events.jsonl').open('xb')
    trace = dict(A=[], B=[])
    def emit(event):
        journal.write(canonical(event) + b'\n')
        # Acknowledgements and sequence numbers follow the interval split;
        # the trace keeps what the stations did and when.
        text = event.get('event', '')
        if not text.startswith(('STAGE-ACK ', 'HOST-ACK ', 'BARRIER-ACK ')):
            trace[event['endpoint']].append([event['sample'], text, event.get('command')])
    common = dict(noise_enabled=False, receive_gain=1., root_seed_hex='0' * 32, realization_group='hf-shrike/1')
    faded = None
    if scenario != 'speed-down':
        channel = Duplex(ChannelSpec(model='identity/1', **common), staged=True)
    else:
        # Only the caller's transmissions fade; its peer's control signals still arrive.
        faded = 'A->B' if side['caller'] == 'A' else 'B->A'
        specs = {d: ChannelSpec(model='awgn/1', horizon_samples=RATE * 1800, direction=d,
                                blackouts=(tuple(blackout),) if d == faded and blackout else (), **common)
                 for d in ('A->B', 'B->A')}
        channel = Duplex(specs['A->B'], specs['B->A'], staged=True)
    began = time.monotonic()
    outcome, failure, close_sample = 'delivery', None, None
    with ExitStack() as stack:
        stack.callback(journal.close)
        ends = {}
        for s in 'AB':
            ends[s] = Endpoint(descriptors[s], cell, s, out, emit)
            stack.callback(ends[s].close)
        streams = [stack.enter_context((out / f'{s}.f64le').open('xb')) for s in 'AB']
        def record(a, b, ha, hb, end):
            for stream, pcm in zip(streams, (a, b)):
                stream.write(np.asarray(pcm, '<f8').tobytes())
        clock = SampleClock(ends, channel, record=record)
        if reverse:
            clock.endpoints = {s: ends[s] for s in 'BA'}

        def step(limit):
            if time.monotonic() - began > 1800:
                raise TimeoutError('pair wall watchdog')
            clock.step(min(limit, clock.now + block))

        def until(sample):
            while clock.now < sample:
                step(sample)

        def wait(what, predicate, seconds):
            limit = clock.now + seconds * RATE
            while not predicate() and clock.now < limit:
                step(limit)
            clock.finish()
            if not predicate():
                raise RuntimeError(f'{what} not reached by sample {clock.now}')

        def host(station, command):
            # Admission at the current sample is closed once its barrier ran.
            until(clock.now // grid * grid + grid if clock.finished or clock.now % grid else clock.now)
            clock.command(station, command, clock.now)

        expected = {side['answerer']: text['caller'], side['caller']: text['answerer']}
        phase = 'connect'
        try:
            until(RATE // grid * grid + grid)
            host(side['caller'], 'CONNECT')
            wait('connection', lambda: all(e.connected_sample is not None for e in ends.values()), 60)
            phase = 'caller-text'
            host(side['caller'], 'SEND ' + text['caller'].hex())
            wait('caller text', lambda: bytes(ends[side['answerer']].got).endswith(text['caller']),
                 plan['wait_seconds'])
            phase = 'answerer-text'
            host(side['answerer'], 'SEND ' + text['answerer'].hex())
            host(side['caller'], 'OVER')
            wait('answerer text', lambda: bytes(ends[side['caller']].got).endswith(text['answerer']), 120)
            phase = 'close'
            host(closer, 'DISCONNECT')
            close_sample = clock.now
            wait('close', lambda: all(e.disconnected_sample is not None for e in ends.values()), 120)
            phase = 'post-close'
            until(clock.now + 5 * RATE)
            clock.finish()
        except (RuntimeError, ValueError, EOFError, TimeoutError) as exc:
            outcome, failure = phase, f'{type(exc).__name__}: {exc}'
        flows = {s: e.snapshot(clock.now) for s, e in ends.items()} if outcome == 'delivery' else None
        names = dict(A='hf', B='shrike')
        calls = {s: e.call for s, e in ends.items()}
        result = dict(
            schema='hfinterop.hf-shrike-pair/3', caller=caller, sides=names, scenario=scenario,
            blackout=blackout and dict(direction=faded, samples=list(blackout)),
            closer=names[closer], block=block, reverse=reverse, outcome=outcome, failure=failure,
            samples=clock.now, close_request_sample=close_sample,
            setting=dict(A=descriptors['A']['setting'], B=descriptors['B']['setting']),
            source=dict(A=descriptors['A']['source_receipt'], B=descriptors['B']['source_receipt']),
            delivered={s: bytes(e.got).hex() for s, e in ends.items()},
            expected={s: v.hex() for s, v in expected.items()},
            connected={s: e.connected_sample for s, e in ends.items()},
            disconnected={s: e.disconnected_sample for s, e in ends.items()},
            pactor_state={s: e.pactor_state for s, e in ends.items()}, flow=flows)
    ident = b'1' + calls[side['caller']].encode() + b'\r'
    split = {s: split_ident(bytes(ends[s].got), ident, expected[s]) for s in 'AB'}
    result['ident'] = {s: head.hex() for s, (head, _) in split.items()}
    result['exact'] = {s: rest == expected[s] for s, (_, rest) in split.items()}
    result['findings'] = {s: findings(trace[s], expected[s], ident, close_sample) for s in 'AB'}
    result['trace_sha256'] = {s: digest(rows) for s, rows in trace.items()}
    exclusive_json(out / 'trace.json', trace)
    result['pcm_sha256'] = {s: hashlib.sha256((out / f'{s}.f64le').read_bytes()).hexdigest() for s in 'AB'}
    exclusive_json(out / 'receipt.json', result)
    return result


def compare(first, second):
    a, b = (json.loads((Path(p) / 'receipt.json').read_text()) for p in (first, second))
    keys = ('outcome', 'samples', 'delivered', 'connected', 'disconnected', 'trace_sha256', 'pcm_sha256')
    return dict(identical=all(a[k] == b[k] for k in keys),
                differs=[k for k in keys if a[k] != b[k]], receipt_sha256=[digest(a), digest(b)])
