# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Receive-only monitors on a third station's recording of finished contacts, scored against the bench's
own record of who keyed, when, and what was sent.

  plan   read a declaration (TOML or JSON), check its attempts, write RUN/plan.json
  run    mix each condition, run every monitor on the same recording, then write RUN/result.json and
         RUN/summary.txt

A declaration names sweep attempts that kept their audio, the monitors, and the paths to the monitor M:

  attempts = ["sweep/attempts/0001"]
  monitors = ["stub"]
  models = ["awgn/1", "watterson-moderate/1"]
  snr_db = [-5, 0, 5, 10, 15, 20, 25, 30, [20, 5]]
  replicates = 3
  joins = ["whole", "data"]

An SNR applies to both paths, or is [A->M, B->M]. Join "data" starts the recording at the first keying
after the link opened. A monitor reports one JSON row per frame heard:

  {"t_s": 1.25, "end_s": 1.9, "kind": "opening", "frame_type": "4PSK.500.100.E", "sender": "N0CALL",
   "session": "a3", "integrity": true, "payload": "0001020304"}

Only t_s is required, in seconds from the start of the recording. A row matches a keying when t_s falls
in [start-0.25 s, end); end_s is recorded but not used. A null field is not given. A session is two
lowercase hex digits. A row that failed its check (integrity false) finds its keying but recovers no
payload; a keying is found intact when any of its rows passed. A malformed row, or a t_s more than
1 s past the end of the recording, makes that monitor's run a monitor-error.
"""
import argparse
import hashlib
from itertools import product
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

import numpy as np

from interop_channel import PRESETS, RATE, ChannelSpec, Network, Spans
from channel_rng import SCHEMA as CHANNEL_SCHEMA
from sweep_runner import BLOCK, calling, channel_delay, keyed_audio, station_calls, station_kit

PLAN = 'hfinterop.monitor-plan/1'
SCHEMA = 'hfinterop.monitor/1'
GROUP = 'monitor/1'
CHANNEL = dict(receive_gain=.25, headroom_profile='fixed-rx-quarter/1')
SLACK_S = .25
# Frames ARDOP 1 always sends with session ID FF, besides every ConReq.
UNSESSIONED = ('Ping', 'PingAck', 'IDFrame')
# A row may fall this far past the end of the recording.
MARGIN_S = 1.
MIN_PAYLOAD = 4
JOINS = ('whole', 'data')
DECLARED = {'attempts', 'monitors', 'models', 'snr_db', 'replicates', 'joins'}
TIMEOUT_S = 3600
# Kits whose bench-owned bridge reports each transmitted frame's type byte.
BRIDGES = ('ardopcf', 'ardopb', 'm0lte')
# ARDOP 1 control frame types from the public protocol specification.
CONTROL = {0x23: 'BREAK', 0x24: 'IDLE', 0x29: 'DISC', 0x2c: 'END', 0x2d: 'ConRejBusy', 0x2e: 'ConRejBW',
           0x30: 'IDFrame', 0x3d: 'PingAck', 0x3e: 'Ping',
           **{0x31+i: f'ConReq{bw}{kind}' for i, (kind, bw) in enumerate(product('MF', (200, 500, 1000, 2000)))},
           **{0x39+i: f'ConAck{bw}' for i, bw in enumerate((200, 500, 1000, 2000))}}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def code_sha256():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


class Refused(ValueError):
    pass


# Truth.

def frame_name(ft):
    from ardop.levels import DATA_FRAMES
    if (ft & ~1) in DATA_FRAMES:
        return DATA_FRAMES[ft & ~1]
    return 'DataNAK' if ft <= 0x1f else 'DataACK' if ft >= 0xe0 else CONTROL.get(ft, f'{ft:02x}')


def frame_types(cell, side, events):
    """Frame types in the order the side's bridge began them, or None when no bench-owned bridge reports them."""
    if cell['protocol'] != 'ardop1' or station_kit(cell, side) not in BRIDGES:
        return None
    lines = [e['event'] for e in events if e.get('endpoint') == side and str(e.get('event')).startswith(('TX ', 'TXBEGIN '))]
    # A bridge that reports both names each frame once as it begins.
    begun = [line for line in lines if line.startswith('TXBEGIN ')]
    return [frame_name(int(line.split()[1], 16)) for line in begun or lines]


