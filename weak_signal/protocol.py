# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""FT8 and WSPR as their written descriptions give them: message bits, channel symbols, timing."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Mode:
    name: str
    bits: int
    tones: int
    symbols: int
    symbol_samples: int
    start_s: float
    slot_s: int
    bandwidth_hz: float
    smoothing_bt: float | None
    centred: bool

    @property
    def spacing_hz(self): return RATE / self.symbol_samples

    @property
    def symbol_s(self): return self.symbol_samples / RATE

    @property
    def duration_s(self): return self.symbols * self.symbol_s

    def lowest(self, freq_hz):
        return freq_hz - (self.tones - 1) / 2 * self.spacing_hz if self.centred else freq_hz


RATE = 12000
FT8 = Mode('FT8', 77, 8, 79, 1920, .5, 15, 50., 2., False)
WSPR = Mode('WSPR', 50, 4, 162, 8192, 1., 120, 6., None, True)
MODES = {mode.name: mode for mode in (FT8, WSPR)}

COSTAS = (3, 1, 4, 0, 6, 5, 2)
GRAY = (0, 1, 3, 2, 5, 6, 4, 7)
FT8_DATA = tuple(k for k in range(79) if k % 36 >= 7)
CRC14 = 0x6757
TOKENS, HASHES, GRIDS = 2063592, 2**22, 32400
HASH_FACTOR = 47055833459

WSPR_SYNC = ('110000001000111000100101111000000010010100000010110011010001'
             '101000011010101010010010110001101010001000001001001110110011'
             '010001110000010100110000000110101100011000')
POLYNOMIALS = (0xf2d05351, 0xe4613c47)
INTERLEAVE = tuple(j for j in (int(f'{i:08b}'[::-1], 2) for i in range(256)) if j < 162)

DIGITS, LETTERS = '0123456789', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
ALNUM = DIGITS + LETTERS
CALL = re.compile('(?:[A-Z0-9][A-Z]|[A-Z][A-Z0-9]?)[0-9][A-Z]{0,3}')
GRID4, GRID6 = re.compile('[A-R]{2}[0-9]{2}'), re.compile('[A-R]{2}[0-9]{2}[A-X]{2}')


def number(text, alphabet):
    value = 0
    for character in text:
        value = value * len(alphabet) + alphabet.index(character)
    return value


def mixed(text, alphabets):
    value = 0
    for character, alphabet in zip(text, alphabets, strict=True):
        value = value * len(alphabet) + alphabet.index(character)
    return value


def field(value, width):
    if not 0 <= value < 1 << width:
        raise ValueError(f'{value} does not fit {width} bits')
    return f'{value:0{width}b}'


def six(call):
    if not CALL.fullmatch(call):
        raise ValueError(f'not a standard callsign: {call}')
    return (call if call[2:3].isdigit() else ' ' + call).ljust(6)


def grid(text):
    pattern = GRID4 if len(text) == 4 else GRID6
    if not pattern.fullmatch(text):
        raise ValueError(f'not a locator: {text}')
    return mixed(text, (LETTERS[:18],) * 2 + (DIGITS,) * 2 + (LETTERS[:24],) * (len(text) - 4))


def callsign_hash(call, width):
    value = number(call.ljust(11), ' ' + ALNUM + '/')
    return (HASH_FACTOR * value % 2**64) >> (64 - width)


def bracketed(word):
    return word[0] == '<' and word[-1] == '>'


def base(call):
    return call[:-2] if call.endswith(('/P', '/R')) else call


def c28(word):
    if word in ('DE', 'QRZ', 'CQ'):
        return ('DE', 'QRZ', 'CQ').index(word)
    if word.startswith('CQ '):
        suffix = word[3:]
        return 3 + int(suffix) if suffix.isdigit() else 1003 + number(suffix.rjust(4), ' ' + LETTERS)
    if bracketed(word):
        return TOKENS + callsign_hash(word[1:-1], 22)
    alphabets = (' ' + ALNUM, ALNUM, DIGITS) + (' ' + LETTERS,) * 3
    return TOKENS + HASHES + mixed(six(base(word)), alphabets)


