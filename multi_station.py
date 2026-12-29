# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Three or more live stations on one channel: who keyed, what arrived, and which transmissions overlapped
where they were heard.

  plan   read a declaration (TOML or JSON), resolve its stations, write RUN/plan.json
  run    run the plan once, then write RUN/result.json and RUN/summary.txt

A declaration names stations A, B, C... as PROTOCOL:KIT, the sessions among them (each station calls or
answers in one), the default path and any per-path changes, "none" where a pair cannot hear each other:

  seconds = 120
  [channel]
  snr_db = 20
  [stations]
  A = "ardop1:ardopcf"
  B = "ardop1:ardopcf"
  C = "ardop1:ardopcf"
  D = "ardop1:ardopcf"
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
import argparse
from contextlib import ExitStack
from dataclasses import fields
import hashlib
import json
from pathlib import Path
import re
import secrets
import sys
import time
import tomllib

import numpy as np

from interop_channel import RATE, ChannelSpec, Network, Spans
from interop_ipc import HostSuspended

PLAN = 'hfinterop.multi-station-plan/1'
SCHEMA = 'hfinterop.multi-station/1'
GROUP = 'multi-station/1'
STATIONS = 'ABCDEFGHIJ'
CHANNEL = dict(model='awgn/1', snr_db=20., receive_gain=.25, headroom_profile='fixed-rx-quarter/1')
FIXED = {'schema', 'root_seed_hex', 'realization_group', 'replicate', 'direction', 'horizon_samples'}
PATH_FIELDS = {f.name for f in fields(ChannelSpec)}-FIXED
WORKERS = ('ardop-pipe', 'native-pipe', 'native-host-pipe', 'staged-pipe')
MIRRORED = ('offset_hz', 'drift_hz_per_s', 'phase0_rad')
TAIL_S = 2
DECLARED = {'seconds', 'seed', 'wall_s', 'channel', 'stations', 'sessions', 'paths', 'front_end'}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def code_sha256():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def call_of(side):
    return f'N{STATIONS.index(side)}CALL'


# Plan.

def renamable(descriptor):
    """Whether the adapter takes calls other than stations A's and B's."""
    worker = descriptor.get('worker') or {}
    return worker.get('kind') in WORKERS and worker.get('protocol') != 'pactor' and not (worker.get('throughput') or {}).get('endpoint')


def resolve(protocol, kit):
    from sweep_backends import resolve as backend
    from modem_report import bandwidth
    descriptor = backend(protocol, kit, 'adapter-default')
    if descriptor['status'] != 'ready':
        return dict(applicable=False, reason=descriptor['reason'])
    worker = descriptor.get('worker') or {}
    if worker.get('clock_contract') != 'staged-sample/1':
        return dict(applicable=False, reason='its adapter does not run on the staged sample clock')
    if not renamable(descriptor):
        return dict(applicable=False, reason='its adapter names only stations A and B')
    return dict(applicable=True, reason=None, descriptor=descriptor, bandwidth_hz=bandwidth(descriptor['bandwidths_hz']))


def path_spec(plan, i, j, values):
    return ChannelSpec(**values, root_seed_hex=plan['root_seed'], realization_group=GROUP, replicate=0, direction=f'{i}->{j}',
                       horizon_samples=round((plan['seconds']+TAIL_S+1)*RATE))


def network(plan, sources=()):
    stations = list(plan['stations'])
    paths = {(i, j): None if value == 'none' else path_spec(plan, i, j, value)
             for i, row in plan['paths'].items() for j, value in row.items()}
    return Network(stations, paths, sources=sources)


def build(declaration, *, seed=None, resolver=None):
    try:
        return expand(declaration, seed, resolver or resolve)
    except (TypeError, AttributeError, KeyError) as error:
        raise ValueError(f'malformed declaration: {type(error).__name__}: {error}') from error


def mirror(values):
    """A reverse path's defaults, with oscillator offset, drift and phase negated as Duplex does."""
    return {k: -v if k in MIRRORED else v for k, v in values.items()}