def attempt_sha256(attempt):
    h = hashlib.sha256()
    for name in ('result.json', 'events.jsonl', 'tx-a.f64le', 'tx-b.f64le'):
        with (Path(attempt)/name).open('rb') as f:
            h.update(name.encode()+b'\0')
            while chunk := f.read(1 << 20):
                h.update(chunk)
    return h.hexdigest()


def truth(attempt):
    """What the bench recorded of a finished sweep attempt: keyings in bus samples, by sender, with frame
    types where a bench-owned bridge reported them; each direction's offered byte stream; the opening, close
    and calls."""
    from interop_sweep import payload
    attempt = Path(attempt)
    row = json.loads((attempt/'result.json').read_text())
    cell = row['condition']
    if not all((attempt/f'tx-{s}.f64le').is_file() for s in 'ab'):
        raise Refused('the attempt kept no transmit audio')
    if any((c or {}).get('schema', CHANNEL_SCHEMA) != CHANNEL_SCHEMA for c in (cell['channel'], cell.get('reverse_channel'))):
        raise Refused(f'monitors mix {CHANNEL_SCHEMA} contacts only')
    events = [json.loads(line) for line in (attempt/'events.jsonl').read_text().splitlines() if line.strip()]
    keyings, typed, samples = [], {}, 0
    for side in 'AB':
        x = np.fromfile(attempt/f'tx-{side.lower()}.f64le', '<f8')
        samples = max(samples, len(x))
        spans = Spans()
        for at in range(0, len(x), BLOCK):
            spans.add(x[at:at+BLOCK], at)
        rows = keyed_audio(spans, len(x))
        types = frame_types(cell, side, events)
        # Pairing by order holds only when every keying has its frame report.
        typed[side] = types is not None and len(types) == len(rows)
        keyings += [dict(sender=side, start=a, end=b, frame_type=types[i] if typed[side] else None)
                    for i, (a, b) in enumerate(rows)]
    keyings.sort(key=lambda k: (k['start'], k['sender']))
    resolved = cell['resolved']
    offered = [(d[0], g, size) for g, size in enumerate((resolved.get('scenario') or {}).get('lengths', ()))
               for d in resolved.get('directions', ())]
    streams, segments = dict(A=b'', B=b''), dict(A=[], B=[])
    for (side, generation, size), transfer in zip(offered, row['transfers']):
        segments[side].append((transfer['offered_sample'], len(streams[side]), len(streams[side])+size))
        streams[side] += payload(side, size, generation)
    connected = row['connected_samples'].values()
    close = next((e['sample'] for e in events if e.get('event') == 'HOST-INPUT' and e.get('command') == 'DISCONNECT'), None)
    calls = {s: station_calls(cell, s)[0] for s in 'AB'}
    caller = 'A' if calling(cell, 'A') else 'B'
    return dict(samples=samples, root_seed=cell['channel']['root_seed_hex'], keyings=keyings, typed=typed,
                streams=streams, segments=segments, calls=calls,
                opening=max(connected) if None not in connected else None, close=close,
                session=session_id(calls[caller], calls['B' if caller == 'A' else 'A']) if cell['protocol'] == 'ardop1' else None)


def session_id(caller, target):
    """ARDOP 1's session ID: CRC-8 (polynomial 0xC6, register 0xFF) of the calling then the called call, with
    FF, reserved for FEC, sent as 00."""
    register = 0xff
    for byte in (caller+target).encode('ascii'):
        for bit in range(7, -1, -1):
            top = register & 0x80
            register = (register << 1 | byte >> bit & 1) & 0xff
            if top:
                register ^= 0xc6
    return f'{0 if register == 0xff else register:02x}'


def summary(t):
    return dict(samples=t['samples'], keyings={s: sum(k['sender'] == s for k in t['keyings']) for s in 'AB'},
                typed=t['typed'], stream_bytes={s: len(v) for s, v in t['streams'].items()}, calls=t['calls'],
                opening=t['opening'], close=t['close'], session=t['session'])


# Mixing.

