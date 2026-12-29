# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Data2G native round demand: the probe's mode and size-hint inventory, then every round."""
from throughput_demand import check
from throughput_workload import HIGH

KIT = 'data2g'


def parse(raw):
    """Probe output as (inventory, rows); the first line is the native size hints and each capability's name and modes."""
    lines = raw.decode().splitlines()
    head = lines[0].split(' ') if lines else []
    if len(head) < 2 or head[0] != 'INVENTORY':
        raise ValueError('Data2G native demand output lacks its inventory')
    modes, bandwidths = {}, []
    for field in head[2:]:
        cap, rest = field.split('=', 1)
        bandwidth, names = rest.split(':', 1)
        if cap != str(len(bandwidths)):
            raise ValueError('Data2G native capabilities out of order')
        bandwidths.append(bandwidth)
        modes[cap] = names.split(',') if names else []
    rows = []
    for line in lines[1:]:
        cap, mode, hint, dup, a, b, n, m, cycles = line.split('\t')
        rows.append(dict(cap=int(cap), mode=mode, hint=int(hint), duplicate=bool(int(dup)), bounded=int(a),
                         reference=int(b), bounded_slots=int(n), reference_slots=int(m), rv_cycle=int(cycles)))
    return dict(hints=int(head[1]), bandwidths=bandwidths, modes=modes), rows


def assess(header, rows):
    """The rows' maximum, and their errors against the native inventory."""
    inventory = header['inventory']
    keys = [(r['cap'], r['mode'], r['hint'], r['duplicate']) for r in rows]
    errors = []
    if (len(keys) != len(set(keys)) or set(inventory['modes']) != {str(c) for c in range(len(inventory['bandwidths']))} or
            set(keys) != {(int(cap), mode, hint, dup) for cap, names in inventory['modes'].items() for mode in names
                          for hint in range(inventory['hints']) for dup in (False, True)}):
        errors.append('incomplete Data2G native round inventory')
    if any(min(r['bounded'], r['reference']) < 0 or r['rv_cycle'] < 1 for r in rows):
        errors.append('invalid native round accounting')
    if any(r['bounded'] != r['reference'] or r['bounded_slots'] != r['reference_slots'] for r in rows):
        errors.append('host-queue-round-shortened')
    maximum = max((r['reference'] for r in rows), default=None)
    if (maximum or 0) > HIGH:
        errors.append('host-queue-demand-exceeded')
    return maximum, errors


def reader(mode_id):
    """The round a TX data mode's bytes are read in: MODE/HINT/DUP/CONTROL/RV/PREFIX."""
    fields = mode_id.rsplit('/', 5)
    if len(fields) != 6 or fields[3] != '0' or not fields[1].isdigit():
        return None
    return fields[0], int(fields[1]), fields[2] == '1'


def uncovered(modes, setting, inventory, rows):
    names = inventory['bandwidths']
    cap = names.index(str(setting)) if str(setting) in names else None
    found = {(r['mode'], r['hint'], r['duplicate']) for r in rows if r['cap'] == cap}
    return [m['id'] for m in modes or () if m['kind'] == 'data' and reader(m['id']) not in found]


def validate(evidence, descriptor=None, setting=None, modes=None, protocol=None):
    return check(evidence, KIT, descriptor, lambda d: d['source_receipt']['binding'], assess,
                 lambda header, rows: uncovered(modes, setting, header['inventory'], rows))
