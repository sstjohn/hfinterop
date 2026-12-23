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
from ardop.contracts import BURST_KITS, KITS, RATE, BLOCK, CLOCK, BURST_LEVEL, digest, payload, scenario
from ardop.pair import ProtocolFailure
from interop_channel import Channel, ChannelSpec, ClockDifference, Keyed, Script

SCHEMA = 'hfinterop.ardop-burst-scenarios/2'
KINDS = ('burst', 'classic', 'refused-call', 'robust-word-loss', 'identify', 'receive-only-id')
CALLS = {'A': 'N0AAA', 'B': 'N0BBB'}
HORIZON = 3600 * RATE
FINDINGS = ('FAULT BURST DIGEST MISMATCH',)


def kit_pairs(plan, case):
    """The kit pairs a case runs: each of the plan's two kits against each of the case's `peers`, or else each
    kit with itself and the two together. A pair is left out where a station's kit lacks the case's `off` switch."""
    kits = plan.get('kits', ())
    if len(kits) != 2 or len(set(kits)) != 2 or set(kits) - set(BURST_KITS): raise ValueError('plan kits must be two Burst kits')
    x, y = kits
    found = [(k, peer) for k in kits for peer in case['peers']] if 'peers' in case else [(x, x), (y, y), (x, y)]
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
        burst = case['kind'] not in ('classic', 'refused-call')
        for a, b in kit_pairs(plan, case):
            if any(k not in (*KITS, *BURST_KITS) for k in (a, b)): raise ValueError(f'{case["name"]}: unknown kit')
            if burst and (a not in BURST_KITS or b not in BURST_KITS or any(case.get('off', ()))):
                raise ValueError(f'{case["name"]}: a {case["kind"]} case needs two Burst kits with Burst on')
            rows.extend(session(plan['seed_hex'], case, a, b, caller, {**plan.get('channel', {}), **case.get('channel', {})})
                        for caller in 'AB')
    if len({r['id'] for r in rows}) != len(rows): raise ValueError('two sessions are the same')
    return rows


def session(seed_hex, case, a, b, caller, channel):
    """One session's row. Seeds and the channel follow the case name, or the case named by seeds_from, and
    the caller, never the kits: every pair of a case meets the same channel and station seeds."""
    realization = case.get('seeds_from', case['name']) + (f"#{case['seed']}" if case.get('seed') else '')
    off = dict(zip('AB', case.get('off', ['', ''])))
    width = case.get('width', 2000)
    row = dict(schema='hfinterop.ardop-cell/1', protocol='ardop-burst' if a in BURST_KITS and b in BURST_KITS else 'ardop1',
               a=a, b=b, caller=caller, call=case.get('call', 'ARQCALL'),
               calls={label: CALLS[label] + suffix for label, suffix in zip('AB', case.get('suffix', ['', '']))},
               bandwidth_a=width, bandwidth_b=width, policy_a='MAX', policy_b='MAX',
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

    def hear(self, tx):
        deaf = {label: k.mask(tx[label]) for label, k in self.keyed.items()} if self.keyed else dict(A=None, B=None)
        return {'B': self.ab.exchange(tx['A'], deaf['B']), 'A': self.ba.exchange(tx['B'], deaf['A'])}

    def prepare(self, label, off=None):
        kit, call, width = self.row[label.lower()], self.row['calls'][label], self.row[f'bandwidth_{label.lower()}']
        if kit in BURST_KITS:
            commands = station_commands(kit, call, width, off=self.row['off'][label] or None)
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
            self.open(bounds)
            if kind == 'burst': self.deliver(bounds)
            elif kind == 'robust-word-loss': self.robust_word_loss(bounds)
            elif kind == 'identify': self.identify(bounds)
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
    found = [f for side in notes.get('findings', {}).values() for f in side]
    outcome = 'fail' if value['status'] == 'pass' and found else value['status']
    return dict(case=row['case']['name'], kind=row['case']['kind'], a=row['a'], b=row['b'], pair=f"{row['a']}+{row['b']}",
                caller=row['caller'], seed=row['case'].get('seed'),
                outcome=outcome, terminal=value.get('terminal'), reason=value.get('reason') or ('; '.join(f['line'] for f in found) or None),
                connect_to_data_s=notes.get('connect_to_data_s'), seeds=dict(channel=row['root_seed_hex'], stations=row['seeds']),
                findings=found, ids=notes.get('ids'), observations={k: notes[k] for k in ('identification', 'refusals', 'keyed') if k in notes},
                directory=str(directory))


def line(entry):
    delay = '' if entry['connect_to_data_s'] is None else f"{entry['connect_to_data_s']:.1f}"
    return f"{entry['case']:<34} {entry['pair']:<26} {entry['caller']:<6} {entry['outcome']:<18} {delay:>6}  {entry['reason'] or ''}"
