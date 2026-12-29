# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Burst scenarios over a simulated channel, from a plan file; each case runs for each of its kit pairs,
with either station calling."""
from dataclasses import replace
import json
from pathlib import Path
import re
import tomllib
import wave

import numpy as np

from ardop.burst import BurstPair, WARM_SECONDS, station_commands, streams, switches
from ardop.contracts import BANDWIDTHS, BURST_KITS, KITS, RATE, BLOCK, CLOCK, BURST_LEVEL, capabilities, digest, payload, scenario
from ardop.pair import ProtocolFailure
from interop_channel import Channel, ChannelSpec, ClockDifference, Keyed, Script
from interop_connection import ardop_connected_fields

SCHEMA = 'hfinterop.ardop-burst-scenarios/2'
KINDS = ('burst', 'classic', 'refused-call', 'robust-word-loss', 'identify', 'receive-only-id', 'early-close', 'recall', 'answer')
CALLS = {'A': 'N0AAA', 'B': 'N0BBB'}
HORIZON = 3600 * RATE
FINDINGS = ('FAULT BURST DIGEST MISMATCH',)
ENDS = ('CMD DISCONNECTED', 'CMD NEWSTATE DISC', 'CMD NEWSTATE OFFLINE')
# 200 dB under the signal leaves only the channel's noise, so a recall needs a channel whose noise is at least
# 20 dB above the faded signal.
OUTAGE_DB = -200.
SURE = 8


def kit_pairs(plan, case):
    """The kit pairs a case runs: each of the plan's two kits against each of the case's `peers`, or else each
    kit with itself and the two together with each at A. A pair is left out where a station's kit lacks the
    case's `off` switch."""
    kits = plan.get('kits', ())
    if len(kits) != 2 or len(set(kits)) != 2 or set(kits) - set(BURST_KITS): raise ValueError('plan kits must be two Burst kits')
    x, y = kits
    found = [(k, peer) for k in kits for peer in case['peers']] if 'peers' in case else [(x, x), (y, y), (x, y), (y, x)]
    off = case.get('off', ['', ''])
    if set(off) - {'', *(s for k in BURST_KITS for s in switches(k))}: raise ValueError(f'{case["name"]}: unknown Burst switch in {off}')
    return [pair for pair in found if all(not how or (kit in BURST_KITS and how in switches(kit)) for kit, how in zip(pair, off))]


def sessions(plan):
    """Every session of a plan: each case for each of its pairs, once with A calling and once with B calling."""
    if plan.get('schema') != SCHEMA or not re.fullmatch('[0-9a-f]{32}', plan.get('seed_hex', '')):
        raise ValueError(f'plan needs schema {SCHEMA} and a 128-bit seed_hex')
    rows = []
    for case in plan['case']:
        if case['kind'] not in KINDS: raise ValueError(f'{case["name"]}: unknown kind {case["kind"]}')
        if case['kind'] == 'classic' and case.get('call', 'ARQCALL') != 'ARQCALL':
            raise ValueError(f'{case["name"]}: a classic case calls with ARQCALL')
        if case['kind'] == 'early-close' and case.get('command') not in ('ABORT', 'DISCONNECT'):
            raise ValueError(f'{case["name"]}: an early-close case closes with ABORT or DISCONNECT')
        if not case.get('callers', 'AB') or not set(case.get('callers', 'AB')) <= {'A', 'B'}:
            raise ValueError(f'{case["name"]}: callers are A, B or both')
        noisy = {**plan.get('channel', {}), **case.get('channel', {})}
        if case['kind'] == 'recall' and (noisy.get('noise_enabled') is False or noisy.get('model') == 'identity/1'
                                         or noisy.get('snr_db', ChannelSpec.snr_db) + OUTAGE_DB >= -20):
            raise ValueError(f'{case["name"]}: a recall case needs noise at least 20 dB above the faded signal')
        burst = case['kind'] not in ('classic', 'refused-call')
        for a, b in kit_pairs(plan, case):
            if any(k not in (*KITS, *BURST_KITS) for k in (a, b)): raise ValueError(f'{case["name"]}: unknown kit')
            if burst and (a not in BURST_KITS or b not in BURST_KITS or any(case.get('off', ()))):
                raise ValueError(f'{case["name"]}: a {case["kind"]} case needs two Burst kits with Burst on')
            for kit, how in zip((a, b), case.get('arqbw', ())):
                width, policy = arqbw(how, None)
                if how and width not in (capabilities()[kit]['burst_widths'] if kit in BURST_KITS else BANDWIDTHS):
                    raise ValueError(f'{case["name"]}: {kit} has no {width} Hz ARQBW')
                if policy == 'FORCED' and kit not in BURST_KITS: raise ValueError(f'{case["name"]}: {kit} takes no ARQBW policy here')
            rows.extend(session(plan['seed_hex'], case, a, b, caller, {**plan.get('channel', {}), **case.get('channel', {})})
                        for caller in case.get('callers', 'AB'))
    if len({r['id'] for r in rows}) != len(rows): raise ValueError('two sessions are the same')
    return rows


