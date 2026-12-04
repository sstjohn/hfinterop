# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run the pinned peer over only the operator's inputs and save its tables."""
import importlib.metadata
import json
from pathlib import Path
import sys

SEARCH_ASSUMPTION = 'restricted 65,536-state search'


def learn(peer, samples, say):
    """Retain candidates before the pinned function returns and discards them.

    Trace only this Python frame's return.
    Do not trace lines or change implementation source.
    Kit setup checks the pin and adapter hashes.
    Unexpected evidence causes failure.
    A selected state alone cannot validate recovery."""
    captured = {}

    def trace(frame, event, value):
        if frame.f_code is not peer.learn_seeds.__code__:
            return None
        frame.f_trace_lines = False
        if event == 'return' and value is not None:
            captured.update(answers=frame.f_locals.get('answers'),
                            level=frame.f_locals.get('number'))
        return trace

    previous = sys.gettrace()
    try:
        sys.settrace(trace)
        states = peer.learn_seeds(samples, say)
    finally:
        sys.settrace(previous)
    evidence = dict(states=states, candidates=[], level=captured.get('level'),
                    assumes=SEARCH_ASSUMPTION,
                    search=dict(table_states=65536, table_state_class='reset-low-byte', full_scan=False))
    if states is None:
        return evidence
    answers = sorted(captured.get('answers') or [], reverse=True)
    if not answers or answers[0][0] < 2 or evidence['level'] not in (1, 2, 3):
        raise RuntimeError('vara-by-ear candidate evidence unavailable or invalid')
    if len(answers) == 1 or answers[0][0] > answers[1][0]:
        candidates = {tuple(answers[0][2:])}
    else:
        candidates = {tuple(a[2:]) for a in answers if a[:2] == answers[0][:2]}
    if tuple(states) not in candidates or len({s[1] for s in candidates}) != 1:
        raise RuntimeError('vara-by-ear candidate evidence inconsistent with selected states')
    evidence['candidates'] = [list(pair) for pair in sorted(candidates)]
    return evidence


def resolved_arrays(peer, evidence, bandwidths):
    """Export a table only when all surviving candidates give the same array."""
    import numpy as np
    candidates = evidence['candidates']
    if not candidates:
        return {}, {}
    out = arrays(peer, *candidates[0], bandwidths)
    unresolved = {}
    for candidate in candidates[1:]:
        alternative = arrays(peer, *candidate, bandwidths)
        for name in list(out):
            if name not in alternative or not np.array_equal(out[name], alternative[name]):
                unresolved[name] = (f'ambiguous: {len(candidates)} candidates remain at '
                                    f'level {evidence["level"]}; candidate tables differ')
                del out[name]
    return out, unresolved


def arrays(peer, table_state, white_state, bandwidths):
    out = {}
    for bw in bandwidths:
        for number, level in peer.build_levels(peer.LADDER[bw], table_state, bw).items():
            prefix = f'{bw}/r{number - 1:02d}/'
            out[prefix + 'channel'] = level.channel
            out[prefix + 'turbo'] = level.turbo
            if level.kind == 'fsk':
                out[prefix + 'hops'] = level.hops
                out[prefix + 'pilot_indices'] = level.pilot_at
                out[prefix + 'pilot_values'] = level.pilot_value
            else:
                out[prefix + 'markers'] = level.markers
    out['whitener'] = peer.whitening(31376, white_state)
    out['psk_phasors'] = peer.psk_phasors(white_state)
    out['ofdm_phasors'] = peer.ofdm_phasors(white_state)
    return out


def main():
    source, manifest, destination = map(Path, sys.argv[1:])
    sys.path.insert(0, str(source))
    inputs = json.loads(manifest.read_text())
    for requirement in inputs['peer_requirements']:
        name, version = requirement.split('==')
        if importlib.metadata.version(name) != version:
            raise RuntimeError(f'vara-by-ear dependency changed: {name}; rerun kit setup')
    import numpy as np
    import vara_turbo_decode as peer
    # No decoder main(): it would consult an upstream lesson recording/cache.
    pieces = []
    for row in inputs['recordings']:
        pieces.extend((peer.read_wav(row['path']), np.zeros(48000, np.float32)))
    evidence = learn(peer, np.concatenate(pieces), lambda s: print(s, flush=True))
    values, evidence['unresolved'] = resolved_arrays(peer, evidence, inputs['bandwidths'])
    evidence['assumptions'] = dict.fromkeys(values, evidence['assumes'])
    evidence['packages'] = {n: importlib.metadata.version(n) for n in
                           ('numpy', 'scipy', 'numba', 'llvmlite', 'soundfile', 'cffi', 'pycparser')}
    (destination / 'recovery.json').write_text(json.dumps(evidence, indent=2) + '\n')
    np.savez(destination / 'tables.npz', **values)


if __name__ == '__main__':
    main()