def expand(declaration, seed, resolver):
    d = dict(declaration)
    if set(d)-DECLARED:
        raise ValueError(f'unknown declaration fields: {sorted(set(d)-DECLARED)}')
    seed = d.get('seed', seed) or secrets.token_hex(16)
    if not isinstance(seed, str) or not re.fullmatch('[0-9a-f]{32}', seed):
        raise ValueError('the root seed is 32 lowercase hexadecimal digits')
    seconds, wall = d.get('seconds', 120), d.get('wall_s', 3600)
    if type(seconds) not in (int, float) or not 0 < seconds <= 3600 or type(wall) not in (int, float) or wall <= 0:
        raise ValueError('seconds is 0..3600 of simulated time and wall_s is positive')
    declared = d.get('stations') or {}
    sides = sorted(declared)
    if len(sides) < 2 or sides != list(STATIONS[:len(sides)]):
        raise ValueError(f'stations are A, B, C... in order, two to {len(STATIONS)}')
    stations = {}
    for side in sides:
        protocol, _, kit = str(declared[side]).partition(':')
        if not kit or ':' in kit:
            raise ValueError(f'station {side} is PROTOCOL:KIT')
        entry = resolver(protocol, kit)
        if not entry['applicable']:
            raise ValueError(f'station {side} ({protocol}:{kit}) is inapplicable: {entry["reason"]}')
        stations[side] = dict(station=f'{protocol}:{kit}', protocol=protocol, kit=kit, call=call_of(side),
                              descriptor=entry['descriptor'], bandwidth_hz=entry['bandwidth_hz'])
    sessions, seen = [], set()
    for s in d.get('sessions') or []:
        if not isinstance(s, dict):
            raise TypeError('a session is a table')
        s = dict(s)
        caller, called, at, size = s.pop('caller', None), s.pop('called', None), s.pop('at_s', None), s.pop('bytes', None)
        if s or caller not in stations or called not in stations or caller == called:
            raise ValueError('a session is {caller, called, at_s, bytes} between two declared stations')
        if {caller, called} & seen:
            raise ValueError('each station calls or answers in one session')
        seen |= {caller, called}
        if type(at) not in (int, float) or not 0 <= at < seconds or type(size) is not int or not 1 <= size <= 65536:
            raise ValueError('a session starts within the run and carries 1..65536 bytes')
        if stations[caller]['protocol'] != stations[called]['protocol'] or \
                stations[caller]['bandwidth_hz'] != stations[called]['bandwidth_hz']:
            raise ValueError(f'session {caller}->{called}: both stations share protocol and bandwidth')
        sessions.append(dict(caller=caller, called=called, at_s=float(at), bytes=size, bandwidth_hz=stations[caller]['bandwidth_hz']))
    if seen != set(stations):
        raise ValueError(f'stations {", ".join(sorted(set(stations)-seen))} have no session')
    default = dict(CHANNEL, **(d.get('channel') or {}))
    changes = d.get('paths') or {}
    paths = {i: {j: mirror(default) if j < i else default for j in sides if j != i} for i in sides}
    for name, value in changes.items():
        i, _, j = name.partition('->')
        if i not in stations or j not in stations or i == j:
            raise ValueError(f'path {name} is "I->J" between two declared stations')
        if value != 'none' and not isinstance(value, dict):
            raise ValueError(f'path {name} is "none" or a table of channel fields')
        paths[i][j] = 'none' if value == 'none' else dict(mirror(default) if j < i else default, **value)
    for values in [default, *(v for row in paths.values() for v in row.values() if v != 'none')]:
        if set(values)-PATH_FIELDS:
            raise ValueError(f'path fields are {sorted(PATH_FIELDS)}')
    front_end = None
    if d.get('front_end'):
        from front_end import declare, plan_record
        if declared_rigs := declare(d['front_end'], tuple(sides)):
            front_end = plan_record(declared_rigs)
    body = dict(schema=PLAN, root_seed=seed, code_sha256=code_sha256(), seconds=seconds, wall_s=wall, stations=stations,
                sessions=sessions, channel=default, paths=paths, front_end=front_end)
    body = json.loads(json.dumps(body))
    body['topology'] = network(body).topology
    return body | dict(plan_sha256=digest(body))


def check(plan):
    if digest({k: v for k, v in plan.items() if k != 'plan_sha256'}) != plan.get('plan_sha256'):
        raise ValueError('the plan was changed after it was written')
    if plan.get('code_sha256') != code_sha256():
        raise ValueError('multi_station.py changed since this plan was written; plan again')
    return plan


# Run.

def session_of(plan, side):
    return next(s for s in plan['sessions'] if side in (s['caller'], s['called']))