def arqbw(how, width):
    """A station's ARQBW width and policy from its entry in a case's arqbw, or the case's width at MAX."""
    if not how: return width, 'MAX'
    if not (found := re.fullmatch('([0-9]+)(MAX|FORCED)', how)): raise ValueError(f'arqbw {how} names no width and MAX or FORCED')
    return int(found[1]), found[2]


def session(seed_hex, case, a, b, caller, channel):
    """One session's row. Seeds and the channel follow the case name, or the case named by seeds_from, and
    the caller, never the kits: every pair of a case meets the same channel and station seeds. A station's entry
    in the case's arqbw sets its own ARQBW width and policy."""
    realization = case.get('seeds_from', case['name']) + (f"#{case['seed']}" if case.get('seed') else '')
    off = dict(zip('AB', case.get('off', ['', ''])))
    width = case.get('width', 2000)
    (wa, pa), (wb, pb) = (arqbw(how, width) for how in case.get('arqbw', ['', '']))
    row = dict(schema='hfinterop.ardop-cell/1', protocol='ardop-burst' if a in BURST_KITS and b in BURST_KITS else 'ardop1',
               a=a, b=b, caller=caller, call=case.get('call', 'ARQCALL'),
               calls={label: CALLS[label] + suffix for label, suffix in zip('AB', case.get('suffix', ['', '']))},
               bandwidth_a=wa, bandwidth_b=wb, policy_a=pa, policy_b=pb,
               expected_bandwidth=min(width, 2000), expected_burst=width, off=off,
               environment={label: {'HFINTEROP_BURST': 'off'} for label, how in off.items() if how == 'start'},
               seeds={side: int(digest([seed_hex, realization, caller, side])[:12], 16) for side in 'AB'},
               channel=channel, case={'duplex': 'half', **{k: v for k, v in case.items() if k not in ('peers', 'channel')}},
               scenario=scenario('baseline-bidi'), surface='native-host-parser', clock=CLOCK, level=BURST_LEVEL,
               root_seed_hex=seed_hex, realization=realization)
    row['id'] = digest(row)
    return row


def chosen(row, only):
    """Whether a session is named by --only: its case, or its case and caller as CASE:A or CASE:B."""
    return not only or row['case']['name'] in only or f"{row['case']['name']}:{row['caller']}" in only


def id_keyings(events):
    """Sample times at which a station started an identification."""
    return [e['at'] for e in events if re.match(r'TXFAMILY (ID|CW)', e['message'])]


def longest_unidentified(starts, begin, end):
    """The longest stretch of [begin, end] with no identification starting in it."""
    marks = [begin, *sorted(t for t in starts if begin <= t <= end), end]
    return max(b - a for a, b in zip(marks, marks[1:]))


def heard_identity(events, call):
    """Whether a station's host was given an identification naming call."""
    for e in events:
        if e['message'].startswith('DATA IDF '):
            text = bytes.fromhex(e['message'][9:]).decode('latin1')
            if re.search(rf'(?<![A-Z0-9/]){re.escape(call)}(?![A-Z0-9/])', text.upper()): return True
    return False


