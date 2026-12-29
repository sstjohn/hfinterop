# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Component measurements of native queue consumption; never a negotiated session.

The capture header lists the reader levels the native tables enable; each level is read at
both host bounds, with plain and escaped bytes, and a second pass must capture the same bytes."""
import itertools
from pathlib import Path
import shutil
from interop_sweep import digest
from shrike.flow import original_prefix
from throughput_demand import BOUNDS, COVERAGE, REFERENCE, check, produced, read_capture, write_capture
from throughput_workload import HIGH

KIT = 'shrike'
KEY = ('mode', 'level', 'long', 'turn', 'available', 'escaped')
# Packet readers run at both values of the native cycle-length and break-in flags; a PACTOR-1
# link has no long cycle.
PACKET = {'p1': ((False,), (False, True)), 'p3': ((False, True), (False, True))}


def p4_variant(mode):
    """(long, turn) for a P4 reader: long by its native cycle length; turn only labels the BODY reader."""
    from hfmodem.shrike.p4turn import CYCLE, Kind
    kind = Kind(mode.removeprefix('p4-'))
    return CYCLE[kind] > CYCLE[Kind.BODY], kind == Kind.BODY


def implementation(source_build):
    return dict(commit=source_build['verified_commit'], source_build_sha256=digest(source_build))


def levels(protocol, cache):
    """Reader levels, from the native tables of the selected checkout."""
    from hfmodem.shrike import pactor1, placement
    found = dict(p1=sorted(pactor1.DATA_FIELD))
    if protocol == 'pactor3':
        found['p3'] = sorted(placement.SPEED_PATHS)
    if protocol == 'pactor4':
        from hfmodem.shrike.p4turn import DATA_KINDS
        from shrike.p4 import inventory
        from shrike.p4 import component_runtime
        native = inventory()
        # A BODY packet carries no speed level; 0 labels it.
        readers = {'p4-body': [0], 'p4-normal': [component_runtime().p4.normal_level], 'p4-chirp': [native['chirp_level']],
                   'p4-long': [sl for sl in cache['available_speed_levels'] if sl in native['long_payloads']]}
        if {'p4-' + kind.value for kind in DATA_KINDS} != set(readers):
            raise ValueError('native P4 data kinds differ from the measured readers')
        found.update(readers)
    return found


def variants(levels):
    """Each reader's (long, turn) variants, recorded in the capture header so validation needs no checkout."""
    return {mode: [list(v) for v in itertools.product(*PACKET[mode])] if mode in PACKET else [list(p4_variant(mode))]
            for mode in sorted(levels)}


def configs(levels, variants):
    """(mode, level, long, turn) for every reader configuration the header enables."""
    out = []
    for mode, values in sorted(levels.items()):
        if mode not in PACKET and not mode.startswith('p4-'):
            raise ValueError(f'unknown native reader {mode}')
        found = variants[mode]
        if mode in PACKET and found != [list(v) for v in itertools.product(*PACKET[mode])]:
            raise ValueError('packet reader variants differ')
        if mode not in PACKET and len(found) != 1:
            raise ValueError('a P4 reader has one native kind')
        for level in values:
            if type(level) is not int:
                raise ValueError('invalid native reader level')
            out.extend((mode, level, long, turn) for long, turn in found)
    return out


def run(protocol, levels, variants):
    """One pass over every reader configuration at both bounds."""
    from hfmodem.shrike.staged_runtime import StagedPactorRuntime
    from hfmodem.shrike import spec
    from hfmodem.shrike.arq import State, ISS
    from shrike.contracts import RIG
    rows = []
    for (mode, level, long, turn), available, escaped in itertools.product(configs(levels, variants), BOUNDS, (False, True)):
        blob = (b'\x1e' if escaped else b'X') * available
        if mode in PACKET:
            s = StagedPactorRuntime(mycall='N0CALL', level=int(protocol[-1]), **RIG)
            a = s.ptc.arq
            # Explicit component fixture: reach each native queue-reader mode.
            # These assignments are never used in PCM sessions or throughput.
            s.ptc.protocol = spec.Protocol.PACTOR1 if mode == 'p1' else spec.Protocol.PACTOR3
            if mode == 'p1':
                s.ptc.p1_baud = level
                s.ptc._p1_field(level)
            else: a._sl = level
            a._cycle_long = long
            a.state, a.role = State.CONNECTED, ISS
            a.entry_pending = False
            assert a.on_host_data(blob) is True
            before = len(a._outbuf)
            a._start_next_packet(breakin=turn)
            extra = {}
        else:
            from shrike.p4 import component_runtime
            from hfmodem.shrike.p4turn import Kind
            kind = Kind(mode.removeprefix('p4-'))
            s = component_runtime()
            a, p4 = s.ptc.arq, s.p4
            assert a.on_host_data(blob) is True
            if kind == Kind.LONG:
                p4.long_level = level
            p4._first_data = False
            before = len(a._outbuf)
            p4._data(s.sample, kind=kind)
            s._p4_drive()
            assert p4._next.kind == kind
            if kind == Kind.LONG:
                assert p4._next.level == level
            extra = dict(native_requested=s.native_round_demand)
        consumed_wire = before - len(a._outbuf)
        consumed = original_prefix(a.payload_ledger.spans, consumed_wire)
        assert s._pending is not None and 0 < consumed <= available
        rows.append(dict(mode=mode, level=level, long=long, turn=turn, escaped=escaped,
                         available=available, consumed_original=consumed, consumed_wire=consumed_wire,
                         rounds_before_return=1, tx_samples=len(s._pending[0].pcm), **extra))
    return rows