def ft8_standard(to, sender, extra):
    portable = to.endswith('/P') or sender.endswith('/P')
    if portable and (to.endswith('/R') or sender.endswith('/R')):
        raise ValueError('/P and /R need different message types')
    roger, last = False, extra[-1] if extra else ''
    if extra[:-1] == ['R'] and GRID4.fullmatch(last):
        roger = True
    elif extra[:-1]:
        raise ValueError('not a standard message')
    if last in ('', 'RRR', 'RR73', '73'):
        value = GRIDS + 1 + ('', 'RRR', 'RR73', '73').index(last)
    elif GRID4.fullmatch(last):
        value = grid(last)
    elif re.fullmatch('R?[+-][0-9]{2}', last):
        roger, report = last[0] == 'R', int(last.lstrip('R'))
        if not -50 <= report <= 49:
            raise ValueError('report outside the described range')
        # Reports below -30 take the codes above +49.
        value = GRIDS + 35 + report + (101 if report <= -31 else 0)
    else:
        raise ValueError('not a standard message')
    return ''.join((field(c28(to), 28), field(base(to) != to, 1), field(c28(sender), 28),
                    field(base(sender) != sender, 1), field(roger, 1), field(value, 15),
                    field(2 if portable else 1, 3)))


def ft8_nonstandard(words):
    to, sender, *extra = words
    ending = extra[0] if extra else ''
    if len(extra) > 1 or ending not in ('', 'RRR', 'RR73', '73'):
        raise ValueError('not a nonstandard-call message')
    if to == 'CQ':
        hashed, plain, flip = 0, sender, 0
    elif bracketed(to):
        hashed, plain, flip = callsign_hash(to[1:-1], 12), sender, 0
    elif bracketed(sender):
        hashed, plain, flip = callsign_hash(sender[1:-1], 12), to, 1
    else:
        raise ValueError('one callsign must be hashed')
    return ''.join((field(hashed, 12), field(number(plain.rjust(11), ' ' + ALNUM + '/'), 58), field(flip, 1),
                    field(('', 'RRR', 'RR73', '73').index(ending), 2), field(to == 'CQ', 1), field(4, 3)))


def ft8_contest(words):
    to, sender, *extra = words
    exchange, locator = extra[-2:]
    report, serial = divmod(int(exchange), 10000)
    return ''.join((field(callsign_hash(to[1:-1], 12), 12), field(callsign_hash(sender[1:-1], 22), 22),
                    field(extra[0] == 'R', 1), field(report - 52, 3), field(serial, 11),
                    field(grid(locator), 25), field(5, 3)))


def ft8_bits(message):
    words = message.split()
    if words[0] == 'CQ' and len(words) >= 3 and CALL.fullmatch(base(words[2])) \
            and re.fullmatch('[0-9]{3}|[A-Z]{1,4}', words[1]):
        words[:2] = [' '.join(words[:2])]
    if len(words) >= 4 and bracketed(words[0]) and bracketed(words[1]) and GRID6.fullmatch(words[-1]):
        return ft8_contest(words)

    def standard(word):
        return word.split()[0] in ('CQ', 'DE', 'QRZ') or bracketed(word) or CALL.fullmatch(base(word))
    if len(words) >= 2:
        slashed = [not bracketed(word) and '/' in word for word in words[:2]]
        if all(map(standard, words[:2])) and not (any(slashed) and any(map(bracketed, words[:2]))):
            try:
                return ft8_standard(words[0], words[1], words[2:])
            except ValueError:
                pass
        if words[0] == 'CQ' or any(map(bracketed, words[:2])):
            return ft8_nonstandard(words)
    if len(message) > 13:
        raise ValueError(f'no FT8 message type carries {message!r}')
    return field(number(message.rjust(13), ' ' + ALNUM + '+-./?'), 71) + '000000'


def agrees(mode, a, b):
    """Whether two messages match, ignoring the callsign hash of a CQ, which carries nothing."""
    ignored = 12 if mode is FT8 and a[73:] == b[73:] == '1100' else 0
    return a[ignored:] == b[ignored:]


def rotate(value, count):
    return (value << count | value >> (32 - count)) & 0xffffffff


def wspr_hash(call):
    """Bob Jenkins' lookup3 hashlittle over at most twelve characters, reduced to 15 bits."""
    data = call.encode('ascii')
    if len(data) > 12:
        raise ValueError(f'a WSPR hash covers at most 12 characters: {call}')
    a = b = c = (0xdeadbeef + len(data) + 146) & 0xffffffff
    words = [int.from_bytes(data.ljust(12, b'\0')[at:at + 4], 'little') for at in (0, 4, 8)]
    a, b, c = ((x + y) & 0xffffffff for x, y in zip((a, b, c), words))
    for count in (14, 11, 25, 16, 4, 14, 24):
        a, b, c = b, ((c ^ b) - rotate(b, count)) & 0xffffffff, a
    return b & 0x7fff


