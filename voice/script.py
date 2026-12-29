# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""The test script: eight overs of a contact, five sentences each.

Callsigns are a Q, a digit and two or three letters. The ITU Radio Regulations
(Appendix 42) allocate no call sign series beginning with Q to any
administration, since Q is set aside for the Q code, so no station holds one.
"""
from dataclasses import dataclass
import hashlib
import json
import random
import string

SEED = 'hfinterop.voice-script/1'
DIGITS = ('zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine')
PHONETIC = dict(zip(string.ascii_uppercase, (
    'alfa', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel', 'india', 'juliett', 'kilo', 'lima',
    'mike', 'november', 'oscar', 'papa', 'quebec', 'romeo', 'sierra', 'tango', 'uniform', 'victor', 'whiskey',
    'xray', 'yankee', 'zulu')))
# Piper reads "xray" as one odd word; the scorer folds "x-ray" back to it.
SPOKEN_LETTER = dict(PHONETIC, X='x-ray')


@dataclass(frozen=True)
class Field:
    kind: str
    value: str

    def spoken(self):
        if self.kind == 'callsign':
            # Commas make the synthesizer pause between letters, as an operator spelling a call does.
            return ', '.join(DIGITS[int(c)] if c.isdigit() else SPOKEN_LETTER[c].capitalize() for c in self.value)
        if self.kind == 'report':
            return ' '.join(DIGITS[int(c)] for c in self.value)
        return self.value


def callsigns(count, seed=SEED):
    rng = random.Random(seed)
    calls = []
    while len(calls) < count:
        call = 'Q' + rng.choice(string.digits) + ''.join(rng.choice(string.ascii_uppercase) for _ in range(rng.choice((2, 3))))
        if call not in calls:
            calls.append(call)
    return calls


def text(parts):
    return ''.join(p.spoken() if isinstance(p, Field) else p for p in parts)


def overs():
    """Each over: the sending station's callsign and five sentences, each a tuple of text and fields."""
    a, b, c, d = (Field('callsign', call) for call in callsigns(4))
    name = {k: Field('name', v) for k, v in zip('abcd', ('Marta', 'Tobias', 'Ingrid', 'Rafael'))}
    place = {k: Field('place', v) for k, v in zip('abcd', ('Lisbon', 'Winnipeg', 'Adelaide', 'Nairobi'))}
    r = {k: Field('report', k) for k in ('59', '57', '55', '45', '33')}
    script = [
        (a, [('CQ CQ CQ, this is ', a, ' calling CQ.'),
             ('This is ', a, ', listening for any station.'),
             ('The band seems quiet this evening.',),
             ('Please call ', a, ' if you can copy me.'),
             (a, ' is standing by.')]),
        (b, [(a, ', this is ', b, ' returning your call.'),
             ('You are ', r['59'], ' here in ', place['b'], '.'),
             ('My name is ', name['b'], '.'),
             ('The antenna is a dipole at ten meters.',),
             ('Back to you, ', a, ', from ', b, '.')]),
        (a, [(b, ' from ', a, ', thanks for the call.'),
             ('Your signal is ', r['57'], ' with some fading.'),
             ('The name here is ', name['a'], ' and I am in ', place['a'], '.'),
             ('It is cold and clear tonight.',),
             (b, ', this is ', a, ', over.')]),
        (c, [('Break break, this is ', c, '.'),
             ('Sorry to interrupt, I have a short message for ', b, '.'),
             ('You are ', r['55'], ' into ', place['c'], '.'),
             ('My name is ', name['c'], ' and the radio runs on batteries.'),
             (c, ' listening.')]),
        (b, [(c, ', this is ', b, ', good to hear you.'),
             ('Your report is ', r['45'], ' and readable.'),
             ('Please send the message slowly.',),
             ('The noise here is rising with the sun.',),
             (c, ' from ', b, ', go ahead.')]),
        (c, [('Roger, ', b, ', the meeting moves to Thursday.',),
             ('Bring the spare cable and the small toolbox.',),
             ('The repeater battery needs a charge before then.',),
             ('That is all from ', place['c'], ' today.'),
             (b, ', this is ', c, ', clear.')]),
        (d, [('Is the frequency in use? This is ', d, '.'),
             (a, ', I hear you ', r['33'], ' in ', place['d'], '.'),
             ('My name is ', name['d'], ' and this is my first contact today.'),
             ('The wind has taken down half of my antenna.',),
             (d, ' standing by for ', a, '.')]),
        (a, [(d, ', this is ', a, ', you are weak but readable.'),
             ('Thank you for the contact, ', name['d'], '.'),
             ('I will send a card by mail next week.',),
             ('Good luck with the antenna repairs.',),
             ('Seventy three, ', d, ', this is ', a, ', clear.')]),
    ]
    return [dict(station=station.value, sentences=sentences) for station, sentences in script]


def sentences(limit=None):
    """The script as a flat list of sentences with their over, in reading order."""
    out = [dict(over=i, station=over['station'], parts=parts)
           for i, over in enumerate(overs()) for parts in over['sentences']]
    return out[:limit]


def describe():
    lines = [dict(over=s['over'], station=s['station'], text=text(s['parts']),
                  fields=[dict(kind=p.kind, value=p.value) for p in s['parts'] if isinstance(p, Field)])
             for s in sentences()]
    return dict(seed=SEED, callsign_rule='Q, a digit and two or three letters; ITU RR Appendix 42 allocates no Q series',
                sentences=len(lines), sha256=hashlib.sha256(json.dumps(lines, sort_keys=True).encode()).hexdigest())
