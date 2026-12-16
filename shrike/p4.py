# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native P4 capabilities and explicit component-fixture seams."""
import itertools
import json


def inventory():
    from interop_kit import validate_kestrel_imports
    validate_kestrel_imports()
    from hfmodem.shrike import p4chirp, p4turn
    # The connected transmitter's table excludes decoder-only candidate levels.
    long_payloads = dict(p4turn.LONG_BYTES)
    chirp_level = p4chirp.PATH.level + 1
    if (not long_payloads or any(type(k) is not int or k <= 0 or
                                type(v) is not int or v <= 0
                                for k, v in long_payloads.items())):
        raise ValueError('invalid native P4 connected-level inventory')
    return dict(speed_levels=sorted({chirp_level, *long_payloads}),
                chirp_level=chirp_level, chirp_payload=p4chirp.PATH.crc_bytes - 3,
                long_payloads=long_payloads,
                source='hfmodem.shrike.p4turn.LONG_BYTES and p4chirp.PATH')


def fixture_runtime():
    from hfmodem.shrike.staged_runtime import StagedPactorRuntime
    from shrike.contracts import RIG
    # Constructor refusal is upstream evidence; changing MYLEVEL on a P3 owner
    # would bypass the modem's supported core-session boundary.
    return StagedPactorRuntime(mycall='N0CALL', level=4, **RIG)


def require_fixture_seam():
    return fixture_runtime()


def cache_state():
    """Validate disk entries without generating or trusting an in-process cache."""
    from hfmodem.shrike import p4c2generated as c2, p4longrates
    from interop_kit import sha256
    native = inventory()
    entries = []
    available = set(native['speed_levels'])
    for level in sorted(set(native['long_payloads']) & set(p4longrates.LEVELS)):
        size = p4longrates.geometry(level).systematic
        identity, path = c2._entry(size)
        valid, error, digest = False, None, None
        try:
            digest = sha256(path)
            c2._validate(json.loads(path.read_text()), size, identity)
            valid = True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            error = type(exc).__name__
            available.discard(level)
        entries.append(dict(level=level, size=size, path=str(path.resolve()),
                            identity=identity, sha256=digest, valid=valid, error=error))
    return dict(schema='hfinterop.p4-c2-cache/1', entries=entries,
                declared_speed_levels=native['speed_levels'],
                available_speed_levels=sorted(available),
                status='warm' if all(e['valid'] for e in entries) else 'cold')


def setup_cache_state():
    # Older release constructors remain useful for P1/P3 and report their refusal.
    if capability()['status'] != 'ready':
        return dict(status='p4-staged-unavailable')
    return cache_state()


def component_runtime():
    from hfmodem.shrike.arq import State
    runtime = require_fixture_seam()
    # Component placement is not a negotiated link or throughput observation.
    runtime.ptc.arq.state = State.CONNECTED
    runtime._enter_p4(False)
    return runtime


def waveform_inventory():
    from hfmodem.shrike import p4robusttx, p4turn
    state = cache_state()
    rows = []
    def add(name, maximum=0, **proposal):
        rows.append((name, '_p4', (proposal,), {}, maximum,
                     'data' if maximum else 'control'))
    for word in ('X27', 'V27', 'T27', 'U27', 'Y27', 'Z27', 'W27'):
        add('p4-word-' + word, kind='word', word=word)
    for value, header in itertools.product(range(p4robusttx.BLOCK_SYMBOLS), p4robusttx.HEADER_STEPS):
        add(f'p4-robust-{value}-{header}', kind='short', value=value, header=header)
    for status in (0, 0x20, 0x40, 0x60):
        add(f'p4-body-{status}', 31, kind='body', status=status)
    for header, status in itertools.product(p4robusttx.HEADER_STEPS, (0, 0x40)):
        add(f'p4-short-{header}-{status}', 40, kind='normal', header=header, status=status)
    for repeat, slot, status in itertools.product((False, True), (0, 1), (0x40, 0x60)):
        add(f'p4-chirp-{repeat}-{slot}-{status}', inventory()['chirp_payload'],
            kind='chirp', repeat=repeat, chirp_slot=slot, status=status)
    for level in state['available_speed_levels']:
        if level not in p4turn.LONG_BYTES:
            continue
        for repeat, status in itertools.product((False, True), (0, 0x40, 0x60)):
            add(f'p4-long-{level}-{repeat}-{status}', p4turn.LONG_BYTES[level],
                kind='long', level=level, repeat=repeat, status=status)
    return rows


def render_component(runtime, reference, variant, payload, seed):
    """Compare the staged proposal path with the synchronous native renderer."""
    from hfmodem.shrike import (p4robusttx, p4breakintx, p4chirp,
                                p4shorttx, p4longtx, p4robustlongtx)
    from hfmodem.shrike.p4turn import Kind, Proposal
    from hfmodem.shrike.arq import State
    from hfmodem.shrike.staged_runtime import FS
    runtime.ptc.arq.state = State.CONNECTED
    runtime._enter_p4(False)
    fields = dict(variant, kind=Kind(variant['kind']), payload=payload)
    fields['status'] = fields.get('status', 0) | seed
    p = Proposal(stream_sample=runtime.sample + runtime.settle, **fields)
    runtime.p4._next = p
    runtime._p4_drive()
    if runtime._pending is None:
        raise ValueError('native P4 proposal did not emit')
    if p.kind == Kind.WORD:
        audio = p4robusttx.robust_word(p.word, word_render='stock')
    elif p.kind == Kind.SHORT:
        audio = p4robusttx.robust_short(p.value, p.header, fs=FS)
    elif p.kind == Kind.BODY:
        audio = p4breakintx.changeover_packet(payload, p.status, word_render='stock')
    elif p.kind == Kind.NORMAL:
        audio = p4shorttx.short_packet(payload, p.status, header=p.header)
    elif p.kind == Kind.CHIRP:
        audio = p4chirp.entry_packet(payload, p.status, repeat=p.repeat, rank0_upper=bool(p.chirp_slot))
    elif p.level >= 5:
        audio = p4longtx.long_packet(payload, p.status, repeat=p.repeat, fs=FS, speedlevel=p.level)
    else:
        audio = p4robustlongtx.robust_long(payload, p.status, p.level, repeat=p.repeat, fs=FS)
    return reference._keyed_audio(audio, whole=p.kind == Kind.CHIRP)


def rate_ceiling(variant, maximum):
    from hfmodem.shrike.p4turn import CYCLE, Kind
    # A full payload per native cycle bounds source throughput before escaping,
    # retransmission and turn overhead; controls still need a positive gate value.
    return max(1, 8 * maximum / CYCLE[Kind(variant['kind'])])


def capability():
    try:
        fixture_runtime()
    except (ValueError, RuntimeError) as exc:
        return dict(status='not-applicable', reason_code='p4-staged-unavailable',
                    reason=f'Native PACTOR-4 core-session unavailable: {exc}')
    return dict(status='ready', reason=None)
