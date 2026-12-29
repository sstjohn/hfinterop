# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Ion native round demand: the probe's ladder and stream-option inventory, then every round."""
from throughput_demand import check
from throughput_workload import HIGH

KIT = 'ion'


def parse(raw):
    """Native probe output as (inventory, rows); the first line counts the native ladder and options."""
    lines = raw.decode().splitlines()
    head = lines[0].split() if lines else []
    if len(head) != 3 or head[0] != 'INVENTORY':
        raise ValueError('Ion native demand output lacks its inventory')
    rows = []
    for line in lines[1:]:
        fields = line.split();numbers = list(map(int, fields[1:]))
        if fields[0] == 'ARQ' and len(numbers) == 7:
            level, long, cue, bounded, reference, n, m = numbers
            rows.append(dict(kind='ARQ', level=level, long=bool(long), cue=bool(cue), bounded=bounded,
                             reference=reference, bounded_frames=n, reference_frames=m))
        elif fields[0] == 'STREAM' and len(numbers) == 4:
            opt, clean, bounded, reference = numbers
            rows.append(dict(kind='STREAM', option=opt, clean=bool(clean), bounded=bounded, reference=reference))
        else:raise ValueError('unexpected native demand output')
    return dict(levels=int(head[1]), options=int(head[2])), rows


def assess(header, rows):
    """The rows' maximum, and their errors against the native inventory."""
    inventory = header['inventory']
    arq = [(r['level'], r['long'], r['cue']) for r in rows if r['kind'] == 'ARQ']
    streams = [(r['option'], r['clean']) for r in rows if r['kind'] == 'STREAM']
    errors = []
    if (len(arq) != len(set(arq)) or len(streams) != len(set(streams)) or len(arq)+len(streams) != len(rows) or
            set(arq) != {(l, a, b) for l in range(inventory['levels']) for a in (False, True) for b in (False, True)} or
            set(streams) != {(o, c) for o in range(inventory['options']) for c in (False, True)}):
        errors.append('incomplete Ion native round inventory')
    if any(type(r['bounded']) is not int or type(r['reference']) is not int or min(r['bounded'], r['reference']) <= 0
           for r in rows):
        errors.append('invalid native round accounting')
    if any(r['bounded'] != r['reference'] or r.get('bounded_frames') != r.get('reference_frames') for r in rows):
        errors.append('host-queue-round-shortened')
    maximum = max((r['reference'] for r in rows), default=None)
    if (maximum or 0) > HIGH:
        errors.append('host-queue-demand-exceeded')
    return maximum, errors


def reader(mode_id):
    """The round an enabled TX data mode's bytes are read in: arq-LEVEL-LONG-CUE-… or stream-OPTION."""
    kind, *fields = mode_id.split('-')
    if kind == 'arq' and len(fields) == 6 and fields[0].isdigit():
        return 'arq', int(fields[0]), fields[1] == '1', fields[2] == '1'
    if kind == 'stream' and len(fields) == 1 and fields[0].isdigit():
        return 'stream', int(fields[0])
    return None


def uncovered(modes, rows):
    found = {('arq', r['level'], r['long'], r['cue']) if r['kind'] == 'ARQ' else ('stream', r['option']) for r in rows}
    return [m['id'] for m in modes or () if m['kind'] == 'data' and reader(m['id']) not in found]


def validate(evidence, descriptor=None, setting=None, modes=None, protocol=None):
    return check(evidence, KIT, descriptor, lambda d: d['source_receipt']['binding'], assess,
                 lambda header, rows: uncovered(modes, rows))
