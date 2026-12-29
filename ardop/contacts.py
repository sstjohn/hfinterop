# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""A Burst contact matrix: two Burst kits calling each other and each with itself, on the same channel
and station seeds in every cell, so a cross contact shows where it differs from either self-pair."""
import collections
import difflib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib

from ardop.burst import AGREEMENT_SECONDS, WARM_SECONDS, streams
from ardop.contracts import BLOCK, BURST_CALLS, BURST_KITS, BURST_WIDTHS, RATE, capabilities, digest, payload
from ardop.pair import ProtocolFailure
from ardop.scenarios import ScenarioPair, chosen, findings, id_keyings, session, sessions, summary as scenario_summary

SCHEMA = 'hfinterop.ardop-burst-contacts/2'
TRAFFIC = ('one-way', 'both-ways', 'turns')
CHANGES = ('bytes', 'max_key_s')
SPEC_FIELDS = ('model', 'noise_enabled', 'offset_hz')
IMPAIRMENTS = ('clock_ppm', 'lose', 'cut', 'keep_s')
# A station step that takes this long has used most of the tightest wall watchdog (50 s for a
# grant to the ARDOP 2 TNC); the contact is set aside rather than scored.
STARVED_S = 20
WATCHDOGS = ('IPC read stall', 'IPC write stall', 'cell wall watchdog', 'did not reach the sample boundary')
UNSCORED = ('starved', 'not-exercised', 'error', 'harness-error', 'not-applicable')
TIMING_LINES = ('CMD PTT ', 'CMD BUSY ', 'CMD BUFFER ')
RECORDING_BYTES_PER_SECOND = 2 * 2 * 2 * RATE
RESULT_BYTES = 1_200_000


def other(label): return 'B' if label == 'A' else 'A'


def ladder(plan, width):
    """SNR in 2500 Hz for each rung, holding the rung's SNR inside the contact's own width."""
    return [round(snr - 10 * math.log10(2500 / width)) for snr in plan['in_band_snr_db']]


def channels(plan, width):
    """(name, ChannelSpec fields, impairments) for every channel of one width."""
    top = ladder(plan, width)[0]
    found = []
    for name, value in plan['channels'].items():
        if set(value) - {'ladder', *SPEC_FIELDS, *IMPAIRMENTS}: raise ValueError(f'channel {name}: unknown field')
        rungs = zip(plan['in_band_snr_db'], ladder(plan, width)) if value.get('ladder') else [(None, top)]
        for in_band, snr in rungs:
            spec = {'model': 'awgn/1', 'snr_db': snr, **{k: v for k, v in value.items() if k in SPEC_FIELDS}}
            if spec.get('noise_enabled', True) and snr < 0: spec.update(headroom_profile='fixed-rx-quarter/1', receive_gain=.25)
            found.append((name if in_band is None else f'{name}+{in_band}', spec, {k: v for k, v in value.items() if k in IMPAIRMENTS}))
    return found


def pairs(plan):
    """Pair name (caller>callee), kit A, kit B and caller: each kit with itself, and the two kits with each
    as station A and as station B, each station calling. Each station of a cross contact meets the channel
    and seeds of the same station of its own kit's self-pair, and each self-pair station is met by exactly
    one cross contact."""
    x, y = plan['kits']
    selves = [(k, k) for k in (x, y)]
    return [(f'{(a, b)[caller == "B"]}>{(b, a)[caller == "B"]}', a, b, caller) for a, b in (*selves, (x, y), (y, x)) for caller in 'AB']


def contacts(plan, seeds=(None,)):
    """Every contact of the matrix, cell by cell, once for each seed; None is the plan's own seed."""
    if plan.get('schema') != SCHEMA or not re.fullmatch('[0-9a-f]{32}', plan.get('seed_hex', '')):
        raise ValueError(f'plan needs schema {SCHEMA} and a 128-bit seed_hex')
    kits = plan.get('kits', ())
    if len(kits) != 2 or len(set(kits)) != 2 or set(kits) - set(BURST_KITS): raise ValueError('kits must be two Burst kits')
    if set(kits) - set(plan['estimate']['wall_per_second']): raise ValueError('wall_per_second needs every kit')
    if set(plan['calls']) - set(BURST_CALLS) or set(plan['widths']) - set(BURST_WIDTHS) or set(plan['traffic']) - set(TRAFFIC):
        raise ValueError('unknown call, width or traffic')
    rows = []
    for call in plan['calls']:
        for width in plan['widths']:
            for traffic in plan['traffic']:
                for name, spec, impairment in channels(plan, width):
                    key = f'{call}/{width}/{traffic}/{name}'
                    case = dict(name=key, kind='contact', call=call, width=width, traffic=traffic, channel_name=name,
                                bytes=plan['bytes'][str(width)], turns=plan['turns'], deadline_s=plan['deadline_s'], **impairment)
                    for seed in seeds:
                        for pair, a, b, caller in pairs(plan):
                            row = session(plan['seed_hex'], case | ({'seed': seed} if seed else {}), a, b, caller, spec)
                            rows.append(dict(row, pair=pair))
    if len({r['id'] for r in rows}) != len(rows): raise ValueError('two contacts are the same')
    return rows