def refusal(line, command):
    """Whether a host line is a FAULT that answers command, by naming its verb."""
    verb = re.escape(command.split()[0].upper())
    return line.upper().startswith('CMD FAULT') and re.search(rf'(?<![A-Z]){verb}(?![A-Z])', line.upper()) is not None


def refusals(end, within=RATE):
    """Each host command naming a suffixed callsign, with the FAULT lines answering it within `within` samples."""
    found = []
    for item in end.inputs:
        text = bytes.fromhex(item['hex']).decode('latin1').strip()
        if item['kind'] == 'command' and '/' in text:
            found.append(dict(command=text, at=item['at'], lines=[e['message'] for e in end.events
                                                                   if item['at'] <= e['at'] <= item['at'] + within and refusal(e['message'], text)]))
    return found


def findings(events):
    return [dict(at=e['at'], line=e['message']) for e in events if any(f in e['message'] for f in FINDINGS)]


def other(label): return 'B' if label == 'A' else 'A'


def host_lines(events, begin, origin=None):
    """A station's host lines from sample begin, as [seconds after origin (begin by default), line], data lines by
    tag and size."""
    def shown(m): return m if m.startswith('CMD ') else f"{m[:8]} {(len(m) - 9) // 2} bytes"
    return [[seconds(e['at'], begin if origin is None else origin), shown(e['message'])] for e in events
            if e['at'] >= begin and e['message'].startswith(('CMD ', 'DATA '))]


def first(events, begin, prefixes, before=None):
    """Sample of the first host line in [begin, before) that starts with one of prefixes, or None."""
    return next((e['at'] for e in events if begin <= e['at'] and (before is None or e['at'] < before)
                 and e['message'].startswith(prefixes)), None)


def keyings(script, begin, origin=None):
    """Keyings still on the air at or after sample begin, as [start, length] in seconds, start from origin (begin
    by default)."""
    return [[seconds(k['start'], begin if origin is None else origin), round((k['end'] + 1 - k['start']) / RATE, 3)]
            for k in script.keyings if k['end'] >= begin]


def match(a, b):
    """Length of the common prefix of a and b."""
    return next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))


def found_in(tail, old):
    """Length of the longest prefix of tail found anywhere in old, and where."""
    low, high = 0, len(tail)
    while low < high:
        mid = (low + high + 1) // 2
        if old.find(tail[:mid]) >= 0: low = mid
        else: high = mid - 1
    return low, old.find(tail[:low])


def sort_out(tail, old, new, kept):
    """Bytes that arrived after a recall's restore, as runs (kind, position, length, offset): 'old' runs from the
    old session's stream, which had arrived up to kept, and 'new' runs that carry the new stream on in order. None
    where a byte fits neither. Each run is the longer of the two at its position.

    An old run shorter than SURE could match by chance, so it counts only where it repeats the last bytes that had
    arrived, or carries on an earlier old run to SURE bytes or more."""
    runs, at, sent, going, chain = [], 0, 0, kept, 0
    while at < len(tail):
        rest = tail[at:]; fresh = match(rest, new[sent:])
        found = [found_in(rest, old)]
        found.append((match(rest, old[going:]), going))
        found.append(next(((k, kept - k) for k in range(min(SURE - 1, kept, len(rest)), 0, -1) if rest[:k] == old[kept - k:kept]), (0, 0)))
        stale, offset = max((f for f in found if f[0] >= SURE or (f[1] == going and chain and chain + f[0] >= SURE)
                             or (f[0] and f[0] + f[1] == kept)), default=(0, 0))
        if not fresh and not stale: return None
        if fresh >= stale: runs.append(('new', at, fresh, sent)); sent += fresh; at += fresh
        else:
            runs.append(('old', at, stale, offset)); at += stale
            chain = chain + stale if offset == going else stale; going = offset + stale
    return runs


