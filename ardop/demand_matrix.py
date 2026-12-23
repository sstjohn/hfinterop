# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Declared entry coverage, independent of the rows returned by a fixture."""
from throughput_workload import HIGH

LEGACY_STATES = ('fresh', 'retry', 'downshift', 'ack', 'turn', 'completion')
ZERO_ENTRIES = ('retry-timer', 'retry-nak', 'completion', 'break')


def declaration(kit, modes, reference=65536):
    if kit not in ('ardopcf', 'ardopb', 'besra', 'm0lte'):
        raise ValueError('unknown demand matrix kit')
    if kit == 'm0lte':
        from ardop.m0lte_demand_support import declaration as m0lte_declaration
        return m0lte_declaration(modes, reference)
    if kit == 'besra':
        from ardop.besra_demand_support import declaration as besra_declaration
        return besra_declaration(modes, reference)
    if kit != 'ardopcf':
        # These kits retain their conservative, explicitly incomplete targets.
        return dict(cases=[dict(mode=m['id'], state=s, pattern=p, window=w)
                          for m in modes if m['kind'] == 'data'
                          for s in LEGACY_STATES for p in (0, 1)
                          for w in ('partial', 'full')], unreachable=[])
    data = [m for m in modes if m['kind'] == 'data']
    ladder = sorted({m['rung'] for m in data})
    if ladder != list(range(len(ladder))) or len(data) != 2*len(ladder):
        raise ValueError('ardopcf matrix requires both parities of every native rung')
    by_rung = {(m['rung'], m['native_type'] & 1): m for m in data}
    if set(by_rung) != {(r, p) for r in ladder for p in (0, 1)}:
        raise ValueError('ardopcf matrix requires both parities of every native rung')
    sizes = {mode['id']: mode['setup_frame_bytes'] for mode in data}
    cases, unreachable = [], []
    entries = ('connect-ack', 'connect-break', 'ack', 'ack-up', 'ack-down',
               'nak-up', 'nak-down', 'idle-resume', 'turn', 'turn-init',
               'idle-id', 'retry-timer', 'retry-nak', 'completion', 'break')
    for m in data:
        rung, parity = m['rung'], m['native_type'] & 1
        for entry in entries:
            windows = (('final', sizes[m['id']]),) if entry == 'completion' else (
                ('HIGH', HIGH), ('reference', reference), ('partial', 'retained+1'))
            for window, bound in windows:
                prior = rung + (1 if entry.endswith('-down') else -1 if entry.endswith('-up') else 0)
                reason = citation = None
                if entry.startswith('connect-') and (rung != len(ladder)//2 or parity):
                    reason, citation = 'connect starts on the initial rung, even parity', 'ARQ.c:987-994,2024'
                elif entry == 'turn-init' and rung != len(ladder)//2:
                    reason, citation = 'uninitialized turn selects the initial rung', 'SoundInput.c:1080-1089; ARQ.c:987-994'
                elif prior < 0:
                    reason, citation = 'upshift into rung zero has no predecessor', 'ARQ.c:751-775'
                elif prior >= len(ladder):
                    reason, citation = 'downshift into the top rung has no predecessor', 'ARQ.c:737-748'
                elif entry == 'ack-up' and window == 'partial':
                    reason, citation = 'ACK leaves one byte, suppressing upshift at FrameSize check', 'ARQ.c:758-762,2135-2140'
                case = dict(entry=entry, mode=m['id'], parity=parity,
                            from_mode=(by_rung[(prior, parity ^ int(entry.startswith('ack')))]['id']
                                       if 0 <= prior < len(ladder) and
                                       (entry.startswith(('ack', 'nak')) or entry in ZERO_ENTRIES) else None),
                            window=window, bound=bound)
                if window == 'partial':
                    retained_mode = case['from_mode']
                    case['bound'] = sizes[retained_mode]+1 if retained_mode else 1
                for pattern in (0, 1):
                    item = dict(case, pattern=pattern)
                    if reason:
                        unreachable.append(dict(case=item, reason=reason, source='src/common/'+citation))
                    else:
                        cases.append(item)
    unreachable.append(dict(entry='turn-long-control', reason='DataACK is always short; shortcut jumps past AcquireFrame',
                            source='src/common/SoundInput.c:341-349,1048-1105,1273-1291'))
    return dict(cases=cases, unreachable=unreachable)