def extras(plan):
    """The plan's extra cells: contacts of the matrix on their own seeds, each with its bytes changed or with
    max_key_s (as a station's rig sets it) at each station whose kit takes one, under a name that says so. A
    max_key_s cell leaves out pairs where neither station takes it."""
    found = {}
    for r in contacts(plan): found.setdefault(r['case']['name'], []).append(r)
    rows = []
    for entry in plan['extra']['contacts']:
        entry = {'contact': entry} if isinstance(entry, str) else entry
        if entry.get('contact') not in found or set(entry) - {'contact', *CHANGES}: raise ValueError(f'extra set: unknown contact or field in {entry}')
        changes = {k: entry[k] for k in CHANGES if k in entry}
        name = ' '.join([entry['contact'], *(f'{k}={v}' for k, v in changes.items())])
        for r in found[entry['contact']]:
            case = {k: v for k, v in r['case'].items() if k != 'duplex'} | changes | {'name': name}
            if changes: case['seeds_from'] = entry['contact']
            row = session(plan['seed_hex'], case, r['a'], r['b'], r['caller'], r['channel'])
            if 'max_key_s' in changes:
                limited = [label for label, kit in zip('AB', (r['a'], r['b'])) if capabilities()[kit].get('rig_max_key_s')]
                if not limited: continue
                row = {k: v for k, v in row.items() if k != 'id'}
                row['environment'] = row['environment'] | {label: row['environment'].get(label, {}) | {'HFINTEROP_MAX_KEY_S': str(changes['max_key_s'])}
                                                           for label in limited}
                row['id'] = digest(row)
            rows.append(dict(row, pair=r['pair']))
    if len({r['id'] for r in rows}) != len(rows): raise ValueError('two extra contacts are the same')
    return rows


def items(plan, directory, cells=None):
    """Contacts, or those of the named cells, and the scenario sessions, all for the plan's kits, each with
    its estimated wall seconds."""
    scenario_plan = tomllib.loads((Path(directory) / plan['scenarios']).read_text()) | dict(kits=plan['kits'])
    return sized(plan, [dict(row=r, kind='contact') for r in contacts(plan) if cells is None or r['case']['name'] in cells] +
                 [dict(row=r, kind='scenario') for r in sessions(scenario_plan)])


def sized(plan, found):
    """Each item's simulated seconds, and its wall seconds at the slower of its kits' wall_per_second."""
    rates = plan['estimate']['wall_per_second']
    for item in found:
        row = item['row']; rate = max(rates.get(row['a'], 0), rates.get(row['b'], 0))
        if not rate: raise ValueError(f"wall_per_second names neither {row['a']} nor {row['b']}")
        item['simulated'] = estimate(plan, row)
        item['seconds'] = item['simulated'] * rate
    return found


def estimate(plan, row):
    """Simulated seconds for one item, from the plan's assumed goodputs and slowdowns."""
    e = plan['estimate']; case = row['case']
    if case['kind'] != 'contact': return e['setup_s'] + case.get('seconds', 0) + e['scenario_s']
    family, _, rung = case['channel_name'].partition('+')
    slowdown = e['slowdown'].get(family, 1)
    if rung: slowdown = slowdown[plan['in_band_snr_db'].index(int(rung))]
    total = case['bytes'] * (2 if case['traffic'] == 'both-ways' else 1)
    seconds = min(case['deadline_s'], total * 8 / e['goodput_bps'][str(case['width'])] * slowdown)
    return e['setup_s'] + seconds + (case['turns'] * e['turn_s'] if case['traffic'] == 'turns' else 0)


def shards(plan, directory):
    """Named shards: the short set in plan['short']['shards'], the seeds set (plan['seeds']['count'] more
    seeds of each of its contacts) in plan['seeds']['shards'], the releases set (the short cells and every
    scenario for plan['releases']['kits']) in plan['releases']['shards'], the extra cells in plan['extra']['shards'],
    and the whole plan in as many shards as keep each under plan['shard_hours'], and at least eight. Self-pairs of
    plan['optional']['kits'] leave the short set and the whole plan for the optional set in plan['optional']['shards']. Longest
    first, each to the lightest shard, so shards come out even."""
    optional = plan.get('optional', dict(kits=[], shards=0))
    if set(optional) != {'kits', 'shards'} or set(optional['kits']) - set(plan['kits']) or optional['shards'] < bool(optional['kits']):
        raise ValueError('the optional set names some of the plan kits and its shards')
    def alone(i): return i['row']['a'] == i['row']['b'] in optional['kits']
    every = items(plan, directory)
    spare, whole = [i for i in every if alone(i)], [i for i in every if not alone(i)]
    short = plan['short']
    named = set(short['contacts'])
    picked = [i for i in whole if i['kind'] == 'contact' and i['row']['case']['name'] in named]
    picked += [i for i in whole if i['kind'] == 'scenario' and chosen(i['row'], short['sessions'])]
    if {i['row']['case']['name'] for i in picked if i['kind'] == 'contact'} != named: raise ValueError('short set names an unknown contact')
    limit = plan['shard_hours'] * 3600
    count = max(8, math.ceil(sum(i['seconds'] for i in whole) / (.9 * limit)))
    found = {**pack(picked, short['shards'], 'short'), **pack(whole, count, 'full')}
    if spare: found.update(pack(spare, optional['shards'], 'optional'))
    if seeds := plan.get('seeds'):
        extra = sized(plan, [dict(row=r, kind='contact') for r in contacts(plan, range(1, seeds['count'] + 1))
                             if r['case']['name'] in seeds['contacts']])
        if {i['row']['case']['name'] for i in extra} != set(seeds['contacts']): raise ValueError('seeds set names an unknown contact')
        found.update(pack(extra, seeds['shards'], 'seeds'))
    if releases := plan.get('releases'):
        found.update(pack(items(plan | dict(kits=releases['kits']), directory, named), releases['shards'], 'releases'))
    if extra := plan.get('extra'):
        found.update(pack(sized(plan, [dict(row=r, kind='contact') for r in extras(plan)]), extra['shards'], 'extra'))
    return found


def pack(chosen_items, count, prefix):
    bins = [[] for _ in range(count)]
    for item in sorted(chosen_items, key=lambda i: (-i['seconds'], i['row']['id'])):
        min(bins, key=lambda b: sum(i['seconds'] for i in b)).append(item)
    width = len(str(count))
    return {f'{prefix}-{n + 1:0{width}d}': sorted(b, key=lambda i: (i['kind'], i['row']['case']['name'], i['row'].get('pair', ''), i['row']['caller']))
            for n, b in enumerate(bins)}


