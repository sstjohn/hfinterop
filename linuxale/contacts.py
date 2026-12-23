# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""hfmodem ALE stations making contacts on one simulated channel."""
from dataclasses import dataclass, field
import random

import numpy as np
from hfmodem.bateleur.ale import fsk, words as W
from hfmodem.bateleur.ale.controller import Config, Controller

RATE = fsk.FS
STEP = RATE // 20
RMS = .12


class Station:
    def __init__(self, air, config):
        self.air, self.busy_until, self.rx = air, 0, fsk.DualReceiver()
        self.ctl = Controller(config, tune=lambda channel: True, send=self.send,
                              expect=self.rx.expect, utc=lambda now: now)
        self.ctl._rng = random.Random(self.name)

    @property
    def name(self):
        return self.ctl.me[0]

    def send(self, words):
        audio = fsk.modulate(words)
        start = max(self.air.at, self.busy_until)
        self.busy_until = start + audio.size
        self.air.key(self, start, words, audio)
        return audio.size / RATE

    def hear(self, audio, now):
        for event in self.rx.push(audio):
            self.ctl.heard(event, now, age=(self.rx.samples - event.end) / RATE)
        if self.rx.signal:
            self.ctl.signal(now)

    def reports(self, kind):
        return [(event.peer, event.text) for event in self.ctl.events if event.kind == kind]


class Air:
    def __init__(self, *configs):
        self.at, self.sent, self.audio = 0, [], np.zeros(0)
        self.stations = [Station(self, config) for config in configs]

    @property
    def now(self):
        return self.at / RATE

    def key(self, sender, start, words, audio):
        end = start + audio.size
        if end > self.audio.size:
            self.audio = np.concatenate([self.audio, np.zeros(end - self.audio.size)])
        self.audio[start:end] += audio
        self.sent.append(dict(station=sender.name, start=start, end=end, words=[int(w) for w in words]))

    def run(self, seconds, until=lambda: False):
        end = self.at + round(seconds * RATE)
        while self.at < end and not until():
            start, self.at = self.at, self.at + STEP
            for station in self.stations:
                station.ctl.tick(self.now)
            block = np.zeros(STEP)
            heard = self.audio[start:self.at]
            block[:heard.size] = heard
            for station in self.stations:
                own = np.zeros(STEP, dtype=bool)
                for burst in self.sent:
                    if burst['station'] == station.name:
                        own[max(0, burst['start'] - start):max(0, burst['end'] - start)] = True
                station.hear(np.where(own, 0, block), self.now)

    def quiet(self):
        return self.at >= self.audio.size + RATE

    def settle(self, seconds=30):
        self.run(seconds, self.quiet)


@dataclass
class Contact:
    audio: np.ndarray
    bursts: list
    problems: list = field(default_factory=list)

    @property
    def words(self):
        return [word for burst in self.bursts for word in burst['words']]


def config(name, **options):
    return Config(addresses=[name], channels=options.pop('channels', ['A']), **options)


def handshake(caller, called, *, channels=1, amd='', lqa=False):
    names = [str(n) for n in range(channels)]
    air = Air(config(caller, channels=names), config(called, channels=names))
    a, b = air.stations
    air.run(1)
    a.ctl.call(called, air.now, amd=amd, lqa=lqa, channel=0)
    linked = lambda: bool(a.reports('LINKED') and b.reports('LINKED'))
    air.run(60, linked)
    air.settle()
    problems = [] if linked() else ['the stations did not link']
    if amd and (caller, amd) not in b.reports('AMD'):
        problems.append('the called station did not report the message')
    a.ctl.hang_up(air.now)
    air.settle()
    if not b.reports('LINK_ENDED'):
        problems.append('the called station did not hear the link end')
    return Contact(air.audio, air.sent, problems)


def sounding(name, terminator):
    air = Air(config(name), config('BOB'))
    a, b = air.stations
    air.run(1)
    sent = a.ctl.sound(air.now, terminator=terminator)
    air.settle()
    heard = any(peer == name for peer, _ in b.reports('HEARD'))
    return Contact(air.audio, air.sent, [] if sent and heard else ['the sound was not heard'])


def allcall(caller, amd):
    air = Air(config(caller), config('BOB'), config('JOE'))
    a, *others = air.stations
    air.run(1)
    a.ctl.allcall(air.now, amd=amd)
    air.settle()
    problems = [f'{s.name} did not link' for s in others if not s.reports('LINKED')]
    a.ctl.hang_up(air.now)
    air.settle()
    return Contact(air.audio, air.sent, problems)


def slotted(caller, members, start):
    air = Air(config(caller), *members)
    a, *others = air.stations
    air.run(1)
    start(a.ctl, air.now)
    air.run(120, lambda: all(s.reports('LINKED') for s in air.stations))
    air.settle()
    problems = [f'{s.name} did not link' for s in air.stations if not s.reports('LINKED')]
    a.ctl.hang_up(air.now)
    air.settle()
    return Contact(air.audio, air.sent, problems)


def group():
    return slotted('SAM', [config('BOB'), config('JOE')],
                   lambda ctl, now: ctl.call(['BOB', 'JOE'], now))


def net():
    return slotted('SAM', [config('BOB', nets={'NET1': ('BOB', 1)}), config('JOE', nets={'NET1': ('JOE', 2)})],
                   lambda ctl, now: ctl.call('NET1', now, members=['BOB', 'JOE']))


def anycall():
    return slotted('SAM', [config('BOB')], lambda ctl, now: ctl.anycall(now))


def framed(words, modulate=fsk.modulate):
    audio = np.concatenate([np.zeros(RATE), modulate(words)])
    return Contact(audio, [dict(station='', start=RATE, end=audio.size, words=words)])


def reversed_bits():
    def modulate(words):
        bits = np.concatenate([np.tile(W.to_air(word), 3) for word in words]).reshape(-1, 3)
        return fsk.modulate([bits[:, ::-1].reshape(-1)])
    return framed(W.call('JOE', 'SAMUEL'), modulate)


CASES = {
    'call': lambda: handshake('SAM', 'JOE'),
    'scanning-call': lambda: handshake('SAM', 'JOE', channels=3),
    'long-address': lambda: handshake('N0CALL', 'ABCDEFGHIJKLMNO'),
    'short-address': lambda: handshake('K', 'N1'),
    'amd-letters': lambda: handshake('SAM', 'JOE', amd='MEETUSATNOON'),
    'amd-spaces': lambda: handshake('SAM', 'JOE', amd='MEET AT 1400Z, CH 3.'),
    'lqa-request': lambda: handshake('SAM', 'JOE', lqa=True),
    'sound-tis': lambda: sounding('N0CALL', W.TIS),
    'sound-twas': lambda: sounding('N0CALL', W.TWAS),
    'allcall': lambda: allcall('SAM', 'NETAT1900'),
    'anycall': anycall,
    'group': group,
    'net': net,
}
CONTROLS = {'reversed-bits': reversed_bits}
