# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""ARDOP Burst sessions: the clean-pair driver and what a Burst pass requires."""
import re

from ardop.contracts import RATE, capabilities, payload
from ardop.pair import Pair, ProtocolFailure

AGREEMENT_SECONDS = 60
WARM_SECONDS = 3


def station_commands(kit, call, limit, *, off=None, policy='MAX'):
    """Host commands that prepare one station at ARQBW limit and policy. off names the switch that turns Burst
    off: a FORCED limit, under which no Burst kit uses Burst, or the kit's own host command."""
    switch = capabilities()[kit].get('burst_switch')
    commands = [f'MYCALL {call}', 'PROTOCOLMODE ARQ', f'ARQBW {limit}{"FORCED" if off == "forced" else policy}',
                'ARQTIMEOUT 120', 'CWID FALSE']
    if switch and off != "start": commands.append(f"{switch} {'FALSE' if off == 'host' else 'TRUE'}")
    return ['INITIALIZE', *commands, 'LISTEN TRUE']


def switches(kit):
    """The ways a Burst kit can be run with Burst off."""
    return ('forced', *capabilities()[kit].get('burst_off', ()))


def unavailable(row, capabilities):
    for side in ('a', 'b'):
        widths = capabilities[row[side]]['burst_widths']
        if row[f'bandwidth_{side}'] not in widths:
            return f'{row[side]} has no {row[f"bandwidth_{side}"]} Hz Burst width'
    return None


def streams(reports):
    """Burst sessions in one station's reports, oldest first. Each stream takes the last width reported since
    the previous close, with the sample time it was reported at."""
    found = []; width = width_at = None
    for at, report in ((r.get('at'), r['report']) for r in reports):
        if match := re.fullmatch(r'BW ([0-9]+)', report):
            width, width_at = int(match[1]), at
            if found and found[-1]['closed'] is None: found[-1].update(width=width, width_at=at)
        elif match := re.fullmatch(r'STATUS BURST-STREAM CONNECTED (\S+)', report):
            found.append(dict(id=match[1], width=width, width_at=width_at, closed=None))
        elif match := re.fullmatch(r'STATUS BURST-STREAM CLOSED ACK=([0-9]+) RX=([0-9]+)(.*)', report):
            if not found: raise ProtocolFailure('Burst stream closed before it opened', 'burst-close')
            found[-1]['closed'] = dict(confirmed=int(match[1]), received=int(match[2]), note=match[3].strip() or None)
            width = width_at = None
    return found