def station_cell(plan, side):
    s, station = session_of(plan, side), plan['stations'][side]
    peer = s['called'] if side == s['caller'] else s['caller']
    kits = plan['stations'][s['caller']]['kit'], plan['stations'][s['called']]['kit']
    return dict(protocol=station['protocol'], a=kits[0], b=kits[1], caller=s['caller'],
                bandwidth_hz=s['bandwidth_hz'], surface='adapter-default', self_control=True,
                channel=dict(root_seed_hex=plan['root_seed']), replicate=0,
                calls={side: dict(call=call_of(side), remote=call_of(peer), caller=side == s['caller'])},
                resolved=dict(endpoints=[plan['stations'][s['caller']]['descriptor'], plan['stations'][s['called']]['descriptor']],
                              native_controls=dict(registered=True, compression='OFF', busy_policy='native-default',
                                                   host_chunk_bytes=256),
                              deadlines=dict(wall_seconds=plan['wall_s'])))


def endpoint_for(cell, descriptor):
    from sweep_runner import ArdopEndpoint, ProcessEndpoint
    return ArdopEndpoint if descriptor['worker']['kind'] == 'ardop-pipe' else ProcessEndpoint


def payload(plan, session):
    return hashlib.shake_256(f'{plan["root_seed"]}:{session["caller"]}->{session["called"]}'.encode()).digest(session['bytes'])


class WallLimit(Exception):
    pass


class Run:
    """Every station on one sample clock and network; sessions placed at their times."""
    def __init__(self, plan, directory, *, make_endpoint, revalidate):
        from sweep_runner import SampleClock
        self.plan, self.directory = plan, Path(directory)
        self.stack = ExitStack()
        self.network = network(plan)
        self.sides = self.network.stations
        self.keyings = {s: Spans() for s in self.sides}
        self.hashes = {f'{k}-{s.lower()}': hashlib.sha256() for k in ('tx', 'rx') for s in self.sides}
        self.sessions = [dict(s, payload=payload(plan, s), called_sample=None, linked_sample=None, sent_sample=None,
                              delivered_sample=None, closed_sample=None, dropped_sample=None, corrupt_sample=None)
                         for s in plan['sessions']]
        self.ends, self.status = {}, []
        self.began = time.monotonic()
        try:
            self.journal = self.stack.enter_context((self.directory/'events.jsonl').open('x'))
            for side in self.sides:
                cell = station_cell(plan, side)
                revalidate(cell)
                descriptor = plan['stations'][side]['descriptor']
                self.ends[side] = make_endpoint(cell, descriptor)(descriptor, cell, side, self.directory, self.emit)
                self.stack.callback(self.ends[side].close)
            seam = None
            if plan['front_end']:
                from realtime import Seam
                seam = Seam(dict(resolved={}, front_end=plan['front_end']))
            self.seam = seam
            self.clock = SampleClock(self.ends, self.network, record=self.record, seam=seam)
        except BaseException:
            self.stack.close()
            raise

    @property
    def now(self):
        return self.clock.now

    def emit(self, event):
        self.journal.write(json.dumps(event, sort_keys=True, default=str)+'\n')

    def record(self, *streams):
        n = len(self.sides)
        end = streams[-1]
        for side, x, heard in zip(self.sides, streams[:n], streams[n:2*n]):
            self.keyings[side].add(x, end-len(x))
            self.hashes[f'tx-{side.lower()}'].update(np.asarray(x, '<f8').tobytes())
            self.hashes[f'rx-{side.lower()}'].update(np.asarray(heard, '<f8').tobytes())
        if time.monotonic()-self.began > self.plan['wall_s']:
            raise WallLimit(f'wall-clock limit of {self.plan["wall_s"]} s reached')

    def command(self, side, line):
        self.clock.command(side, line, self.now)

    def place(self):
        """Host commands due at this sample, from each session's state."""
        for s in self.sessions:
            caller, called = self.ends[s['caller']], self.ends[s['called']]
            up = all(e.connected_sample is not None and e.disconnected_sample is None for e in (caller, called))
            if s['called_sample'] is None:
                if self.now >= round(s['at_s']*RATE):
                    s['called_sample'] = self.now
                    self.command(s['caller'], 'CONNECT')
                continue
            got = bytes(called.got)
            if s['corrupt_sample'] is None and not s['payload'].startswith(got):
                s['corrupt_sample'] = self.now
            # Bytes that arrive on the sample the link drops still arrived.
            if s['sent_sample'] is not None and s['delivered_sample'] is None and got == s['payload']:
                s['delivered_sample'] = self.now
                if up:
                    self.command(s['caller'], 'DISCONNECT')
            if up and s['linked_sample'] is None:
                s['linked_sample'] = self.now
            if s['linked_sample'] is not None and s['closed_sample'] is None and any(e.disconnected_sample is not None for e in (caller, called)):
                if s['delivered_sample'] is None and s['dropped_sample'] is None:
                    s['dropped_sample'] = self.now
                if all(e.disconnected_sample is not None for e in (caller, called)):
                    s['closed_sample'] = self.now
            if up and s['sent_sample'] is None:
                s['sent_sample'] = self.now
                for start in range(0, len(s['payload']), 256):
                    self.command(s['caller'], 'SEND '+s['payload'][start:start+256].hex())

    def settled(self):
        return all(s['closed_sample'] is not None or s['corrupt_sample'] is not None for s in self.sessions)

    def go(self):
        end = round(self.plan['seconds']*RATE)
        while self.now < end:
            self.place()
            if self.settled():
                end = min(end, self.now+TAIL_S*RATE)
            self.clock.step(min(end, self.now+480))
        self.clock.finish()

    def close(self):
        try:
            self.stack.close()
        finally:
            return {side: getattr(end, 'cleanup_status', 'ok') for side, end in self.ends.items()}


