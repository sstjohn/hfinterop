# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Seeded host-interface robustness cases and their classification.

A case is a list of host operations derived from a root seed and its index,
so `case(interface, seed, id)` regenerates any case exactly. Each interface
states its ports, grammar, refusal form, unsolicited status lines and the
follow-up probe that must still work after the case."""
from dataclasses import dataclass
import hashlib
import random
import re
import struct

CHUNK = 16384
OUTCOMES = ('accepted', 'refused', 'ignored', 'closed', 'hung', 'crashed', 'wrong-state',
            'not-run', 'harness-error')


def send(port, blob):
    return dict(op='send', port=port, hex=bytes(blob).hex())


def pause(seconds):
    return dict(op='pause', seconds=round(seconds, 3))


def reconnect(port):
    return dict(op='reconnect', port=port)


def chunked(port, blob):
    return [send(port, blob[i:i + CHUNK]) for i in range(0, len(blob), CHUNK)]


WL2K = 'Host Interface Spec for WL2K supported Protocols/TNCs (2017-11-09)'


@dataclass(frozen=True)
class Requirement:
    outcomes: tuple
    text: str
    source: str
    same_replies: bool = False


@dataclass
class Case:
    id: str
    interface: str
    family: str
    seed: int
    ops: list
    probe: list
    requirement: Requirement | None = None
    note: str = ''

    @property
    def calls(self):
        return INTERFACES[self.interface].calls(self.ops)

    def json(self):
        return dict(id=self.id, interface=self.interface, family=self.family, seed=self.seed,
                    ops=self.ops, probe=self.probe, note=self.note, calls=self.calls,
                    requirement=None if self.requirement is None else
                    dict(outcomes=list(self.requirement.outcomes), text=self.requirement.text,
                         source=self.requirement.source, same_replies=self.requirement.same_replies))

    @classmethod
    def load(cls, row):
        rule = row.get('requirement')
        return cls(row['id'], row['interface'], row['family'], row['seed'], row['ops'], row['probe'],
                   None if rule is None else Requirement(tuple(rule['outcomes']), rule['text'], rule['source'],
                                                         rule.get('same_replies', False)),
                   row.get('note', ''))


def word(rng, alphabet='ABCDEFGHIJKLMNOPQRSTUVWXYZ', low=3, high=8):
    return ''.join(rng.choice(alphabet) for _ in range(rng.randint(low, high)))


def callsign(rng):
    return f'{word(rng, low=1, high=2)}{rng.randint(0, 9)}{word(rng, low=1, high=3)}'


def unknown_verb(rng):
    # The ZX prefix keeps generated verbs outside every grammar and outside device commands.
    return 'ZX' + word(rng, low=3, high=6)


def cmd_lines(ops):
    stream = b''.join(bytes.fromhex(o['hex']) for o in ops if o['op'] == 'send' and o.get('port') == 'cmd')
    return stream.split(b'\r')[:-1]


def split(rng, blob, most=5):
    if len(blob) < 2:
        return [blob]
    cuts = sorted(rng.sample(range(1, len(blob)), min(len(blob) - 1, rng.randint(2, most) - 1)))
    return [blob[a:b] for a, b in zip([0, *cuts], [*cuts, len(blob)])]


def binary_noise(rng, n):
    return bytes(rng.choice([*range(0, 32), *range(127, 256)]) for _ in range(n))


FRAMING = Requirement(('accepted',), 'A command ends at its CR, however the stream is divided.',
                      f'{WL2K}, section 4.1')
CASELESS = Requirement(('accepted',), 'Commands are case insensitive.', f'{WL2K}, section 4.1')


class LineInterface:
    """CR-terminated command lines on `cmd`, bytes on `data`.

    Case commands never include the probe verb, so a probe reply cannot be a
    late answer to the case."""
    ports = ('cmd', 'data')
    sizes = (255, 256, 257, 1023, 1024, 1025, 4096, CHUNK)
    probe_verb = 'VERSION'
    split_rule = FRAMING

    def line(self, text):
        return text.encode('latin-1') + b'\r'

    def unsolicited(self, line):
        return line.startswith(self.status)

    def replies(self, events):
        return [text for port, text in events if port == 'cmd' and not self.unsolicited(text)]

    def refusal(self, line):
        return line.startswith(self.refusal_prefix)

    def answers(self, line, ops):
        """Whether a reply answers a case command: a refusal, OK, or an echo of a verb sent."""
        verbs = {l.decode('latin-1').strip().split(' ', 1)[0].upper() for l in cmd_lines(ops)}
        return self.refusal(line) or line == 'OK' or line.split(' ', 1)[0].upper() in verbs - {''}

    def close(self, ops):
        """Close a line the case left open, inside the case phase."""
        stream = b''.join(bytes.fromhex(o['hex']) for o in ops if o['op'] == 'send' and o['port'] == 'cmd')
        return ops + [send('cmd', b'\r')] if stream and not stream.endswith(b'\r') else ops

    def probe(self, ops):
        return [send('cmd', self.line(self.probe_verb))]

    def calls(self, ops):
        return any(len(words := line.decode('latin-1').upper().split()) > 1 and words[0] == self.call_verb
                   for line in cmd_lines(ops))

    def probe_ok(self, events):
        return any(line.split(' ', 1)[0] == self.probe_verb for line in self.replies(events))

    def generate(self, family, rng):
        return getattr(self, 'f_' + family.replace('-', '_'))(rng)

    def f_valid_command(self, rng):
        return [send('cmd', self.line(rng.choice(self.valid)))], None, ''

    def f_unknown_verb(self, rng):
        verb = unknown_verb(rng)
        text = verb if rng.random() < .5 else f'{verb} {word(rng)}'
        return [send('cmd', self.line(text))], self.unknown, ''

    def f_invalid_argument(self, rng):
        text, syntax = rng.choice(self.invalid)
        return [send('cmd', self.line(text))], self.invalid_rule if syntax else None, ''

    def f_oversize_line(self, rng):
        n = rng.choice(self.sizes)
        verb = rng.choice(('MYCALL ', unknown_verb(rng) + ' ', ''))
        text = (verb + word(rng, low=n, high=n))[:n]
        return chunked('cmd', self.line(text)), None, f'{n} bytes before CR'

    def f_missing_terminator(self, rng):
        return [send('cmd', rng.choice(self.valid).encode('latin-1')), pause(rng.uniform(.1, 1))], None, ''

    def f_split_write(self, rng):
        parts = split(rng, self.line(rng.choice(self.safe)))
        ops = []
        for part in parts:
            ops += [send('cmd', part), pause(rng.uniform(0, .2))]
        return ops[:-1], self.split_rule, f'{len(parts)} writes'

    def f_pipelined(self, rng):
        lines = [rng.choice(self.safe) for _ in range(rng.randint(2, 6))]
        return [send('cmd', b''.join(map(self.line, lines)))], self.split_rule, f'{len(lines)} commands in one write'

    def f_binary_in_text(self, rng):
        text = rng.choice(self.valid).encode('latin-1')
        at = rng.randint(0, len(text))
        blob = text[:at] + binary_noise(rng, rng.randint(1, 16)).replace(b'\r', b'') + text[at:]
        return [send('cmd', blob + b'\r')], None, ''

    def f_case_and_space(self, rng):
        text = rng.choice(self.safe)
        variants = ('lower', 'leading', 'trailing', 'empty') + ('double', 'tab') * (' ' in text)
        variant = rng.choice(variants)
        text = dict(lower=text.lower(), leading=' ' + text, trailing=text + ' ',
                    double=text.replace(' ', '  ', 1), tab=text.replace(' ', '\t', 1), empty='')[variant]
        return [send('cmd', self.line(text))], CASELESS if variant == 'lower' else None, variant

    def f_interleave(self, rng):
        parts = split(rng, self.line(rng.choice(self.safe)), 3)
        ops = []
        for part in parts:
            ops += [send('cmd', part), *chunked('data', self.data_bytes(rng, rng.randint(1, 64)))]
        return ops[:-1], None, ''

    def f_rapid_reconnect(self, rng):
        n = rng.randint(2, 8)
        ops = []
        for _ in range(n):
            ops += [reconnect(rng.choice(self.ports)), pause(rng.uniform(0, .05))]
        return ops, None, f'{n} reconnects'

    def f_out_of_state(self, rng):
        name, ops = rng.choice(self.states(rng))
        return ops, None, name


class Vara(LineInterface):
    name = 'vara'
    status = ('IAMALIVE', 'BUSY ', 'BUFFER ', 'PTT ', 'REGISTERED', 'ENCRYPTION', 'BITRATE', 'SN ', 'PENDING',
              'CANCELPENDING', 'CONNECTED', 'DISCONNECTED', 'LINK REGISTERED')
    refusal_prefix = 'WRONG'
    # WRONG is recorded as a refusal; no written description at hand states when it is due.
    unknown = invalid_rule = None
    call_verb = 'CONNECT'
    # Commands the bench sends in its VARA sessions and host comparisons.
    valid = ('MYCALL N0CALL', 'BW500', 'BW2300', 'BW2750', 'COMPRESSION OFF', 'COMPRESSION TEXT',
             'COMPRESSION FILES', 'LISTEN ON', 'LISTEN OFF', 'DRIVELEVEL -5', 'RETRIES 5', 'TUNE OFF',
             'IGNOREKISSDCD OFF', 'GATEWAY OFF', 'CWID OFF', 'PUBLIC ON', 'CLEANTXBUFFER', 'ABORT', 'DISCONNECT')
    safe = ('MYCALL N0CALL', 'BW2300', 'COMPRESSION OFF', 'LISTEN ON', 'LISTEN OFF')
    invalid = (('DRIVELEVEL x', True), ('RETRIES x', True), ('IGNOREKISSDCD x', True), ('LISTEN MAYBE', True),
               ('COMPRESSION BOGUS', True), ('BW123', True), ('DRIVELEVEL -31', False), ('DRIVELEVEL 3', False),
               ('RETRIES 256', False), ('TUNE -10', False), ('MYCALL', False), ('CONNECT N0CALL', False))
    families = ('valid-command', 'unknown-verb', 'invalid-argument', 'oversize-line', 'missing-terminator',
                'split-write', 'pipelined', 'binary-in-text', 'case-and-space', 'interleave',
                'rapid-reconnect', 'out-of-state', 'data-burst')
    preamble = ('MYCALL N0CALL', 'BW2300', 'COMPRESSION OFF', 'LISTEN ON')

    def data_bytes(self, rng, n):
        return rng.randbytes(n)

    def states(self, rng):
        call = callsign(rng)
        return [('data-before-connect', chunked('data', rng.randbytes(rng.randint(1, 512)))),
                ('disconnect-while-idle', [send('cmd', self.line('DISCONNECT'))]),
                ('abort-while-idle', [send('cmd', self.line('ABORT'))]),
                ('connect-twice', [send('cmd', self.line(f'CONNECT N0CALL {call}'))] * 2)]

    def f_data_burst(self, rng):
        n = rng.choice((1, 255, 4096, 65536))
        return chunked('data', rng.randbytes(n)), None, f'{n} bytes'


class Ardop(LineInterface):
    name = 'ardop'
    status = ('BUFFER ', 'PTT ', 'BUSY ', 'NEWSTATE ', 'STATUS ', 'PENDING', 'CANCELPENDING', 'STATE ', 'PING',
              'TARGET ', 'CONNECTED', 'DISCONNECTED', 'REJECTED')
    refusal_prefix = 'FAULT'
    unknown = invalid_rule = Requirement(('refused',), 'A command with improper syntax or parameter values is answered FAULT.',
                                         f'{WL2K}, appendix C')
    call_verb = 'ARQCALL'
    # Commands the bench sends in its ARDOP pairs, contacts and host contract.
    valid = ('MYCALL N0CALL', 'PROTOCOLMODE ARQ', 'LISTEN TRUE', 'LISTEN FALSE', 'ARQBW 500MAX',
             'ARQBW 2000FORCED', 'ARQTIMEOUT 120', 'FSKONLY FALSE', 'CALLBW', 'ABORT', 'DISCONNECT')
    safe = ('MYCALL N0CALL', 'LISTEN TRUE', 'ARQTIMEOUT 120', 'ARQBW 500MAX')
    invalid = (('LISTEN MAYBE', True), ('ARQTIMEOUT x', True), ('ARQBW 123FORCED', True), ('FSKONLY 7', True),
               ('ARQBW 500', False), ('ARQTIMEOUT 0', False), ('ARQTIMEOUT 100000', False), ('ARQCALL', False),
               ('CALLBW UNDEFINED', False), ('MYCALL', False))
    families = ('valid-command', 'unknown-verb', 'invalid-argument', 'oversize-line', 'missing-terminator',
                'split-write', 'pipelined', 'binary-in-text', 'case-and-space', 'interleave',
                'rapid-reconnect', 'out-of-state', 'data-framing')
    preamble = ('MYCALL N0CALL', 'PROTOCOLMODE ARQ', 'LISTEN TRUE')

    def data_bytes(self, rng, n):
        return frame(rng.randbytes(n))

    def states(self, rng):
        call = callsign(rng)
        return [('data-before-connect', chunked('data', frame(rng.randbytes(rng.randint(1, 512))))),
                ('disconnect-while-idle', [send('cmd', self.line('DISCONNECT'))]),
                ('abort-while-idle', [send('cmd', self.line('ABORT'))]),
                ('arqcall-twice', [send('cmd', self.line(f'ARQCALL {call} 5'))] * 2)]

    def f_data_framing(self, rng):
        variant = rng.choice(('zero-length', 'truncated', 'longest', 'split-prefix', 'coalesced'))
        body = rng.randbytes(rng.randint(1, 256))
        blob = dict(zero_length=b'\0\0', truncated=struct.pack('>H', len(body) + 64) + body,
                    longest=frame(rng.randbytes(65535)), split_prefix=frame(body),
                    coalesced=frame(body) + frame(body[::-1]))[variant.replace('-', '_')]
        if variant == 'split-prefix':
            return [send('data', blob[:1]), pause(.1), *chunked('data', blob[1:])], None, variant
        return chunked('data', blob), None, variant


def frame(body):
    return struct.pack('>H', len(body)) + body


def stuffed(channel, code, length, payload, crc_error=0):
    """A JHOST4 frame with a stated length byte and an optional CRC bit error."""
    from signum.host import crc
    body = bytes((channel, code, length)) + payload
    body += struct.pack('<H', crc(body) ^ crc_error)
    return b'\xaa\xaa' + body.replace(b'\xaa', b'\xaa\x00')


REPEAT = Requirement(('accepted', 'refused'), 'A frame repeating the previous sequence toggle is discarded and '
                     'the previous response is sent again unchanged.',
                     f'{WL2K}, appendix A (host mode protocol overview) and appendix B (SCS CRC hostmode)',
                     same_replies=True)


class Ptc:
    """WA8DED host mode with the SCS CRC extension (JHOST4) on one serial stream.

    `channel` is the host-mode channel the cases address; the CLI sets it."""
    name = 'ptc'
    ports = ('host',)
    channel = 4
    preamble = ('JHOST4',)
    valid = ('G', 'MOde 0', 'LIsten 0', 'LIsten 1', '%O', '%I')
    invalid = ('MOde 99', 'LIsten x', 'C', 'MOde')
    families = ('valid-command', 'unknown-verb', 'invalid-argument', 'split-write', 'truncated-frame',
                'bad-crc', 'bad-stuffing', 'length-mismatch', 'wrong-channel', 'repeated-toggle',
                'out-of-state', 'noise', 'oversize-frame', 'rapid-reconnect')

    def frames(self, *items):
        from signum.host import frame as jhost
        return [jhost(self.channel if channel is None else channel, command, toggle, payload)
                for toggle, (channel, command, payload) in enumerate(items)]

    def generate(self, family, rng):
        ops, toggle, note = getattr(self, 'f_' + family.replace('-', '_'))(rng)
        return ops, REPEAT if family == 'repeated-toggle' else None, note, toggle

    def calls(self, ops):
        for op in ops:
            blob = bytes.fromhex(op.get('hex', ''))
            body = blob[2:].replace(b'\xaa\x00', b'\xaa')
            if blob[:2] == b'\xaa\xaa' and len(body) > 5 and body[1] & 1 and body[3:5].upper() == b'C ':
                return True
        return False

    def probe_for(self, toggle):
        from signum.host import frame as jhost
        return [send('host', jhost(self.channel, True, toggle & 1, b'G'))]

    def one(self, payload, command=True, channel=None):
        return self.frames((channel, command, payload))[0]

    def f_valid_command(self, rng):
        return [send('host', self.one(rng.choice(self.valid).encode()))], 1, ''

    def f_unknown_verb(self, rng):
        return [send('host', self.one(unknown_verb(rng).encode()))], 1, ''

    def f_invalid_argument(self, rng):
        return [send('host', self.one(rng.choice(self.invalid).encode()))], 1, ''

    def f_split_write(self, rng):
        ops = []
        for part in split(rng, self.one(b'G')):
            ops += [send('host', part), pause(rng.uniform(0, .2))]
        return ops[:-1], 1, ''

    def f_truncated_frame(self, rng):
        blob = self.one(rng.choice(self.valid).encode())
        return [send('host', blob[:rng.randint(1, len(blob) - 1)]), pause(rng.uniform(.1, 1))], 1, ''

    def f_bad_crc(self, rng):
        payload = rng.choice(self.valid).encode()
        return [send('host', stuffed(self.channel, 1, len(payload) - 1, payload, 1 << rng.randint(0, 15)))], 0, ''

    def f_bad_stuffing(self, rng):
        blob = self.one(b'G')
        return [send('host', blob[:3] + b'\xaa' + bytes([rng.randint(1, 0xa9)]) + blob[3:])], 0, ''

    def f_length_mismatch(self, rng):
        payload = rng.choice(self.valid).encode()
        declared = (len(payload) - 1 + rng.choice((1, 2, 17, 200))) % 256
        return [send('host', stuffed(self.channel, 1, declared, payload)), pause(.2)], 0, f'declares {declared + 1} bytes'

    def f_wrong_channel(self, rng):
        channel = rng.choice([c for c in (0, 1, 4, 31, 254, 255) if c != self.channel])
        return [send('host', self.one(rng.choice(self.valid).encode(), channel=channel))], 1, f'channel {channel}'

    def f_repeated_toggle(self, rng):
        blob = self.one(b'G')
        return [send('host', blob)] * rng.randint(2, 4), 1, ''

    def f_out_of_state(self, rng):
        variant = rng.choice(('data-before-connect', 'disconnect-while-idle', 'connect-twice'))
        if variant == 'data-before-connect':
            return [send('host', self.one(rng.randbytes(rng.randint(1, 256)), command=False))], 1, variant
        if variant == 'disconnect-while-idle':
            return [send('host', self.one(b'D'))], 1, variant
        call = callsign(rng).encode()
        return [send('host', blob) for blob in self.frames((None, True, b'C ' + call), (None, True, b'C ' + call))], 2, variant

    def f_noise(self, rng):
        return [send('host', rng.randbytes(rng.randint(1, 512)))], 0, ''

    def f_oversize_frame(self, rng):
        blob = self.one(rng.randbytes(256), command=False)
        extra = rng.randint(1, 64)
        return [send('host', blob + rng.randbytes(extra))], 1, f'256-byte information frame and {extra} stray bytes'

    def f_rapid_reconnect(self, rng):
        n = rng.randint(2, 8)
        return [op for _ in range(n) for op in (reconnect('host'), pause(rng.uniform(0, .05)))], 0, f'{n} reconnects'

    def parse(self, blob):
        from signum.host import response
        try:
            return response(blob)
        except ValueError:
            return None

    def replies(self, events):
        stream = b''.join(blob for port, blob in events if port == 'host')
        # Stuffing keeps AA AA to frame starts, so the stream splits there.
        head, *frames = stream.split(b'\xaa\xaa')
        return [head] * bool(head) + [b'\xaa\xaa' + f for f in frames]

    def refusal(self, blob):
        # AA AA AA 55 asks the host to repeat its frame: the frame was not taken.
        parsed = self.parse(blob)
        return blob == b'\xaa\xaa\xaa\x55' or parsed is not None and parsed[1] == 2

    def answers(self, blob, ops):
        return True

    def unsolicited(self, blob):
        return False

    def probe_ok(self, events):
        return any((parsed := self.parse(blob)) is not None and parsed[0] == self.channel
                   for blob in self.replies(events))


INTERFACES = {i.name: i for i in (Vara(), Ardop(), Ptc())}
CASE_ID = re.compile(r'(vara|ardop|ptc)-([0-9]{4,})-([a-z-]+)')


def case_seed(root, interface, index):
    digest = hashlib.sha256(f'hfinterop.host-fuzz/1:{root}:{interface}:{index}'.encode()).digest()
    return int.from_bytes(digest[:8], 'big')


def generate(interface, root, index):
    iface = INTERFACES[interface]
    family = iface.families[index % len(iface.families)]
    seed = case_seed(root, interface, index)
    rng = random.Random(seed)
    if isinstance(iface, Ptc):
        ops, requirement, note, toggle = iface.generate(family, rng)
        probe = iface.probe_for(toggle)
    else:
        ops, requirement, note = iface.generate(family, rng)
        ops = iface.close(ops)
        probe = iface.probe(ops)
    return Case(f'{interface}-{index:04d}-{family}', interface, family, seed, ops, probe, requirement, note)


def cases(interface, root, count, start=0):
    return [generate(interface, root, i) for i in range(start, start + count)]


def replay(case_id, root):
    match = CASE_ID.fullmatch(case_id)
    if not match:
        raise ValueError(f'not a host-fuzz case id: {case_id!r}')
    found = generate(match[1], root, int(match[2]))
    if found.id != case_id:
        raise ValueError(f'{case_id} names family {match[3]}, but index {int(match[2])} is {found.family}')
    return found


def classify(case, obs):
    """Name one effect from observations, then check it against the requirement, if any.

    obs: replies (case-phase events), closed, exit, stalled, error, probe_answered, probe_ok, reason."""
    iface = INTERFACES[case.interface]
    if obs.get('reason'):
        outcome = 'not-run'
    elif obs.get('error'):
        outcome = 'harness-error'
    elif obs.get('stalled'):
        outcome = 'hung'
    elif obs.get('exit') is not None:
        outcome = 'crashed'
    elif obs.get('closed'):
        outcome = 'closed'
    elif not obs.get('probe_answered'):
        outcome = 'hung'
    elif not obs.get('probe_ok'):
        outcome = 'wrong-state'
    else:
        replies = [r for r in iface.replies(obs.get('replies', [])) if iface.answers(r, case.ops)]
        outcome = ('refused' if any(map(iface.refusal, replies)) else
                   'accepted' if replies else 'ignored')
    requirement = case.requirement
    if requirement is None or outcome in ('not-run', 'harness-error'):
        return outcome, None
    conforms = outcome in requirement.outcomes
    if requirement.same_replies:
        sent = sum(op['op'] == 'send' for op in case.ops)
        conforms = conforms and len(replies) == sent and len(set(replies)) == 1
    return outcome, conforms