class BurstPair(Pair):
    def prepare(self, label, off=None):
        return station_commands(self.row[label.lower()], self.row['calls'][label], self.row[f'bandwidth_{label.lower()}'], off=off)

    def execute(self):
        row = self.row; bounds = row['scenario']['bounds_seconds']
        self.sent = dict(A=0, B=0); self.sessions = 0
        for label in ('A', 'B'):
            for command in self.prepare(label): self.ends[label].host(command, 0)
        self.boundary(); self.idle(WARM_SECONDS)
        if row['scenario']['name'] == 'negative-paths': return self.negatives()
        if row['scenario']['name'] == 'idle-close-reconnect': return self.reconnects()
        self.open(bounds)
        self.deliver(bounds)
        self.close(row['caller'], bounds)
        return 'complete'

    def open(self, bounds):
        caller = self.row['caller']; callee = 'B' if caller == 'A' else 'A'
        self.phase = 'connect'; placed = self.at
        self.submit(caller, f"{self.row['call']} {self.row['calls'][callee]} 5")
        started = self.at + 480
        self.wait(lambda: all(e.connected for e in self.ends.values()), bounds['connect'], 'connect deadline')
        self.measurements.append(dict(kind='connect', start=started, end=self.at))
        self.sessions += 1
        self.marks = {label: len(end.got) for label, end in self.ends.items()}
        end = self.at + AGREEMENT_SECONDS * RATE
        def agreed(end):
            found = streams(end.burst)
            return len(found) >= self.sessions and found[-1]['width'] is not None
        while self.at < end and not all(agreed(e) for e in self.ends.values()): self.step()
        opened = {label: streams(e.burst) for label, e in self.ends.items()}
        short = [label for label, found in opened.items() if len(found) < self.sessions]
        if short: raise ProtocolFailure(f'{", ".join(short)}: connected without a Burst stream', 'burst-not-agreed')
        latest = {label: found[-1] for label, found in opened.items()}
        if latest['A']['id'] != latest['B']['id']: raise ProtocolFailure('stations name different Burst streams', 'burst-not-agreed')
        self.check_width(latest)
        # A width reported before the call belongs to no stream of this session.
        if early := [label for label, stream in latest.items() if stream['width_at'] is not None and stream['width_at'] < placed]:
            raise ProtocolFailure(f'{", ".join(early)}: Burst width reported before the call', 'burst-not-agreed')
        self.measurements.append(dict(kind='burst-agreement', start=started, end=self.at, stream=latest['A']['id'],
                                      reported_width=self.row['expected_burst']))

    def check_width(self, latest):
        for label, stream in latest.items():
            if stream['width'] is None: raise ProtocolFailure(f'{label}: no Burst width reported', 'burst-not-agreed')
            if stream['width'] != self.row['expected_burst']:
                raise ProtocolFailure(f'{label}: Burst width {stream["width"]} differs from {self.row["expected_burst"]}', 'burst-not-agreed')

    def close(self, closer, bounds):
        self.phase = 'close'; started = self.at + 480
        self.submit(closer, 'DISCONNECT')
        self.wait(lambda: all(not e.connected for e in self.ends.values()), bounds['close'], 'close deadline')
        self.idle(1)
        self.measurements.append(dict(kind='close', start=started, end=self.at))
        received = {label: len(end.got) - self.marks[label] for label, end in self.ends.items()}
        latest = {label: streams(end.burst)[-1] for label, end in self.ends.items()}
        self.check_width(latest)
        for label, stream in latest.items():
            closed = stream['closed']; other = 'B' if label == 'A' else 'A'
            if closed is None: raise ProtocolFailure(f'{label}: Burst stream ended without a close report', 'burst-close')
            if closed['note'] or (closed['confirmed'], closed['received']) != (received[other], received[label]):
                raise ProtocolFailure(f'{label}: close report {closed} differs from the delivered bytes', 'burst-close')

    def exchange_one(self, sender, generation, size, bounds):
        receiver = 'B' if sender == 'A' else 'A'
        data = payload(size, sender, generation); self.expected[receiver].extend(data)
        self.phase = 'delivery'
        self.ends[sender].data(data, self.at + 480); self.step()
        self.wait(lambda: bytes(self.ends[receiver].got) == bytes(self.expected[receiver]), bounds['delivery'], 'delivery deadline')

    def reconnects(self):
        bounds = self.row['scenario']['bounds_seconds']; generation = 0; names = set()
        for idle in self.row['scenario']['idle_periods']:
            for closer in self.row['scenario']['close_initiators']:
                self.open(bounds)
                names.add(self.measurements[-1]['stream'])
                self.exchange_one(self.row['caller'], generation, 64, bounds); generation += 1
                self.idle(idle)
                self.close(closer, bounds); self.idle(10)
                self.coverage.append(dict(check=f'reconnect after {idle} s idle, {closer} closes', status='pass'))
        if len(names) != self.sessions: raise ProtocolFailure('two sessions share a Burst stream name', 'burst-not-agreed')
        return 'complete'

    def negatives(self):
        """Calls that must not connect, and a listener that does not offer Burst."""
        row = self.row; caller = row['caller']; listener = 'B' if caller == 'A' else 'A'
        bounds = row['scenario']['bounds_seconds']
        def refused(name, target):
            self.submit(caller, f"{row['call']} {target} 2"); self.idle(60)
            if any(e.ever_connected or e.got for e in self.ends.values()): raise ProtocolFailure(f'{name}: unexpected connection or data', 'integrity')
            self.submit(caller, 'ABORT'); self.submit(listener, 'ABORT'); self.idle(5)
            self.coverage.append(dict(check=name, status='pass'))
        refused('wrong-target', 'N0ZZZ')
        self.submit(listener, 'LISTEN FALSE'); self.step()
        refused('listener-disabled', row['calls'][listener])
        kit = row[listener.lower()]
        for command in self.prepare(listener, off='host' if 'host' in switches(kit) else 'forced')[3:]: self.submit(listener, command)
        self.step()
        if row['call'] == 'BURSTCALL':
            refused('burst-declined', row['calls'][listener])
            return 'expected-rejection'
        self.submit(caller, f"ARQCALL {row['calls'][listener]} 5")
        self.wait(lambda: all(e.connected for e in self.ends.values()), bounds['connect'], 'connect deadline')
        self.exchange_one(caller, 0, 257, bounds)
        self.phase = 'close'; self.submit(caller, 'DISCONNECT')
        self.wait(lambda: all(not e.connected for e in self.ends.values()), bounds['close'], 'close deadline')
        if any(streams(e.burst) for e in self.ends.values()): raise ProtocolFailure('Burst stream opened with a station that has Burst off', 'burst-not-agreed')
        self.coverage.append(dict(check='burst-declined', status='pass'))
        return 'complete'