def overlap(a, b):
    return sum(max(0, min(q, s)-max(p, r)) for p, q in a for r, s in b)


def measure(plan, run, outcome, detail, workers):
    now = run.now if run is not None else 0
    t = lambda sample: None if sample is None else round(sample/RATE, 4)
    seconds = lambda spans: [[t(a), t(b)] for a, b in spans]
    sides = list(plan['stations'])
    stations, sessions, collisions = {}, [], {}
    if run is not None:
        for side in sides:
            end = run.ends[side]
            stations[side] = dict(station=plan['stations'][side]['station'], call=plan['stations'][side]['call'],
                                  keyings_s=seconds(run.keyings[side].all(now)),
                                  keyed_s=round(sum(b-a for a, b in run.keyings[side].all(now))/RATE, 4),
                                  received_bytes=len(end.got), connected_s=t(end.connected_sample),
                                  disconnected_s=t(end.disconnected_sample), terminal=end.terminal_type)
        for s in run.sessions:
            got = bytes(run.ends[s['called']].got)
            result = ('corrupt' if s['corrupt_sample'] is not None else 'delivered' if s['delivered_sample'] is not None
                      else 'not-called' if s['called_sample'] is None else 'no-link' if s['linked_sample'] is None
                      else 'link-lost' if s['dropped_sample'] is not None else 'partial')
            sessions.append(dict(caller=s['caller'], called=s['called'], bytes=s['bytes'], outcome=result,
                                 delivered_bytes=len(got) if s['payload'].startswith(got) else None,
                                 **{f'{k}_s': t(s[f'{k}_sample']) for k in ('called', 'linked', 'sent', 'delivered', 'closed', 'dropped')}))
        for receiver in sides:
            heard = run.network.heard_spans(receiver)
            collisions[receiver] = {f'{i}+{k}': round(overlap(heard[i], heard[k])/RATE, 4)
                                    for n, i in enumerate(heard) for k in list(heard)[n+1:]}
    receipt = run.network.receipt() if run is not None else None
    return dict(schema=SCHEMA, plan_sha256=plan['plan_sha256'], outcome=outcome, detail=detail, simulated_s=t(now),
                topology=plan['topology'], stations=stations, sessions=sessions,
                heard_s={j: {i: seconds(v) for i, v in run.network.heard_spans(j).items()} for j in sides} if run else None,
                collisions_s=collisions,
                receivers=receipt['receivers'] if receipt else None,
                paths={k: dict(gain_db=v['gain_db'], receiver_noise=v['receiver_noise'],
                               noise_key=v['channel']['keys']['noise'], linear_valid=v['channel']['linear_valid'])
                       for k, v in receipt['paths'].items()} if receipt else None,
                front_end=run.seam.receipt(run.ends, dict(front_end=plan['front_end']), {}).get('front_end')
                if run is not None and run.seam is not None else None,
                audio_sha256={k: h.hexdigest() for k, h in run.hashes.items()} if run else None,
                workers=workers)