def size(shard_map, prefix, jobs):
    """Contacts, wall hours at `jobs` at once, and disk if all pass and if every one fails."""
    chosen_items = [i for name, b in shard_map.items() if name.startswith(prefix + '-') for i in b]
    loads = sorted((sum(i['seconds'] for i in b) for name, b in shard_map.items() if name.startswith(prefix + '-')), reverse=True)
    lanes = [0.] * jobs
    for load in loads: lanes[lanes.index(min(lanes))] += load
    simulated = sum(i['simulated'] for i in chosen_items)
    return dict(items=len(chosen_items), contacts=sum(i['kind'] == 'contact' for i in chosen_items), shards=len(loads),
                longest_shard_h=max(loads) / 3600, wall_h=max(lanes) / 3600,
                disk_all_pass_gb=len(chosen_items) * RESULT_BYTES / 1e9,
                disk_all_fail_gb=(len(chosen_items) * RESULT_BYTES + simulated * RECORDING_BYTES_PER_SECOND) / 1e9)


class ContactPair(ScenarioPair):
    """One contact that runs to its end whatever the channel does, and records how it went."""
    def execute(self):
        row = self.row; case = row['case']; bounds = row['scenario']['bounds_seconds']
        caller = row['caller']; callee = other(caller)
        self.sent = dict(A=0, B=0); self.sessions = 0
        self.notes.update(close=None, triggered=None)
        for label in 'AB':
            for command in self.prepare(label): self.ends[label].host(command, 0)
        self.boundary(); self.idle(WARM_SECONDS)
        try:
            self.phase = 'connect'; self.notes['called'] = self.at
            self.submit(caller, f"{row['call']} {row['calls'][callee]} 5"); started = self.at + BLOCK
            if not self.until(lambda: all(e.connected for e in self.ends.values()), bounds['connect']):
                for label in 'AB': self.submit(label, 'ABORT')
                self.idle(5)
                return 'complete'
            self.measurements.append(dict(kind='connect', start=started, end=self.at)); self.connected_at = self.at
            self.marks = {label: len(e.got) for label, e in self.ends.items()}
            self.until(lambda: all(streams(e.burst) and streams(e.burst)[-1]['width'] for e in self.ends.values()), AGREEMENT_SECONDS)
            self.phase = 'traffic'; self.notes['traffic_start'] = self.at
            deadline = self.at + case['deadline_s'] * RATE
            for turn in plan_turns(case, caller):
                if not self.exchange(turn, deadline): break
            self.notes['traffic_end'] = self.at
            self.finish(bounds)
            return 'complete'
        finally:
            self.notes.update(sent={label: len(self.expected[other(label)]) for label in 'AB'},
                              scripts=dict(ab=self.ab.script.receipt(), ba=self.ba.script.receipt()),
                              findings={label: findings(e.events) for label, e in self.ends.items()},
                              ids={label: [round(t / RATE, 2) for t in id_keyings(e.events)] for label, e in self.ends.items()},
                              clocks=dict(ab=self.ab.clock.receipt() if self.ab.clock else None,
                                          ba=self.ba.clock.receipt() if self.ba.clock else None))

    def dropped(self): return any(e.ever_connected and not e.connected for e in self.ends.values())

    def timed_out(self):
        """Whether a station told its host of a timeout once connected; ARQTIMEOUT echoes are settings."""
        return any('TIMEOUT' in e['message'].upper() and not e['message'].startswith('CMD ARQTIMEOUT')
                   for end in self.ends.values() for e in end.events if e['at'] >= self.connected_at)

    def until(self, predicate, seconds, *, drop=True):
        """Step until predicate holds or seconds pass; with drop, also stop when a station drops the link."""
        end = self.at + int(seconds * RATE)
        while not predicate() and self.at < end and not (drop and self.dropped()): self.step()
        return predicate()

    def exchange(self, turn, deadline):
        """Offer every sender's bytes in 4 KiB blocks, keeping at most 8 KiB ahead of its receiver, until all
        arrive, the deadline passes or the link drops."""
        left = dict(turn); generation = {s: len(self.expected[other(s)]) for s in turn}
        def arrived(): return all(bytes(self.ends[r].got) == bytes(self.expected[r]) for r in 'AB')
        while self.at < deadline and not self.dropped():
            for sender, remaining in left.items():
                receiver = other(sender); backlog = len(self.expected[receiver]) - len(self.ends[receiver].got)
                if remaining and backlog < 8192:
                    data = payload(min(4096, remaining), sender, generation[sender]); generation[sender] += 1
                    left[sender] -= len(data); self.expected[receiver].extend(data); self.ends[sender].data(data, self.at + BLOCK)
            if not any(left.values()) and arrived(): return True
            self.impair(); self.step()
        return False

    def impair(self):
        """Once the first byte has arrived, lose or cut keyings on both directions."""
        case = self.row['case']
        if self.notes['triggered'] is not None or not any(len(e.got) > self.marks[l] for l, e in self.ends.items()): return
        self.notes['triggered'] = self.at
        for link in (self.ab, self.ba):
            for ordinal in case.get('lose', ()): link.script.lose(self.at, ordinal)
            if 'cut' in case: link.script.cut(self.at, case['cut'], round(case['keep_s'] * RATE))

    def finish(self, bounds):
        def closed(): return not any(e.connected for e in self.ends.values())
        # The stations report a close independently, often a block or more apart, so the close
        # waits for both instead of stopping at the first one.
        if not self.dropped() and all(e.connected for e in self.ends.values()):
            self.phase = 'close'; self.submit(self.row['caller'], 'DISCONNECT')
            if self.until(closed, bounds['close'], drop=False): self.notes['close'] = 'clean'
        if self.notes['close'] is None:
            self.until(closed, bounds['close'], drop=False)
            self.notes['close'] = 'timeout' if self.timed_out() else 'lost'
            for label, end in self.ends.items():
                if end.connected: self.submit(label, 'ABORT')
        self.idle(1)
        self.measurements.append(dict(kind='close', end=self.at))