def monitored(end, begin):
    """ARQ bytes a station's host was given from sample begin with no link up, as monitor output."""
    return sum(len(m['hex']) // 2 for m in end.monitor if m['at'] >= begin)


def seconds(at, begin): return None if at is None else round((at - begin) / RATE, 3)


def connect_to_data(measurements):
    """Seconds from the end of connection to the first delivered byte."""
    connect = next((m['end'] for m in measurements if m['kind'] == 'connect'), None)
    delivered = next((m['first_byte_delivered'] for m in measurements if m['kind'] == 'delivery'), None)
    return None if connect is None or delivered is None else (delivered - connect) / RATE


class Link:
    """One direction: the sender's script and sound-card clock, then the channel, recorded as sent and heard."""
    def __init__(self, spec, path, ppm=0.):
        self.script, self.channel = Script(), Channel(spec)
        self.clock = ClockDifference(ppm) if ppm else None
        self.recording = wave.open(str(path), 'wb')
        self.recording.setnchannels(2); self.recording.setsampwidth(2); self.recording.setframerate(RATE)

    def exchange(self, samples, deaf=None):
        """Samples heard at the far end; `deaf` marks samples on which its own transmitter is keyed."""
        sent = self.script.process(samples)
        heard = self.channel.process(self.clock.process(sent) if self.clock else sent)
        if deaf is not None: heard = np.where(deaf, 0., heard)
        pcm = np.clip(np.rint(np.column_stack((samples, heard)) * 32767), -32768, 32767).astype('<i2')
        self.recording.writeframes(pcm.tobytes())
        return heard


class ScenarioPair(BurstPair):
    stream = None

    def __init__(self, row, records, directory):
        super().__init__(row, records, directory)
        width = min(row['expected_burst'], 2400)
        base = ChannelSpec(**{'model': 'awgn/1', 'root_seed_hex': row['root_seed_hex'],
                              'realization_group': f'burst-scenarios/{row["realization"]}/{row["caller"]}',
                              'horizon_samples': HORIZON, 'signal_band_hz': (1500 - width / 2, 1500 + width / 2),
                              **row['channel']})
        # A's card runs ppm faster than B's: B hears A sped up by that much, and A hears B slowed by it.
        ppm = row['case'].get('clock_ppm', 0.)
        self.ab = Link(replace(base, direction='A->B'), directory / 'a-to-b.wav', ppm)
        self.ba = Link(replace(base, direction='B->A', offset_hz=-base.offset_hz, drift_hz_per_s=-base.drift_hz_per_s,
                               phase0_rad=-base.phase0_rad), directory / 'b-to-a.wav', (1/(1+ppm*1e-6)-1)*1e6)
        self.resources.callback(self.ab.recording.close); self.resources.callback(self.ba.recording.close)
        self.keyed = {label: Keyed() for label in 'AB'} if row['case']['duplex'] == 'half' else None
        self.notes = {}
        if row['case']['kind'] == 'answer':
            # An answer at any width, and any width reported after it, is the observation, so no station expects one.
            for end in self.ends.values(): del end.expected_bandwidth; end.bandwidth_commanded = True

    def hear(self, tx):
        deaf = {label: k.mask(tx[label]) for label, k in self.keyed.items()} if self.keyed else dict(A=None, B=None)
        return {'B': self.ab.exchange(tx['A'], deaf['B']), 'A': self.ba.exchange(tx['B'], deaf['A'])}

    def prepare(self, label, off=None):
        kit, call, width = self.row[label.lower()], self.row['calls'][label], self.row[f'bandwidth_{label.lower()}']
        if kit in BURST_KITS:
            commands = station_commands(kit, call, width, off=self.row['off'][label] or None, policy=self.row[f'policy_{label.lower()}'])
            return [('CWID TRUE' if c == 'CWID FALSE' and self.row['case'].get('cwid') else c) for c in commands]
        return ['INITIALIZE', f'MYCALL {call}', 'PROTOCOLMODE ARQ', f'ARQBW {width}MAX', 'ARQTIMEOUT 120', 'LISTEN TRUE']

    def execute(self):
        row = self.row; kind = row['case']['kind']; bounds = row['scenario']['bounds_seconds']
        self.sent = dict(A=0, B=0); self.sessions = 0
        for label in 'AB':
            for command in self.prepare(label): self.ends[label].host(command, 0)
        self.boundary(); self.idle(WARM_SECONDS)
        try:
            if kind == 'classic': return self.classic(bounds)
            if kind == 'refused-call': return self.refused_call()
            if kind == 'answer': return self.answer(bounds)
            self.open(bounds)
            if kind == 'burst': self.deliver(bounds)
            elif kind == 'robust-word-loss': self.robust_word_loss(bounds)
            elif kind == 'identify': self.identify(bounds)
            elif kind == 'early-close': return self.early_close()
            elif kind == 'recall': return self.recall(bounds)
            else: self.one_way(self.at + bounds['delivery'] * RATE, size=row['case']['bytes'])
            self.close(row['caller'], bounds)
            if kind == 'receive-only-id': self.receive_only_id()
            return 'complete'
        finally:
            self.notes.update(connect_to_data_s=connect_to_data(self.measurements),
                              scripts=dict(ab=self.ab.script.receipt(), ba=self.ba.script.receipt()),
                              findings={label: findings(e.events) for label, e in self.ends.items()},
                              ids={label: [round(t / RATE, 2) for t in id_keyings(e.events)] for label, e in self.ends.items()})

    def classic(self, bounds):
        row = self.row; caller = row['caller']; callee = 'B' if caller == 'A' else 'A'
        self.phase = 'connect'; self.submit(caller, f"ARQCALL {row['calls'][callee]} 5"); started = self.at + BLOCK
        self.wait(lambda: all(e.connected for e in self.ends.values()), bounds['connect'], 'connect deadline')
        self.measurements.append(dict(kind='connect', start=started, end=self.at))
        self.deliver(bounds)
        self.phase = 'close'; self.submit(caller, 'DISCONNECT')
        self.wait(lambda: all(not e.connected for e in self.ends.values()), bounds['close'], 'close deadline')
        if any(streams(e.burst) for e in self.ends.values()):
            raise ProtocolFailure('a Burst stream opened where the contact had to stay classic', 'burst-not-classic')
        return 'complete'

    def refused_call(self):
        """At each station, every command naming a suffixed callsign must be answered at once by a FAULT
        naming that command, and the station must not key."""
        row = self.row; caller = row['caller']
        self.submit(caller, f"{row['call']} {row['calls']['B' if caller == 'A' else 'A']} 5")
        self.idle(self.row['case'].get('seconds', 30))
        found = {label: refusals(e) for label, e in self.ends.items()}
        keyed = [label for label, e in self.ends.items() if e.active or e.frames]
        self.notes.update(refusals=found, keyed=keyed)
        problems = [f"{label}: {r['command']} not refused at once" for label, rs in found.items() for r in rs if not r['lines']]
        problems += [f'{label} keyed although a callsign was refused' for label in keyed]
        if problems: raise ProtocolFailure('; '.join(problems), 'refusal')
        return 'expected-rejection'

    def one_way(self, deadline, *, size=None, stop=None, during=lambda: None):
        """Feed the caller's queue in 4 KiB blocks, up to size bytes or until sample stop, then wait for every byte."""
        sender = self.row['caller']; receiver = 'B' if sender == 'A' else 'A'
        expected, got = self.expected[receiver], self.ends[receiver].got
        more = (lambda: len(expected) < size) if stop is None else (lambda: self.at < stop)
        self.phase = 'delivery'; offered = self.at + BLOCK; generation = 0
        while more() or bytes(got) != bytes(expected):
            if more() and len(expected) - len(got) < 8192:
                data = payload(4096 if stop is not None else min(4096, size - len(expected)), sender, generation)
                generation += 1; expected.extend(data); self.ends[sender].data(data, self.at + BLOCK)
            during(); self.step(deadline)
        self.measurements.append(dict(kind='delivery', sender=sender, bytes=len(expected), start=offered, end=self.at,
                                      first_byte_delivered=self.ends[receiver].deliveries[0]['at']))

    def robust_word_loss(self, bounds):
        case = self.row['case']; link = self.ab if self.row['caller'] == 'A' else self.ba
        receiver = 'B' if self.row['caller'] == 'A' else 'A'
        def during():
            if not link.script.fades and len(self.ends[receiver].got) >= case['fade_after_bytes']:
                link.script.fade(self.at, case['fade_db']); link.script.lose(self.at, case['lose'])
        self.one_way(self.at + bounds['bulk'] * RATE, size=case['bytes'], during=during)
        if not any(k['lost'] for k in link.script.keyings):
            raise ProtocolFailure(f'the transfer ended before keying {case["lose"]} after the fade', 'not-exercised')

    def identify(self, bounds):
        """Each station, sending or receiving, must identify at least every id_interval_s plus slack_s."""
        case = self.row['case']
        begin = next(m['end'] for m in self.measurements if m['kind'] == 'connect')
        stop = self.at + case['seconds'] * RATE
        self.one_way(stop + bounds['delivery'] * RATE, stop=stop)
        def check(label):
            starts = id_keyings(self.ends[label].events); gap = longest_unidentified(starts, begin, self.at) / RATE
            return dict(ids_s=[(t - begin) / RATE for t in starts if t >= begin], longest_unidentified_s=gap,
                        problem=f'{label} went {gap:.0f} s without identifying' if gap > case['id_interval_s'] + case['slack_s'] else None)
        self.judge({label: check(label) for label in 'AB'})

    def receive_only_id(self):
        """Each station must identify by the end, and its peer's host must be given its call."""
        self.idle(self.row['case']['after_close_s'])
        def check(label):
            peer = 'B' if label == 'A' else 'A'; starts = id_keyings(self.ends[label].events); call = self.row['calls'][label]
            heard = heard_identity(self.ends[peer].events, call)
            return dict(ids_s=[t / RATE for t in starts], heard_by_peer=heard,
                        problem=f'{label} never identified' if not starts else None if heard else f'{peer} reported no identification naming {call}')
        self.judge({label: check(label) for label in 'AB'})

    def answer(self, bounds):
        """The caller calls once. Whether each station reported the link up within the connect bound, the width
        its first CONNECTED gave, any CONNECTED it reported only after the bound, and the BW lines it reported
        after the call, all read from its host lines, are all that is recorded."""
        caller = self.row['caller']; called = self.at + BLOCK
        self.phase = 'connect'; self.submit(caller, f"{self.row['call']} {self.row['calls'][other(caller)]} 5")
        end = self.at + bounds['connect'] * RATE
        while self.at < end and not all(e.connected for e in self.ends.values()): self.step()
        for label in 'AB': self.submit(label, 'ABORT')
        self.idle(5)
        def after(end, prefix): return [e for e in end.events if e['at'] >= called and e['message'].startswith(prefix)]
        def connected(station, late):
            found = next((e for e in after(station, 'CMD CONNECTED ') if (e['at'] > end) == late), None)
            return found and dict(at_s=seconds(found['at'], called), width=ardop_connected_fields(found['message'])[1])
        first = {label: connected(station, False) for label, station in self.ends.items()}
        self.notes['answered'] = {label: c is not None for label, c in first.items()}
        self.notes['widths'] = {label: c and c['width'] for label, c in first.items()}
        self.notes['late_connect'] = {label: connected(station, True) if not first[label] else None for label, station in self.ends.items()}
        self.notes['width_reports'] = {label: [[seconds(e['at'], called), e['message'][4:]] for e in after(station, 'CMD BW ')]
                                       for label, station in self.ends.items()}
        return 'complete'

    def early_close(self):
        """The callee closes with `command` once the link is up, and both stations are watched for `seconds`."""
        case = self.row['case']; callee = other(self.row['caller'])
        self.phase = 'close'; closed = self.at + BLOCK
        self.submit(callee, case['command'])
        self.idle(case['seconds'])
        scripts = dict(A=self.ab.script, B=self.ba.script)
        self.notes['early_close'] = watched = dict(command=case['command'], closer=callee, **{label: dict(
            ended_s=seconds(first(e.events, closed, ENDS), closed), keyings=keyings(scripts[label], closed),
            host=host_lines(e.events, closed)) for label, e in self.ends.items()})
        if held := [label for label in 'AB' if watched[label]['ended_s'] is None]:
            raise ProtocolFailure(f'{", ".join(held)}: link not reported down {case["seconds"]} s after {case["command"]}', 'link-held')
        return 'complete'

    def recall(self, bounds):
        """Once outage_after_bytes have arrived, nothing of the caller reaches the callee until the caller reports
        the link down, at most `seconds`. The caller then calls again at once and sends `bytes`. Bytes of the old
        session that arrive after the restore are recorded beside the new stream."""
        case = self.row['case']; caller = self.row['caller']; callee = other(caller)
        link = self.ab if caller == 'A' else self.ba; got = self.ends[callee].got
        marks = dict(start=self.at, cut=None, restored=None, called=None); generation = 0
        def watch(predicate, limit):
            end = self.at + limit * RATE
            while not predicate() and self.at < end: self.step()
            return predicate()
        def arrived(): return sum(r[2] for r in self.stream['runs'] if r[0] == 'new')
        try:
            self.phase = 'delivery'; deadline = self.at + bounds['delivery'] * RATE
            while len(got) < case['outage_after_bytes']:
                if len(self.expected[callee]) - len(got) < 8192:
                    data = payload(4096, caller, generation); generation += 1
                    self.expected[callee].extend(data); self.ends[caller].data(data, self.at + BLOCK)
                self.step(deadline)
            self.phase = 'outage'; marks['cut'] = self.at; link.script.fade(self.at, OUTAGE_DB)
            if not watch(lambda: not self.ends[caller].connected, case['seconds']):
                raise ProtocolFailure(f'{caller} still held the link {case["seconds"]} s into the outage', 'not-exercised')
            marks['restored'] = self.at; link.script.fade(self.at, 0.)
            new = payload(case['bytes'], caller, generation)
            self.stream = dict(label=callee, kept=len(got), old=bytes(self.expected[callee]), new=new, runs=[])
            self.phase = 'recall'; marks['called'] = self.at + BLOCK
            self.submit(caller, f"{self.row['call']} {self.row['calls'][callee]} 5")
            self.ends[callee].recall = True
            while self.at < marks['called']: self.step()
            marks['held'] = self.ends[callee].connected
            if not watch(lambda: self.ends[caller].connected, bounds['connect']):
                raise ProtocolFailure(f'no new link reported at {caller}', 'recall-unanswered')
            self.ends[caller].data(new, self.at + BLOCK)
            def unlinked(): return monitored(self.ends[callee], marks['called'])
            watch(lambda: arrived() + unlinked() >= len(new), bounds['delivery'])
            if first(self.ends[callee].events, marks['called'], 'CMD CONNECTED') is None:
                raise ProtocolFailure(f'{callee} reported no new link; {arrived() + unlinked()} bytes arrived without one', 'recall-unreported')
            if arrived() < len(new): raise ProtocolFailure(f'{arrived()} of {len(new)} new bytes arrived after the recall', 'recall-no-data')
            return 'complete'
        finally:
            self.notes['recall'] = self.recalled(marks, callee)

    def owed(self, label):
        stream = self.stream
        if not stream or label != stream['label']: return self.expected[label]
        got = bytes(self.ends[label].got)
        runs = sort_out(got[stream['kept']:], stream['old'], stream['new'], stream['kept'])
        if runs is None: raise ProtocolFailure('application byte integrity', 'integrity')
        stream['runs'] = runs
        return got + stream['new'][sum(r[2] for r in runs if r[0] == 'new'):]

    def recalled(self, marks, callee):
        """The recall's timeline in seconds from the connection: each station's end of the old session, the
        caller's queue as last reported before the restore, and after the call each station's keyings, host lines
        and new link, and what reached the callee of either session."""
        start, cut, restored, called = marks['start'], marks['cut'], marks['restored'], marks['called']
        caller = other(callee); scripts = dict(A=self.ab.script, B=self.ba.script)
        answered = {label: None if called is None else first(e.events, called, 'CMD CONNECTED') for label, e in self.ends.items()}
        found = dict(cut_s=seconds(cut, start), restored_s=seconds(restored, start), called_s=seconds(called, start),
                     old_ended_s={label: seconds(first(e.events, start, ENDS, answered[label]), start) for label, e in self.ends.items()})
        reports = [(e['at'], int(m[1])) for e in self.ends[caller].events
                   if restored is not None and e['at'] <= restored and (m := re.fullmatch(r'CMD BUFFER ([0-9]+)', e['message']))]
        if reports: found['caller_buffer'] = dict(bytes=reports[-1][1], at_s=seconds(reports[-1][0], start))
        if called is None: return found
        deliveries = self.ends[callee].deliveries
        def at(position):
            return seconds(next(d['at'] for d in deliveries if d['offset'] <= position < d['offset'] + d['bytes']), start)
        kept = self.stream['kept']; runs = self.stream['runs']; fresh = [r for r in runs if r[0] == 'new']
        return dict(found, callee_held_old=marks['held'], connected_s={label: seconds(a, start) for label, a in answered.items()},
                    keyings={label: keyings(scripts[label], called, start) for label in 'AB'},
                    host={label: host_lines(e.events, called, start) for label, e in self.ends.items()},
                    new_bytes=sum(r[2] for r in fresh), unlinked_bytes=monitored(self.ends[callee], called), first_new_s=at(kept + fresh[0][1]) if fresh else None,
                    old_after_restore=[dict(at_s=at(kept + position), bytes=length, old_offset=offset)
                                       for kind, position, length, offset in runs if kind == 'old'])

    def judge(self, checks):
        self.notes['identification'] = checks
        problems = [c['problem'] for c in checks.values() if c['problem']]
        if problems: raise ProtocolFailure('; '.join(problems), 'identification')


def run(plan_path, out, only=()):
    from ardop.pair import run_cell
    plan = tomllib.loads(Path(plan_path).read_text())
    rows = [r for r in sessions(plan) if chosen(r, only)]
    out = Path(out); out.mkdir(parents=True, exist_ok=False)
    (out / 'plan.json').write_text(json.dumps(dict(plan=plan, sessions=rows), indent=2) + '\n')
    table = []
    print(f"{'case':<34} {'pair':<26} {'caller':<6} {'outcome':<18} {'data s':>6}  reason", flush=True)
    for index, row in enumerate(rows):
        directory = out / f'{index:03d}-{row["case"]["name"]}-{row["a"]}+{row["b"]}-{row["caller"]}'
        value = run_cell(row, directory, kind=ScenarioPair)
        table.append(summary(row, value, directory))
        if table[-1]['outcome'] == 'pass':
            for recording in directory.glob('*.wav'): recording.unlink()
        (out / 'table.json').write_text(json.dumps(table, indent=2) + '\n')
        print(line(table[-1]), flush=True)
        if value.get('cancelled'): break
    return table


def summary(row, value, directory):
    notes = value.get('notes', {})
    found = [dict(f, station=label) for label, side in sorted(notes.get('findings', {}).items()) for f in side]
    outcome = 'fail' if value['status'] == 'pass' and found else value['status']
    return dict(case=row['case']['name'], kind=row['case']['kind'], a=row['a'], b=row['b'], pair=f"{row['a']}+{row['b']}",
                caller=row['caller'], seed=row['case'].get('seed'),
                outcome=outcome, terminal=value.get('terminal'), reason=value.get('reason') or ('; '.join(f['line'] for f in found) or None),
                connect_to_data_s=notes.get('connect_to_data_s'), seeds=dict(channel=row['root_seed_hex'], stations=row['seeds']),
                findings=found, ids=notes.get('ids'), observations={k: notes[k] for k in ('identification', 'refusals', 'keyed', 'early_close', 'recall', 'answered', 'widths', 'late_connect', 'width_reports') if k in notes},
                directory=str(directory))


def line(entry):
    delay = '' if entry['connect_to_data_s'] is None else f"{entry['connect_to_data_s']:.1f}"
    return f"{entry['case']:<34} {entry['pair']:<26} {entry['caller']:<6} {entry['outcome']:<18} {delay:>6}  {entry['reason'] or ''}"