def mix(attempt, condition):
    """M's recording of the attempt's two transmitters over their own paths: samples, Network receipt, and
    each path's delay in samples."""
    tx = {s: np.fromfile(Path(attempt)/f'tx-{s.lower()}.f64le', '<f8') for s in 'AB'}
    total = -(-(max(map(len, tx.values()))+ChannelSpec.first_path_delay_samples)//BLOCK)*BLOCK
    tx = {s: np.pad(x, (0, total-len(x))) for s, x in tx.items()}
    common = dict(root_seed_hex=condition['root_seed'], realization_group=GROUP, replicate=condition['replicate'],
                  horizon_samples=total)
    paths = {(s, 'M'): ChannelSpec(**CHANNEL, **common, model=condition['model'], snr_db=float(snr), direction=f'{s}->M')
             for s, snr in zip('AB', condition['snr_db'])}
    # Every station on a Network hears another; A and B hear M's silence literally, and nobody listens to them.
    paths |= {('M', s): ChannelSpec(**common, model='identity/1', noise_enabled=False, direction=f'M->{s}') for s in 'AB'}
    network = Network('ABM', paths)
    silence = np.zeros(BLOCK)
    heard = np.concatenate([network.advance(tx['A'][at:at+BLOCK], tx['B'][at:at+BLOCK], silence)[2]
                            for at in range(0, total, BLOCK)])
    return heard, network.receipt(), {s: channel_delay(network.paths[s, 'M']) for s in 'AB'}


def join_sample(t, join, delays):
    if join == 'whole':
        return 0
    if t['opening'] is None:
        return None
    return next((k['start']+delays[k['sender']] for k in t['keyings'] if k['start'] >= t['opening']), None)


# Scoring.

def tally(pairs):
    """Correct, wrong and not given over (truth, reported) pairs."""
    given = [(a, b) for a, b in pairs if b is not None]
    return dict(correct=sum(a == b for a, b in given), wrong=sum(a != b for a, b in given), not_given=len(pairs)-len(given))


def spread(values):
    return dict(median=float(np.median(values)), p95=float(np.percentile(values, 95)), max=float(max(values))) if values else None


def score(t, detections, *, delays, join, end):
    """A monitor's detections against the truth heard at M, recording from sample `join` to `end`."""
    slack = round(SLACK_S*RATE)
    heard = [dict(k, start=k['start']+delays[k['sender']], end=k['end']+delays[k['sender']]) for k in t['keyings']]
    kept = [i for i, k in enumerate(heard) if k['end'] > join]
    whole = [i for i in kept if heard[i]['start'] >= join]
    cut = [i for i in kept if heard[i]['start'] < join]
    sides = {call: side for side, call in t['calls'].items()}
    matched, heard_by, duplicates, false = {}, {}, 0, 0
    rows = sorted(detections, key=lambda d: d['t_s'])
    at = {id(d): join+round(d['t_s']*RATE) for d in rows}
    for d in rows:
        held = [i for i in kept if heard[i]['start']-slack <= at[id(d)] < heard[i]['end']]
        same = [i for i in held if heard[i]['sender'] == sides.get(d.get('sender'))]
        free = [i for i in held if i not in matched]
        if free:
            i = ([i for i in same if i in free] or free)[0]
            matched[i] = d
        elif held:
            i = (same or held)[0]
            duplicates += 1
        else:
            false += 1
            continue
        heard_by.setdefault(i, []).append(d)
    found = [i for i in whole if i in matched]
    pairs = [(heard[i], matched[i]) for i in found]
    by_type = {}
    for i in whole:
        if heard[i]['frame_type'] is not None:
            entry = by_type.setdefault(heard[i]['frame_type'], [0, 0])
            entry[0] += i in matched
            entry[1] += 1

    streams = t['streams']
    located = {s: np.zeros(len(v), bool) for s, v in streams.items()}
    ambiguous, false_bytes = {s: 0 for s in streams}, 0
    keying_of = {id(d): i for i, ds in heard_by.items() for d in ds}
    for d in rows:
        data = bytes.fromhex(d.get('payload') or '')
        if d.get('integrity') is False or len(data) < MIN_PAYLOAD:
            continue
        i = keying_of.get(id(d))
        side = heard[i]['sender'] if i is not None else sides.get(d.get('sender'))
        hit = False
        for s in [side] if side else list(streams):
            sent = t['keyings'][i]['start'] if i is not None else at[id(d)]-delays[s]
            # A keying carries only bytes offered before it began. Every transfer starts with the same
            # prefix, so a chunk that fits more than one transfer not yet located is not credited to either.
            spans = [k for offered, lo, hi in t['segments'][s] if offered <= sent and (k := streams[s].find(data, lo, hi)) >= 0]
            open_ = [k for k in spans if not located[s][k:k+len(data)].all()]
            if len(open_) == 1:
                located[s][open_[0]:open_[0]+len(data)] = True
            elif open_:
                ambiguous[s] += len(data)
            if spans:
                hit = True
                break
        false_bytes += 0 if hit else len(data)

    def window(kind, lo, hi):
        if lo is None or hi is None or hi < join:
            return dict(truth=0, recognized=0)
        return dict(truth=1, recognized=int(any(d.get('kind') == kind and lo-slack <= at[id(d)] <= hi+slack for d in rows)))
    after = [k['end'] for k, raw in zip(heard, t['keyings']) if t['close'] is not None and raw['start'] >= t['close']]
    turns = [(a, b) for a, b in zip(whole, whole[1:]) if heard[a]['sender'] != heard[b]['sender']]
    hours = (end-join)/RATE/3600
    reported = any(d.get('integrity') is not None for d in rows)
    # Only frames of known type carry a known session ID; a few always carry FF.
    sessions = [('ff' if k['frame_type'].startswith('ConReq') or k['frame_type'] in UNSESSIONED else t['session'], d.get('session'))
                for k, d in pairs if k['frame_type'] is not None and t['session'] is not None]
    named = lambda i: sides.get(matched[i].get('sender')) == heard[i]['sender']
    return dict(
        frames=dict(truth=len(whole), found=len(found),
                    found_intact=sum(any(d.get('integrity') is True for d in heard_by[i]) for i in found) if reported else None,
                    by_sender={s: [sum(heard[i]['sender'] == s for i in found), sum(heard[i]['sender'] == s for i in whole)] for s in 'AB'},
                    by_type=dict(sorted(by_type.items()))),
        cut=dict(truth=len(cut), found=sum(i in matched for i in cut)),
        sender=tally([(t['calls'][k['sender']], d.get('sender')) for k, d in pairs]),
        frame_type=tally([(k['frame_type'], d.get('frame_type')) for k, d in pairs if k['frame_type'] is not None]),
        session=dict(tally(sessions), not_applicable=len(pairs)-len(sessions)),
        duplicates=duplicates, false_frames=false, false_per_hour=false/hours if hours > 0 else None,
        time_error_s=spread([abs(at[id(d)]-k['start'])/RATE for k, d in pairs]),
        payload={s: dict(bytes=len(v), located=int(located[s].sum()), ambiguous=ambiguous[s]) for s, v in streams.items()},
        false_bytes=false_bytes,
        opening=window('opening', heard[0]['start'] if heard else None, t['opening']),
        turns=dict(truth=len(turns), recognized=sum(a in matched and b in matched for a, b in turns),
                   named=sum(a in matched and b in matched and named(a) and named(b) for a, b in turns)),
        close=window('close', t['close']+min(delays.values()) if after else None, max(after, default=None)))


# Monitors.

TEXT = ('kind', 'frame_type', 'sender', 'session')


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def problem(row, seconds):
    if not isinstance(row, dict):
        return 'is not an object'
    if not finite(row.get('t_s')) or not 0 <= row['t_s'] <= seconds+MARGIN_S:
        return f't_s is not a number of seconds within the {seconds:g} s recording'
    if row.get('end_s') is not None and not finite(row['end_s']):
        return 'end_s is not a finite number or null'
    for key in TEXT:
        if row.get(key) is not None and type(row[key]) is not str:
            return f'{key} is not a string or null'
    if row.get('integrity') is not None and type(row['integrity']) is not bool:
        return 'integrity is not true, false or null'
    if row.get('payload') is not None and not (type(row['payload']) is str and re.fullmatch('([0-9a-fA-F]{2})*', row['payload'])):
        return 'payload is not hex or null'


def json_rows(text, seconds):
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    for n, row in enumerate(rows, 1):
        if reason := problem(row, seconds):
            raise ValueError(f'row {n}: {reason}')
    return rows


# Energy onsets; it exercises the bench, not a protocol.
STUB = '''import json, sys, wave
import numpy as np
with wave.open(sys.argv[1]) as w:
    x = np.frombuffer(w.readframes(w.getnframes()), '<i2')/32767
power = (x[:len(x)//480*480].reshape(-1, 480)**2).mean(axis=1)
edges = np.flatnonzero(np.diff(np.concatenate(([0], power > 1e-4, [0])).astype(int)))
for a, b in zip(edges[::2], edges[1::2]):
    print(json.dumps(dict(t_s=a/100, end_s=b/100)))
'''
MONITORS = {
    'stub': dict(argv=lambda wav: [sys.executable, '-c', STUB, str(wav)], parse=json_rows,
                 sha256=hashlib.sha256(STUB.encode()).hexdigest()),
}


def listen(name, wav, out, seconds):
    monitor = MONITORS[name]
    p = subprocess.run(monitor['argv'](wav), capture_output=True, timeout=TIMEOUT_S)
    out.write_bytes(p.stdout)
    raw = hashlib.sha256(p.stdout).hexdigest()
    if p.returncode:
        raise RuntimeError(f'exit {p.returncode}: {p.stderr.decode(errors="replace")[-400:]}')
    return monitor['parse'](p.stdout.decode(), seconds), raw


# Plan.

def condition_label(snr):
    a, b = snr
    return f'{a:g}' if a == b else f'A{a:g}/B{b:g}'


def build(declaration):
    d = dict(declaration)
    if set(d)-DECLARED:
        raise ValueError(f'unknown declaration fields: {sorted(set(d)-DECLARED)}')
    monitors, models, joins = d.get('monitors') or [], d.get('models') or ['awgn/1'], d.get('joins') or ['whole']
    if not monitors or set(monitors)-set(MONITORS):
        raise ValueError(f'monitors are some of {sorted(MONITORS)}')
    if set(models)-{'awgn/1', *PRESETS}:
        raise ValueError('models are awgn/1 or a Watterson preset')
    if set(joins)-set(JOINS):
        raise ValueError(f'joins are some of {JOINS}')
    snrs = []
    for snr in d.get('snr_db') or [20]:
        pair = [snr, snr] if type(snr) in (int, float) else snr
        if not isinstance(pair, list) or len(pair) != 2 or any(type(x) not in (int, float) or not -30 <= x <= 60 for x in pair):
            raise ValueError('an SNR is a number or [A->M, B->M], each -30..60 dB')
        snrs.append([float(x) for x in pair])
    replicates = d.get('replicates', 1)
    if type(replicates) is not int or not 1 <= replicates <= 100:
        raise ValueError('replicates is 1..100')
    attempts = []
    for path in d.get('attempts') or []:
        path = Path(path).resolve()
        try:
            t = truth(path)
            attempts.append(dict(path=str(path), sha256=attempt_sha256(path), applicable=True, reason=None,
                                 root_seed=t['root_seed'], truth=summary(t)))
        except Refused as error:
            attempts.append(dict(path=str(path), applicable=False, reason=str(error)))
        except (OSError, KeyError, json.JSONDecodeError) as error:
            raise ValueError(f'{path} is not a finished sweep attempt: {type(error).__name__}: {error}') from error
    if not attempts:
        raise ValueError('a declaration names one or more attempts')
    body = dict(schema=PLAN, code_sha256=code_sha256(), attempts=attempts, monitors=monitors, models=models,
                snr_db=snrs, replicates=replicates, joins=joins)
    return body | dict(plan_sha256=digest(body))


def check(plan):
    if digest({k: v for k, v in plan.items() if k != 'plan_sha256'}) != plan.get('plan_sha256'):
        raise ValueError('the plan was changed after it was written')
    if plan.get('code_sha256') != code_sha256():
        raise ValueError('monitor_conformance.py changed since this plan was written; plan again')
    return plan


# Run.

def run(plan, directory):
    from receipt_producers import write_audio
    directory = Path(directory)
    directory.mkdir(parents=True)
    cells, rows = [], []
    for index, attempt in enumerate(plan['attempts']):
        if not attempt['applicable']:
            rows.append(dict(attempt=index, status='not-applicable', detail=attempt['reason']))
            continue
        if attempt_sha256(attempt['path']) != attempt['sha256']:
            raise ValueError(f'{attempt["path"]} changed since it was planned')
        t = truth(attempt['path'])
        for model, snr, replicate in product(plan['models'], plan['snr_db'], range(plan['replicates'])):
            condition = dict(model=model, snr_db=snr, replicate=replicate, root_seed=attempt['root_seed'])
            heard, receipt, delays = mix(attempt['path'], condition)
            folder = directory/f'{len(cells):04d}'
            folder.mkdir()
            cell = dict(attempt=index, condition=condition, delays=delays, network=receipt, wav_sha256={})
            cells.append(cell)
            key = dict(cell=len(cells)-1, attempt=index, model=model, snr_db=snr, replicate=replicate)
            for join in plan['joins']:
                at = join_sample(t, join, delays)
                if at is None:
                    rows += [dict(key, join=join, monitor=m, status='not-applicable',
                                  detail='the link never opened' if t['opening'] is None else 'no keying followed the opening')
                             for m in plan['monitors']]
                    continue
                if not receipt['receivers']['M']['linear_valid']:
                    rows += [dict(key, join=join, monitor=m, status='invalid-channel', detail='clipping or nonfinite samples at M')
                             for m in plan['monitors']]
                    continue
                wav = folder/f'{join}.wav'
                write_audio(wav, [heard[at:]])
                cell['wav_sha256'][join] = hashlib.sha256(wav.read_bytes()).hexdigest()
                for name in plan['monitors']:
                    row = dict(key, join=join, join_s=at/RATE, monitor=name, sha256=MONITORS[name]['sha256'])
                    try:
                        detections, row['raw_sha256'] = listen(name, wav, folder/f'{join}-{name}.out', (len(heard)-at)/RATE)
                        row.update(status='ok', detail=None, scores=score(t, detections, delays=delays, join=at, end=len(heard)))
                    # Whatever a monitor prints ends its row, never the run.
                    except (RuntimeError, ValueError, TypeError, OverflowError, subprocess.TimeoutExpired) as error:
                        row.update(status='monitor-error', detail=f'{type(error).__name__}: {error}')
                    rows.append(row)
    result = dict(schema=SCHEMA, plan_sha256=plan['plan_sha256'], code_sha256=code_sha256(), cells=cells, rows=rows)
    return json.loads(json.dumps(result, default=lambda o: o.item()))


def collect(result):
    """Share of frames recovered, by monitor, model and join, then by SNR: the mean over attempts and replicates."""
    table = {}
    for row in result['rows']:
        if row['status'] != 'ok' or not row['scores']['frames']['truth']:
            continue
        frames = row['scores']['frames']
        shares = table.setdefault((row['monitor'], row['model'], row['join']), {}).setdefault(condition_label(row['snr_db']), [])
        shares.append(frames['found']/frames['truth'])
    return {key: {snr: sum(v)/len(v) for snr, v in by_snr.items()} for key, by_snr in table.items()}


def text(plan, result):
    lines = [f'attempt {i}: {a["path"]}' + ('' if a['applicable'] else f' (not applicable: {a["reason"]})')
             for i, a in enumerate(plan['attempts'])]
    lines.append('share of frames recovered by SNR at M (dB):')
    for (monitor, model, join), by_snr in collect(result).items():
        lines.append(f'  {monitor} {model} {join}: ' + ', '.join(f'{snr} {share:.2f}' for snr, share in by_snr.items()))
    failed = {}
    for row in result['rows']:
        if row['status'] not in ('ok', 'not-applicable'):
            failed[row['status']] = failed.get(row['status'], 0)+1
    lines += [f'{status}: {count} rows' for status, count in sorted(failed.items())]
    return '\n'.join(lines)+'\n'


def load(path):
    path = Path(path)
    raw = path.read_bytes()
    return json.loads(raw) if path.suffix == '.json' else tomllib.loads(raw.decode())


def main(argv=None):
    p = argparse.ArgumentParser(prog='hfinterop monitor', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('plan', help='write RUN/plan.json')
    q.add_argument('declaration', type=Path, help='TOML or JSON declaration')
    q.add_argument('--out', type=Path, required=True)
    q = sub.add_parser('run', help='run the plan, then write the result')
    q.add_argument('run', type=Path)
    args = p.parse_args(argv)
    from interop_sweep import exclusive_json
    try:
        if args.command == 'plan':
            if args.out.exists():
                p.error('--out must be a fresh directory')
            plan = build(load(args.declaration))
            args.out.mkdir(parents=True)
            exclusive_json(args.out/'plan.json', plan)
            print(json.dumps(dict(run=str(args.out), plan_sha256=plan['plan_sha256'])))
            return 0
        plan = check(json.loads((args.run/'plan.json').read_text()))
        if (args.run/'result.json').exists():
            raise ValueError(f'{args.run} already has a result')
        if (args.run/'cells').exists():
            raise ValueError(f'{args.run/"cells"} is left from a run that did not finish; plan again into a fresh directory')
        try:
            result = run(plan, args.run/'cells')
        except BaseException:
            shutil.rmtree(args.run/'cells', ignore_errors=True)
            raise
        exclusive_json(args.run/'result.json', result)
        (args.run/'summary.txt').write_text(text(plan, result))
        print(text(plan, result), end='')
        return 0 if all(r['status'] in ('ok', 'not-applicable') for r in result['rows']) else 1
    except (ValueError, RuntimeError, OSError, tomllib.TOMLDecodeError) as error:
        print(f'monitor: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