def assess(header, rows):
    """The rows' maximum, and their errors against the header's native reader levels."""
    errors = []
    expected = {(*config, available, escaped) for config in configs(header['levels'], header['variants'])
                for available in BOUNDS for escaped in (False, True)}
    keys = [tuple(row[k] for k in KEY) for row in rows]
    if len(keys) != len(set(keys)) or set(keys) != expected:
        errors.append('native reader rounds differ from the native reader levels')
    if any(type(row['consumed_original']) is not int or not 0 < row['consumed_original'] <= row['available']
           for row in rows):
        errors.append('invalid native reader accounting')
    indexed = dict(zip(keys, rows))
    for key, row in indexed.items():
        reference = indexed.get(key[:4] + (REFERENCE,) + key[5:])
        if key[4] == HIGH and (reference is None or reference['consumed_original'] != row['consumed_original']):
            errors.append('host-queue-round-shortened')
    maximum = max((row['consumed_original'] for row in rows), default=None)
    if (maximum or 0) > HIGH:
        errors.append('host-queue-demand-exceeded')
    return maximum, errors


def reader(mode_id):
    """The reader configuration fields an enabled TX data mode's rounds are read under; None if malformed."""
    parts = mode_id.rsplit('-shift-', 1)[0].split('-')
    try:
        if parts[0] == 'p1':
            return dict(mode='p1', level=int(parts[1]), turn=parts[2] == 'True')
        if parts[:2] == ['p3', 'changeover']:
            return dict(mode='p3', level=1, turn=True)
        if parts[0] == 'p3':
            return dict(mode='p3', level=int(parts[1]), long=parts[2] == 'True', turn=False)
        if parts[1] == 'long':
            return dict(mode='p4-long', level=int(parts[2]))
        return dict(mode='p4-' + {'short': 'normal'}.get(parts[1], parts[1]))
    except (IndexError, ValueError):
        return None


def uncovered(modes, rows):
    measured = [{k: row[k] for k in KEY} for row in rows]
    def found(fields):
        return fields is not None and any(all(m[k] == v for k, v in fields.items()) for m in measured)
    return [mode['id'] for mode in modes or () if mode['kind'] == 'data' and not found(reader(mode['id']))]


def validate(evidence, descriptor=None, setting=None, modes=None, protocol=None):
    def measured(header, rows):
        maximum, errors = assess(header, rows)
        if protocol is not None and header['protocol'] != protocol:
            errors.append('native round demand capture names another protocol than the cell')
        return maximum, errors
    return check(evidence, KIT, descriptor, lambda d: implementation(d['source_receipt']), measured,
                 lambda header, rows: uncovered(modes, rows))


def measure(protocol, out, source_build):
    """Capture and replay every enabled reader into the new directory `out`; the evidence."""
    from shrike.paths import imports
    imports()
    if protocol == 'pactor4':
        from shrike.p4 import require_fixture_seam
        require_fixture_seam()
    from shrike.contracts import require_shared_feeder
    require_shared_feeder()
    cache = None
    if protocol == 'pactor4':
        from shrike.p4 import cache_state
        cache = cache_state()
    found = levels(protocol, cache)
    header = dict(kit=KIT, protocol=protocol, implementation=implementation(source_build),
                  levels=found, variants=variants(found), p4_cache=cache)
    out = Path(out)
    out.mkdir(parents=True)
    try:
        for name in ('capture', 'replay'):
            write_capture(out/f'{name}.jsonl', header, run(protocol, header['levels'], header['variants']))
        if cache is not None and cache_state() != cache:
            raise ValueError('P4 cache changed during demand measurement')
        maximum, errors = assess(*read_capture(out/'capture.jsonl'))
        result = produced(KIT, out/'capture.jsonl', out/'replay.jsonl', maximum, 'incomplete' if errors else COVERAGE)
        errors = validate(result)
        if errors:
            raise ValueError('; '.join(errors))
    except BaseException:
        shutil.rmtree(out)
        raise
    return result