def plan_turns(case, caller):
    """The traffic as turns, each a {sender: bytes} sent at once."""
    size, callee = case['bytes'], other(caller)
    if case['traffic'] == 'one-way': return [{caller: size}]
    if case['traffic'] == 'both-ways': return [{caller: size, callee: size}]
    return [{(caller, callee)[n % 2]: size // case['turns']} for n in range(case['turns'])]


def shape(line):
    """A host line with its numbers and stream names masked, or None for lines that only mark time."""
    if not line.startswith('CMD ') or line.startswith(TIMING_LINES): return None
    text = re.sub(r'\b[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}\b', '<id>', line[4:], flags=re.I)
    return re.sub(r'(?<![A-Z0-9/])[0-9]+(\.[0-9]+)?(?![A-Z0-9/])', '<n>', text)


def starved(value, logs=''):
    """Why a contact is set aside as starved by the host, or None. Station time is the sample clock,
    so a slow host can only show as a wall watchdog firing, or nearly firing."""
    reason = value.get('reason') or ''
    if value.get('status') == 'harness-error' and any(w in reason or w in logs for w in WATCHDOGS):
        return reason or 'a wall watchdog fired'
    for label, end in sorted(value.get('endpoints', {}).items()):
        wall = end.get('wall', {})
        if wall.get('longest_s', 0) >= STARVED_S: return f"{label}: one station step took {wall['longest_s']:.0f} s of wall time"
    return None


def record(row, value, logs=''):
    """The table entry for one contact."""
    notes = value.get('notes', {}); ends = value.get('endpoints', {}); case = row['case']
    sent = notes.get('sent', {'A': 0, 'B': 0})
    violations, per = [], {}
    for label in 'AB':
        end = ends.get(label, {})
        try: found = streams(end.get('burst_reports', []))
        except ProtocolFailure as failure: found = []; violations.append(f'{label}: {failure.reason}')
        closes = [s['closed'] for s in found if s['closed']]
        per[label] = dict(sent=sent[label], delivered=len(end.get('received_hex', '')) // 2,
                          confirmed=sum(c['confirmed'] for c in closes) if closes else None,
                          reported=sum(c['received'] for c in closes) if closes else None,
                          notes=[c['note'] for c in closes if c['note']], widths=[s['width'] for s in found],
                          early=any(s['width_at'] is not None and s['width_at'] < notes.get('called', 0) for s in found),
                          stream_ids=[s['id'] for s in found],
                          faults=[e['message'] for e in end.get('events', []) if e['message'].removeprefix('CMD ').startswith('FAULT')],
                          lines=[s for e in end.get('events', []) if (s := shape(e['message']))],
                          wall=end.get('wall'))
    connected = any(e.get('connected') for e in ends.values())
    faulted = value.get('status') in ('fail', 'harness-error') or any(p['faults'] for p in per.values())
    close = notes.get('close')
    if connected and (close is None or close != 'clean' and faulted): close = 'fault'

    whole = all(per[l]['delivered'] == sent[other(l)] for l in 'AB') and ends != {}
    for label in 'AB':
        mine, peer = per[label], per[other(label)]
        if mine['confirmed'] is not None and mine['confirmed'] > peer['delivered']:
            violations.append(f"{label}: confirmed {mine['confirmed']} bytes, {other(label)} delivered {peer['delivered']}")
        if mine['reported'] is not None and mine['reported'] != mine['delivered']:
            violations.append(f"{label}: close report says {mine['reported']} bytes received, host was given {mine['delivered']}")
        if mine.pop('early'): violations.append(f'{label}: Burst width reported before the call')
        if any(w != row['expected_burst'] for w in mine['widths']):
            violations.append(f"{label}: Burst width {mine['widths']} differs from {row['expected_burst']}")
        if close == 'clean' and mine['stream_ids'] and mine['confirmed'] is None:
            violations.append(f'{label}: Burst stream ended without a close report')
        if close == 'clean' and whole and mine['confirmed'] is not None and (mine['confirmed'] != peer['delivered'] or mine['notes']):
            violations.append(f"{label}: after a clean close with every byte delivered, close report ACK={mine['confirmed']} {mine['notes']}")
    if per['A']['stream_ids'] and per['B']['stream_ids'] and per['A']['stream_ids'][-1] != per['B']['stream_ids'][-1]:
        violations.append('stations name different Burst streams')
    if lone := [l for l in 'AB' if per[l]['stream_ids'] and not per[other(l)]['stream_ids']]:
        violations.append(f'burst-not-agreed: only {lone[0]} reports a Burst stream')
    if value.get('terminal') in ('integrity', 'burst-close'): violations.append(value.get('reason') or value['terminal'])
    found = [f"{label}: {f['line']}" for label, side in sorted(notes.get('findings', {}).items()) for f in side]
    violations += found
    scripts = notes.get('scripts', {})
    exercised = (not case.get('lose') or any(s.get('lost') for s in scripts.values())) and \
                (not case.get('cut') or any(s.get('cut') for s in scripts.values()))
    hungry = starved(value, logs)
    burst = all(per[l]['stream_ids'] for l in 'AB')
    if value.get('status') == 'not-applicable': outcome = 'not-applicable'
    elif hungry: outcome = 'starved'
    elif value.get('status') == 'harness-error': outcome = 'error'
    elif violations: outcome = 'violation'
    elif connected and not exercised: outcome = 'not-exercised'
    elif connected and burst and whole and close == 'clean': outcome = 'complete'
    elif connected and not any(per[l]['stream_ids'] for l in 'AB'): outcome = 'stayed-classic'
    else: outcome = 'incomplete'
    deliveries = [d['at'] for e in ends.values() for d in e.get('data_deliveries', [])]
    start = notes.get('traffic_start')
    connect = next((m['end'] for m in value.get('measurements', []) if m['kind'] == 'connect'), None)
    total = sum(p['delivered'] for p in per.values())
    return dict(id=row['id'], pair=row['pair'], a=row['a'], b=row['b'], caller=row['caller'], cell=case['name'], seed=case.get('seed'), call=case['call'], width=case['width'],
                traffic=case['traffic'], channel=case['channel_name'], channel_spec=row['channel'], seeds=dict(channel=row['root_seed_hex'],
                realization=row['realization'], stations=row['seeds']), outcome=outcome, connected=connected, burst=burst, close=close,
                ends={l: {k: v for k, v in p.items() if k not in ('lines',)} for l, p in per.items()},
                lines={l: p['lines'] for l, p in per.items()},
                throughput_bps=round(total * 8 * RATE / (max(deliveries) - start)) if deliveries and start is not None and max(deliveries) > start else None,
                first_data_s=(min(deliveries) - connect) / RATE if deliveries and connect is not None else None,
                violations=violations, starved=hungry, ids=notes.get('ids'), reason=value.get('reason'), terminal=value.get('terminal'),
                air=air(value))


def air(value):
    """Each station's keyings from the start of traffic, in order: when it keyed and for how long, the
    frame family it named, the bytes its peer was given before its next keying, the silence on the air
    before it, and the peer's last frame family before it. None without traffic."""
    notes = value.get('notes', {}); ends = value.get('endpoints', {}); scripts = notes.get('scripts', {})
    start, stop = notes.get('traffic_start'), notes.get('traffic_end')
    if start is None or not all('spans' in scripts.get(link, {}) for link in ('ab', 'ba')): return None
    spans = {label: [s for s in scripts[link]['spans'] if s[1] >= start and (stop is None or s[0] <= stop)]
             for label, link in (('A', 'ab'), ('B', 'ba'))}
    families = {}
    for label, keyed in spans.items():
        named = [(e['at'], e['message'][9:]) for e in ends.get(label, {}).get('events', []) if e['message'].startswith('TXFAMILY ')]
        families[label] = []
        for begin, end in keyed:
            # A station names a frame when it starts or ends it; each name labels one keying.
            near = next((n for n, (at, _) in enumerate(named) if begin - RATE // 2 <= at <= end + RATE // 2), None)
            families[label].append(named.pop(near)[1] if near is not None else '?')
    every = sorted((begin, end, label) for label, keyed in spans.items() for begin, end in keyed)
    found = {}
    for label, keyed in spans.items():
        given = sorted((d['at'], d['bytes']) for d in ends.get(other(label), {}).get('data_deliveries', []) if 'bytes' in d)
        frames = []
        for n, (begin, end) in enumerate(keyed):
            until = keyed[n + 1][0] if n + 1 < len(keyed) else math.inf
            before = [e for b, e, l in every if b < begin]
            peer = [f for (b, _), f in zip(spans[other(label)], families[other(label)]) if b < begin]
            frames.append(dict(at_s=round(begin / RATE, 3), keyed_s=round((end - begin) / RATE, 3), family=families[label][n],
                               progress=sum(size for at, size in given if begin <= at < until),
                               silence_s=round(max(0, begin - max(before, default=start)) / RATE, 3),
                               heard_before=peer[-1] if peer else None))
        found[label] = frames
    return found


def run_item(item, directory):
    from ardop.pair import run_cell
    row = item['row']
    value = run_cell(row, directory, kind=ScenarioPair if item['kind'] == 'scenario' else ContactPair)
    logs = ''.join(p.read_text(errors='replace') for p in Path(directory).glob('*/worker.log'))
    if item['kind'] == 'scenario':
        entry = scenario_summary(row, value, directory)
        hungry = starved(value, logs)
        entry.update(kind='scenario', outcome='starved' if hungry else entry['outcome'], starved=hungry, cell=row['case']['name'])
    else: entry = dict(record(row, value, logs), kind='contact')
    if entry['outcome'] in ('complete', 'pass'):
        for path in Path(directory).glob('*.wav'): path.unlink()
    else:
        for label, end in value.get('endpoints', {}).items(): transcript(end, Path(directory) / f'{label}-host.txt')
    return entry, value


def transcript(end, path):
    rows = [(i['at'], 0, '> ' + (bytes.fromhex(i['hex']).decode('latin1').strip() if i['kind'] == 'command' else f"<data {len(i['hex']) // 2} bytes>"))
            for i in end.get('host_inputs', [])]
    rows += [(e['at'], 1 + n, '< ' + (e['message'][:60] + '...' if e['message'].startswith('DATA ') else e['message']))
             for n, e in enumerate(end.get('events', []))]
    path.write_text('# seconds on the bench sample clock; > host to station, < station to host\n' +
                    ''.join(f'{at / RATE:10.4f} {text}\n' for at, _, text in sorted(rows)))


def run_shard(plan_path, out, name):
    plan_path = Path(plan_path); plan = tomllib.loads(plan_path.read_text())
    chosen_items = shards(plan, plan_path.parent)[name]
    out = Path(out) / name; out.mkdir(parents=True, exist_ok=False)
    (out / 'plan.json').write_text(json.dumps(dict(plan=plan, shard=name, items=chosen_items), indent=2) + '\n')
    table = []
    for index, item in enumerate(chosen_items):
        slug = re.sub('[^A-Za-z0-9+.-]+', '-', f"{item['row']['a']}+{item['row']['b']}-{item['row']['case']['name']}-{item['row']['caller']}")
        entry, value = run_item(item, out / f'{index:03d}-{slug}')
        table.append(dict(entry, directory=str(out / f'{index:03d}-{slug}'), estimate_s=round(item['seconds'])))
        (out / 'table.json').write_text(json.dumps(table, indent=2) + '\n')
        print(f"{index + 1}/{len(chosen_items)} {entry['cell']} {entry['pair']} ({entry['caller']}): {entry['outcome']}", flush=True)
        if value.get('cancelled'): return table
    (out / 'done').write_text('')
    return table


def launch(plan_path, out, names, jobs):
    """Run shards as separate processes, `jobs` at once; a shard with a `done` file is skipped."""
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    waiting = [n for n in names if not (out / n / 'done').exists()]; running = {}
    cli = Path(__file__).with_name('cli.py')
    while waiting or running:
        while waiting and len(running) < jobs:
            name = waiting.pop(0)
            with (out / f'{name}.log').open('a') as log:
                running[name] = subprocess.Popen([sys.executable, str(cli), 'contacts', str(plan_path), '--out', str(out), '--shard', name],
                                                 stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            print(f'started {name}', flush=True)
        for name, process in list(running.items()):
            if process.poll() is not None:
                print(f'{name} exited {process.returncode}', flush=True); del running[name]
        time.sleep(2)
    return all((out / n / 'done').exists() for n in names)


def merge(out):
    """Every shard's entries, each cross-pair result beside the self-pair of each of its kits, each contact of a
    changed cell beside the same contact of the cell it changes, and the further copies of an entry run twice."""
    found, twice = load(out)
    selves = {(*key[:4], key[4]): e for key, e in found.items() if key[4] == key[5]}
    comparisons, variants = [], []
    for key, e in found.items():
        if (base := base_cell(e)) and (alone := found.get((key[0], base, *key[2:]))):
            variants.append(dict(cell=e['cell'], base=base, seed=e.get('seed'), pair=e['pair'], caller=e['caller'], outcome=e['outcome'],
                                 base_outcome=alone['outcome'], verdict=verdict(e['outcome'], alone['outcome']),
                                 **scores(e, alone, verdict(e['outcome'], alone['outcome']) != 'unscored')))
        if key[4] == key[5]: continue
        against = {label: selves.get((*key[:4], kit)) for label, kit in zip('AB', key[4:])}
        # A scenario pair such as an ARDOP 1 kit against a Burst kit has no self-pair to set beside it.
        if key[0] == 'scenario' and not any(against.values()): continue
        comparisons.append(compare(e, against))
    return dict(entries=list(found.values()), comparisons=comparisons, variants=variants, twice=twice)


def verdict(cross, alone):
    if cross in UNSCORED or alone in UNSCORED: return 'unscored'
    return 'same' if cross == alone else 'differs'


def compare(e, selves):
    """A cross result against each kit's self-pair: station A against station A of the self-pair of the
    kit at A, and B likewise, each on the same channel and station seeds."""
    against = {}
    for label in 'AB':
        kit, alone = e[label.lower()], selves[label]
        if alone is None:
            against[label] = dict(kit=kit, outcome=None, verdict='no self-pair'); continue
        scored = verdict(e['outcome'], alone['outcome'])
        found = dict(kit=kit, outcome=alone['outcome'], verdict=scored)
        if e['kind'] == 'contact':
            found.update(scores(e, alone, scored != 'unscored'), lines=differences(alone['lines'][label], e['lines'][label]))
        against[label] = found
    return dict(kind=e['kind'], cell=e['cell'], seed=e.get('seed'), pair=e['pair'], caller=e['caller'], outcome=e['outcome'], against=against)


def scores(e, alone, counted):
    """Throughput ratio and first-data difference of contact e against contact alone, where both are scored."""
    return dict(throughput_ratio=e['throughput_bps'] / alone['throughput_bps'] if counted and e['throughput_bps'] and alone['throughput_bps'] else None,
                first_data_delta_s=e['first_data_s'] - alone['first_data_s'] if counted and None not in (e['first_data_s'], alone['first_data_s']) else None)


def differences(alone, cross):
    """Ordered line differences: '-' for a self-pair line the cross contact lacks there, '+' for a cross line in its place."""
    return [line for line in difflib.unified_diff(alone, cross, n=0, lineterm='')
            if not line.startswith(('---', '+++', '@@'))]


def table(merged):
    """The merged table as text: every entry, then each cross result against each kit's self-pair."""
    def counts(end): return '/'.join('-' if end[k] is None else str(end[k]) for k in ('sent', 'confirmed', 'delivered'))
    def number(value, form): return '' if value is None else format(value, form)
    lines = [f"{'pair':<26} {'call':<9} {'width':>5} {'traffic':<9} {'channel':<12} {'outcome':<15} {'A s/c/d':<17} {'B s/c/d':<17} {'bps':>6} {'data s':>6} close"]
    def cell(e): return e['cell'] + (f"#{e['seed']}" if e.get('seed') else '')
    for e in sorted(merged['entries'], key=lambda e: (e['kind'], e['cell'], e.get('seed') or 0, e['pair'], e['caller'])):
        if e['kind'] == 'contact':
            lines.append(f"{e['pair'] + ' (' + e['caller'] + ')':<26} {e['call']:<9} {e['width']:>5} {e['traffic']:<9} {cell(e).rpartition('/')[2]:<12} {e['outcome']:<15} "
                         f"{counts(e['ends']['A']):<17} {counts(e['ends']['B']):<17} {number(e['throughput_bps'], 'd'):>6} {number(e['first_data_s'], '.1f'):>6} {e['close'] or ''}")
        else:
            ids = ' '.join(f'{label}:{len(t)} IDs' for label, t in (e.get('ids') or {}).items())
            lines.append(f"{e['pair'] + ' (' + e['caller'] + ')':<26} {'scenario':<9} {'':>5} {e['cell']:<22} {e['outcome']:<15} {ids:<35} {'':>6} "
                         f"{number(e.get('connect_to_data_s'), '.1f'):>6} {e.get('reason') or ''}")
    lines += ['', f"{'cell':<44} {'cross pair':<26} {'outcome':<15} {'station':<7} {'self-pair':<26} {'outcome':<15} {'verdict':<12} "
                  f"{'bps ratio':>9} {'data Δs':>7}  host lines vs self-pair"]
    tally = {}
    for c in sorted(merged['comparisons'], key=lambda c: (c['kind'], c['cell'], c.get('seed') or 0, c['pair'], c['caller'])):
        for label, s in c['against'].items():
            tally[s['verdict']] = tally.get(s['verdict'], 0) + 1
            lines.append(f"{cell(c):<44} {c['pair'] + ' (' + c['caller'] + ')':<26} {c['outcome']:<15} {label:<7} {s['kit'] + '>' + s['kit']:<26} "
                         f"{s['outcome'] or '':<15} {s['verdict']:<12} {number(s.get('throughput_ratio'), '.2f'):>9} "
                         f"{number(s.get('first_data_delta_s'), '+.1f'):>7}  {'; '.join(s.get('lines') or ())}")
    lines.append('')
    lines.append(', '.join(f'{v}: {n}' for v, n in sorted(tally.items())))
    if merged.get('variants'):
        lines += ['', f"{'changed cell':<58} {'contact':<26} {'outcome':<15} {'cell it changes':<44} {'outcome':<15} {'verdict':<12} {'bps ratio':>9} {'data Δs':>7}"]
        for v in sorted(merged['variants'], key=lambda v: (v['cell'], v.get('seed') or 0, v['pair'], v['caller'])):
            lines.append(f"{cell(v):<58} {v['pair'] + ' (' + v['caller'] + ')':<26} {v['outcome']:<15} {v['base']:<44} {v['base_outcome']:<15} "
                         f"{v['verdict']:<12} {number(v['throughput_ratio'], '.2f'):>9} {number(v['first_data_delta_s'], '+.1f'):>7}")
    if merged.get('twice'):
        lines += ['', 'run twice in this directory with a different result; the first copy is used above:']
        lines += [f"{cell(e):<44} {e['pair'] + ' (' + e['caller'] + ')':<26} {e['outcome']:<15} {e.get('directory') or ''}"
                  for e in merged['twice']]
    return '\n'.join(lines)


def entry_key(e):
    """kind, cell, seed, caller and the kits at A and B."""
    return 'contact' if e.get('kind') == 'contact' else 'scenario', e.get('cell') or e['case'], e.get('seed'), e['caller'], e['a'], e['b']


def base_cell(e):
    """The cell a contact changes, named by the seeds it takes, or None."""
    if e.get('kind') != 'contact': return None
    base = e.get('seeds', {}).get('realization', e['cell']).partition('#')[0]
    return None if base == e['cell'] else base


def settled(e):
    """An entry without what differs between two runs of one item on one host: where it ran and its wall timings."""
    found = {k: v for k, v in e.items() if k not in ('directory', 'estimate_s')}
    if 'ends' in found: found['ends'] = {label: {k: v for k, v in end.items() if k != 'wall'} for label, end in found['ends'].items()}
    return found


def load(out):
    """A contacts or scenarios result directory's entries by entry_key, each once, and the further copies of an
    entry whose id or result differs from its first copy."""
    found, twice = {}, []
    for path in sorted([*Path(out).glob('table.json'), *Path(out).glob('*/table.json')]):
        try: keyed = [(entry_key(e), e) for e in json.loads(path.read_text())]
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise ValueError(f'{path}: not a contacts or scenarios table ({type(error).__name__}: {error})') from None
        for key, e in keyed:
            first = found.setdefault(key, e)
            if first is not e and (first.get('id') != e.get('id') or settled(first) != settled(e)): twice.append(e)
    if not found: raise ValueError(f'{out}: no table.json entries')
    return found, twice


def diff(left, right, kits=()):
    """Each entry of two result directories beside the entry of the other on the same cell, seed and caller with
    the same kit at each station, where kits ((left kit, right kit), ...) names a right kit that stands in for a
    left one. A contact of a changed cell with no such entry is set beside the cell it changes. Then what differs,
    contact-wide or at a station, and each entry run twice in one directory with a different result."""
    kits = list(kits)
    if len({l for l, _ in kits}) != len(kits) or len({r for _, r in kits}) != len(kits): raise ValueError('kits must match one to one')
    kits = dict(kits)
    (ours, ours_twice), (found, theirs_twice) = load(left), load(right)
    present = {k for key in ours for k in key[4:]}, {k for key in found for k in key[4:]}
    if missing := [f'{l}={r}' for l, r in kits.items() if l not in present[0] or r not in present[1]]:
        raise ValueError(f"kits not in both runs: {' '.join(missing)}")
    named = {r: l for l, r in kits.items()}
    theirs = {(*key[:4], *(named.get(k, k) for k in key[4:])): e for key, e in found.items()}
    if len(theirs) != len(found): raise ValueError('kits name two right entries as one left entry')
    def order(key): return key[0], key[1], key[2] or 0, key[3], key[4], key[5]
    matched = [(key, key) for key in ours.keys() & theirs.keys()]
    for mine, other_run, flip in ((ours, theirs, False), (theirs, ours, True)):
        for key in mine.keys() - other_run.keys():
            if (base := base_cell(mine[key])) and (counterpart := (key[0], base, *key[2:])) in other_run:
                matched.append((counterpart, key) if flip else (key, counterpart))
    matched.sort(key=lambda pair: (order(pair[0]), order(pair[1])))
    def where(a, b): return dict(kind=a['kind'] if a.get('kind') == 'contact' else 'scenario', cell=entry_key(a)[1],
                                 cells=(entry_key(a)[1], entry_key(b)[1]), seed=a.get('seed'), caller=a['caller'], pairs=(a['pair'], b['pair']))
    rows = [where(ours[l], theirs[r]) | change for l, r in matched for change in changes(l[0], ours[l], theirs[r])]
    differing = len({(r['cells'], r['seed'], r['caller'], r['pairs']) for r in rows})
    rows += [where(e, e) | dict(station=None, field='twice in one run', values=(e['outcome'], None) if n == 0 else (None, e['outcome']), delta=None)
             for n, copies in enumerate((ours_twice, theirs_twice)) for e in copies]
    paired = {l for l, _ in matched}, {r for _, r in matched}
    return dict(runs=(str(left), str(right)), kits=kits, matched=len(matched), differing=differing,
                only=([list(k) for k in sorted(ours.keys() - paired[0], key=order)],
                      [list(k) for k in sorted(theirs.keys() - paired[1], key=order)]),
                rows=rows)


def changes(kind, ours, theirs):
    """What differs between two runs of one entry: station None for the whole contact. An unscored entry
    (starved, an error) compares only its outcome, close and violations or findings."""
    found = []
    def note(station, field, a, b, delta=False):
        if a != b:
            found.append(dict(station=station, field=field, values=(a, b),
                              delta=round(b - a, 3) if delta and None not in (a, b) else None))
    scored = ours['outcome'] not in UNSCORED and theirs['outcome'] not in UNSCORED
    note(None, 'seeds', ours.get('seeds'), theirs.get('seeds'))
    note(None, 'channel', ours.get('channel_spec'), theirs.get('channel_spec'))
    note(None, 'outcome', ours['outcome'], theirs['outcome'])
    if kind == 'contact':
        note(None, 'close', ours['close'], theirs['close'])
        if scored:
            note(None, 'throughput_bps', ours['throughput_bps'], theirs['throughput_bps'], delta=True)
            note(None, 'first_data_s', ours['first_data_s'], theirs['first_data_s'], delta=True)
            for label in 'AB':
                for field in ('delivered', 'confirmed'): note(label, field, ours['ends'][label][field], theirs['ends'][label][field], delta=True)
                for field in ('widths', 'faults'): note(label, field, ours['ends'][label][field], theirs['ends'][label][field])
                if shift := differences(ours['lines'][label], theirs['lines'][label]):
                    found.append(dict(station=label, field='host lines', values=(None, None), delta=None, lines=shift))
        listed = 'violations'
    else:
        if scored:
            note(None, 'terminal', ours.get('terminal'), theirs.get('terminal'))
            note(None, 'connect_to_data_s', ours.get('connect_to_data_s'), theirs.get('connect_to_data_s'), delta=True)
            for label in 'AB':
                note(label, 'ids', len((ours.get('ids') or {}).get(label, ())), len((theirs.get('ids') or {}).get(label, ())), delta=True)
        listed = 'findings'
    def counted(e):
        tally = collections.Counter()
        for v in e.get(listed) or ():
            line = v if isinstance(v, str) else v['line']
            station = v.get('station') if isinstance(v, dict) else v[0] if v[1:3] == ': ' and v[0] in 'AB' else None
            tally[station, line] += 1
        return tally
    def times(line, n): return None if not n else line if n == 1 else f'{line} ({n} times)'
    mine, elsewhere = counted(ours), counted(theirs)
    for station, line in sorted(mine.keys() | elsewhere.keys(), key=lambda k: (k[0] or '', k[1])):
        if mine[station, line] != elsewhere[station, line]:
            found.append(dict(station=station, field=listed[:-1], values=(times(line, mine[station, line]), times(line, elsewhere[station, line])), delta=None))
    return found


def diff_table(found):
    """A diff as text: one line for each thing that differs, with both runs' values."""
    names = [Path(run).name or run for run in found['runs']]
    if names[0] == names[1]: names = list(found['runs'])
    def shown(value):
        if value is None: return ''
        if isinstance(value, dict): return 'digest ' + digest(value)[:12]
        return ' '.join(map(str, value)) if isinstance(value, list) else str(value)
    lines = ['kits: ' + ', '.join(f'{l} in {names[0]} as {r} in {names[1]}' for l, r in found['kits'].items())] if found['kits'] else []
    lines.append(f"{'cell':<44} {'pair':<26} {'station':<7} {'field':<17} {names[0][:30]:<30} {names[1][:30]:<30} delta")
    for r in found['rows']:
        cell = ' / '.join(dict.fromkeys(r['cells'])) + (f"#{r['seed']}" if r['seed'] else '')
        # Host lines found in one run only go under that run; differences() marks the left run's with '-'.
        values = (['; '.join(l[1:] for l in r['lines'] if l[0] == mark) for mark in '-+'] if 'lines' in r
                  else [shown(v) for v in r['values']])
        lines.append(f"{cell:<44} {r['pairs'][0] + ' (' + r['caller'] + ')':<26} {r['station'] or '':<7} {r['field']:<17} {values[0]:<30} {values[1]:<30} "
                     f"{'' if r['delta'] is None else format(r['delta'], '+g')}")
    lines += ['', f"{found['matched']} entries in both: {found['matched'] - found['differing']} same, {found['differing']} differ; "
                  f"{len(found['only'][0])} only in {names[0]}, {len(found['only'][1])} only in {names[1]}"]
    return '\n'.join(lines)
