# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Component measurements of native queue consumption; never a negotiated session."""
import itertools
from pathlib import Path
from interop_kit import sha256
from interop_sweep import exclusive_json
from shrike.flow import original_prefix


def measure(protocol, out):
    from shrike.paths import imports
    imports()
    if protocol == 'pactor4':
        from shrike.p4 import require_fixture_seam
        require_fixture_seam()
    from hfmodem.shrike.staged_runtime import StagedPactorRuntime
    from hfmodem.shrike import spec
    from hfmodem.shrike.arq import State, ISS
    from throughput_workload import HIGH, CHUNK
    from shrike.contracts import RIG, require_shared_feeder
    require_shared_feeder()
    configs = [('p1', baud, False, turn) for baud,turn in itertools.product((100,200),(False,True))]
    if protocol == 'pactor3':
        configs += [('p3',sl,long,turn) for sl,long,turn in itertools.product(range(1,7),(False,True),(False,True))]
    rows = []
    for mode, level, long, turn in configs:
        for available, escaped in itertools.product((HIGH,65536), (False,True)):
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
            blob = (b'\x1e' if escaped else b'X') * available
            assert a.on_host_data(blob) is True
            before = len(a._outbuf)
            a._start_next_packet(breakin=turn)
            consumed_wire = before - len(a._outbuf)
            consumed = original_prefix(a.payload_ledger.spans, consumed_wire)
            assert s._pending is not None and 0 < consumed <= available
            rows.append(dict(mode=mode, level=level, long=long, turn=turn, escaped=escaped,
                             available=available, consumed_original=consumed, consumed_wire=consumed_wire,
                             rounds_before_return=1, tx_samples=len(s._pending[0].pcm)))
    cache = None
    if protocol == 'pactor4':
        from shrike.p4 import cache_state, component_runtime, inventory
        from hfmodem.shrike.p4turn import Kind
        cache = cache_state()
        readers = [(Kind.BODY, 0), (Kind.NORMAL, 5), (Kind.CHIRP, inventory()['chirp_level'])]
        readers += [(Kind.LONG, sl) for sl in cache['available_speed_levels']
                    if sl in inventory()['long_payloads']]
        for (kind, level), available, escaped in itertools.product(readers, (HIGH, 65536), (False, True)):
            s = component_runtime()
            a, turn = s.ptc.arq, s.p4
            blob = (b'\x1e' if escaped else b'X') * available
            assert a.on_host_data(blob) is True
            if kind == Kind.LONG:
                turn.long_level = level
            turn._first_data = False
            before = len(a._outbuf)
            turn._data(s.sample, kind=kind)
            s._p4_drive()
            consumed_wire = before - len(a._outbuf)
            consumed = original_prefix(a.payload_ledger.spans, consumed_wire)
            assert s._pending is not None and 0 < consumed <= available
            assert turn._next.kind == kind
            if kind == Kind.LONG:
                assert turn._next.level == level
            rows.append(dict(mode='p4-' + kind.value, level=level,
                             long=kind in (Kind.LONG, Kind.CHIRP), turn=kind == Kind.BODY,
                             escaped=escaped, available=available, consumed_original=consumed,
                             consumed_wire=consumed_wire, native_requested=s.native_round_demand,
                             rounds_before_return=1, tx_samples=len(s._pending[0].pcm)))
    for row in rows:
        if row['available'] == HIGH:
            reference = next(r for r in rows if all(r[k] == row[k] for k in ('mode','level','long','turn','escaped')) and r['available'] == 65536)
            if row['consumed_original'] != reference['consumed_original']:
                raise ValueError('shared high watermark shortened a native round')
    maximum = max(r['consumed_original'] for r in rows)
    if cache is not None and cache_state() != cache:
        raise ValueError('P4 cache changed during demand measurement')
    if maximum > HIGH: raise ValueError('host-queue-demand-exceeded')
    path = Path(out)
    exclusive_json(path, dict(schema='hfinterop.pactor-round-demand/1', rows=rows,
                             p4_cache=cache,
                             high=HIGH, chunk=CHUNK, maximum_bytes=maximum,
                             scope='all enabled native packet/turn readers; one outstanding native emission per staged owner'))
    return dict(maximum_bytes=maximum, coverage='all-enabled-native-rounds/1',
                capture=dict(path=str(path.resolve()), sha256=sha256(path)))