def execute(plan, directory, *, make_endpoint=endpoint_for, revalidate=None):
    """Run the plan once in a fresh DIRECTORY and return its result."""
    if revalidate is None:
        from sweep_backends import revalidate
    directory = Path(directory)
    directory.mkdir(parents=True)
    run, outcome, detail = None, 'ok', None
    try:
        run = Run(plan, directory, make_endpoint=make_endpoint, revalidate=revalidate)
        run.go()
    except Exception as error:
        outcome = ('wall-limit' if isinstance(error, WallLimit) else 'host-suspended' if isinstance(error, HostSuspended)
                   else 'ipc-watchdog' if isinstance(error, TimeoutError)
                   else 'adapter-error' if run is None else 'station-fault')
        detail = f'{type(error).__name__}: {error}'
    finally:
        workers = run.close() if run is not None else {}
    return json.loads(json.dumps(measure(plan, run, outcome, detail, workers), default=lambda o: o.item()))


def text(plan, result):
    sides = list(plan['stations'])
    lines = [f'{side} {plan["stations"][side]["station"]} {plan["stations"][side]["call"]}' for side in sides]
    lines.append('paths (snr_db, transmitter by row, receiver by column):')
    lines.append('     ' + ''.join(f'{j:>7}' for j in sides))
    for i in sides:
        cells = ['-' if i == j else 'none' if plan['topology'][i][j] == 'none' else f'{plan["topology"][i][j]["snr_db"]:g}'
                 for j in sides]
        lines.append(f'  {i}  ' + ''.join(f'{c:>7}' for c in cells))
    if result['outcome'] != 'ok':
        lines.append(f'{result["outcome"]}: {result["detail"]}')
    for s in result['sessions']:
        lines.append(f'{s["caller"]}->{s["called"]}: {s["outcome"]}, {s["delivered_bytes"]}/{s["bytes"]} bytes, '
                     f'linked {s["linked_s"]} s, delivered {s["delivered_s"]} s')
    for side, entry in result['stations'].items():
        lines.append(f'{side} keyed {entry["keyed_s"]} s in {len(entry["keyings_s"])} keyings')
    for receiver, pairs in result['collisions_s'].items():
        heard = [f'{k} {v:g} s' for k, v in pairs.items() if v]
        if heard:
            lines.append(f'at {receiver}: ' + ', '.join(heard) + ' overlapping')
    return '\n'.join(lines)+'\n'


def load(path):
    path = Path(path)
    raw = path.read_bytes()
    return json.loads(raw) if path.suffix == '.json' else tomllib.loads(raw.decode())


def main(argv=None):
    p = argparse.ArgumentParser(prog='hfinterop multi-station', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('plan', help='write RUN/plan.json')
    q.add_argument('declaration', type=Path, help='TOML or JSON declaration')
    q.add_argument('--seed', help='32 hexadecimal digits; a declared seed wins; drawn and recorded when neither is given')
    q.add_argument('--out', type=Path, required=True)
    q = sub.add_parser('run', help='run the plan, then write the result')
    q.add_argument('run', type=Path)
    args = p.parse_args(argv)
    from interop_sweep import exclusive_json
    try:
        if args.command == 'plan':
            if args.out.exists():
                p.error('--out must be a fresh directory')
            plan = build(load(args.declaration), seed=args.seed)
            args.out.mkdir(parents=True)
            exclusive_json(args.out/'plan.json', plan)
            print(json.dumps(dict(run=str(args.out), root_seed=plan['root_seed'], plan_sha256=plan['plan_sha256'])))
            return 0
        plan = check(json.loads((args.run/'plan.json').read_text()))
        if (args.run/'result.json').exists():
            raise ValueError(f'{args.run} already has a result')
        if (args.run/'run').exists():
            raise ValueError(f'{args.run/"run"} is left from a run that did not finish; plan again into a fresh directory')
        result = execute(plan, args.run/'run')
        exclusive_json(args.run/'result.json', result)
        (args.run/'summary.txt').write_text(text(plan, result))
        print(text(plan, result), end='')
        return 0 if result['outcome'] == 'ok' else 1
    except (ValueError, RuntimeError, OSError, tomllib.TOMLDecodeError) as error:
        print(f'multi-station: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