def wspr_call(text):
    return mixed(text, (ALNUM + ' ', ALNUM, DIGITS) + (LETTERS + ' ',) * 3)


def wspr_bits(message):
    words = message.split()
    power = int(words[-1])
    if not 0 <= power <= 60 or power % 10 not in (0, 3, 7):
        raise ValueError(f'not a WSPR power: {power}')
    head, *rest = words[:-1]
    if bracketed(head):
        locator = rest[0]
        if not GRID6.fullmatch(locator):
            raise ValueError(f'not a locator: {locator}')
        first, second, kind = wspr_call(locator[1:] + locator[0]), wspr_hash(head[1:-1]), -(power + 1)
    elif '/' in head:
        before, after = head.split('/')
        if len(after) == 1:
            call, extension = before, 60000 + ALNUM.index(after)
        elif len(after) == 2 and after.isdigit():
            call, extension = before, 60026 + int(after)
        elif len(before) <= 3:
            call, extension = after, number(before.rjust(3), ALNUM + ' ')
        else:
            raise ValueError(f'not a WSPR callsign: {head}')
        high, second = divmod(extension, 2**15)
        first, kind = wspr_call(six(call)), power + 1 + high
    else:
        if len(rest) != 1 or not GRID4.fullmatch(rest[0]):
            raise ValueError(f'not a locator: {" ".join(rest)}')
        letters = [ord(c) - ord('A') for c in rest[0][:2]] + [int(c) for c in rest[0][2:]]
        second = (179 - 10 * letters[0] - letters[2]) * 180 + 10 * letters[1] + letters[3]
        first, kind = wspr_call(six(head)), power
    return field(first, 28) + field(second * 128 + kind + 64, 22)


def convolve(bits):
    state, coded = 0, []
    for bit in bits + '0' * 31:
        state = (state << 1 | int(bit)) & 0xffffffff
        coded += [(state & taps).bit_count() & 1 for taps in POLYNOMIALS]
    return coded


def wspr_symbols(bits):
    data = [0] * 162
    for at, bit in zip(INTERLEAVE, convolve(bits)):
        data[at] = bit
    return [2 * bit + int(sync) for bit, sync in zip(data, WSPR_SYNC)]


def wspr_read(symbols):
    """The bits behind 162 received symbols, or None unless they are exactly one codeword."""
    coded = [symbols[at] >> 1 for at in INTERLEAVE]
    bits, state = '', 0
    for at in range(50):
        for bit in (0, 1):
            trial = state << 1 | bit
            if [(trial & taps).bit_count() & 1 for taps in POLYNOMIALS] == coded[2 * at:2 * at + 2]:
                bits, state = bits + str(bit), trial & 0xffffffff
                break
        else:
            return None
    return bits if wspr_symbols(bits) == list(symbols) else None


def crc14(bits):
    value = int(bits, 2) << 19
    for at in range(95, 13, -1):
        if value >> at & 1:
            value ^= CRC14 << (at - 14)
    return field(value, 14)


def ft8_symbols(bits, generator):
    message = bits + crc14(bits)
    word = int(message, 2)
    code = message + ''.join(str((word & row).bit_count() & 1) for row in generator)
    data = [GRAY[int(code[at:at + 3], 2)] for at in range(0, 174, 3)]
    return [*COSTAS, *data[:29], *COSTAS, *data[29:], *COSTAS]


def ft8_read(symbols, generator):
    """The bits behind 79 received symbols, or None unless they are exactly one codeword."""
    if not set(symbols) <= set(GRAY):
        return None
    code = ''.join(field(GRAY.index(symbols[at]), 3) for at in FT8_DATA)
    bits = code[:77]
    return bits if ft8_symbols(bits, generator) == list(symbols) else None


def pack(mode, message):
    return {'FT8': ft8_bits, 'WSPR': wspr_bits}[mode.name](message)


def symbols(mode, bits, generator):
    return ft8_symbols(bits, generator) if mode is FT8 else wspr_symbols(bits)


def read(mode, received, generator):
    return ft8_read(received, generator) if mode is FT8 else wspr_read(received)
