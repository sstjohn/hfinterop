# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Aether native round demand: the fixture's session inventory from the engine, then every round."""
from throughput_demand import check
from throughput_workload import HIGH

KIT = 'aether'
KEY = ('bw', 'fast', 'mode', 'count', 'retry', 'policy')


def expected(inventory):
    """Every round the engine's own sessions allow: each rung, frame count, retransmission and control room."""
    return {(s['bw'], s['fast'], mode, count, retry, policy) for s in inventory['sessions']
            for mode in range(s['rungs']) for count in range(1, s['max_data']+1)
            for retry in range(len(inventory['rv_sequence'])) for policy in range(inventory['policies'])}


def assess(header, rows):
    """The rows' maximum, and their errors against the native session inventory."""
    keys = [tuple(r[k] for k in KEY) for r in rows]
    errors = []
    if len(keys) != len(set(keys)) or set(keys) != expected(header['inventory']):
        errors.append('incomplete Aether native round inventory')
    # A retransmission round sends frames but reads no new host bytes.
    if any(type(r['bounded']) is not int or type(r['reference']) is not int or min(r['bounded'], r['reference']) < 0
           or not r['reference_frames'] for r in rows):
        errors.append('invalid native round accounting')
    if any(r['bounded'] != r['reference'] or r['bounded_frames'] != r['reference_frames'] for r in rows):
        errors.append('host-queue-round-shortened')
    maximum = max((r['reference'] for r in rows), default=None)
    if (maximum or 0) > HIGH:
        errors.append('host-queue-demand-exceeded')
    return maximum, errors


def reader(mode_id):
    """The round an enabled TX data mode's bytes are read in: BW-RUNG-RV-COUNT-CONTROL.

    A round's control room policy is the control frame ahead of its data."""
    fields = mode_id.split('-')
    if len(fields) == 5 and all(f.isdigit() for f in fields):
        bw, mode, rv, count, control = map(int, fields)
        return bw, mode, count, rv, control
    return None


def uncovered(modes, inventory, rows):
    """Data modes no row reads; the n-th retransmission goes at the n-th version of the native sequence."""
    sequence = inventory['rv_sequence']
    # A retry outside the sequence names no redundancy version, so its round covers no mode.
    found = {(r['bw'], r['mode'], r['count'], sequence[r['retry']], r['policy']) for r in rows
             if type(r['retry']) is int and 0 <= r['retry'] < len(sequence)}
    # A call's try carries its connect body, never host bytes.
    return [m['id'] for m in modes or () if m['kind'] == 'data' and m['id'].split('-')[1:2] != ['connect']
            and reader(m['id']) not in found]


def validate(evidence, descriptor=None, setting=None, modes=None, protocol=None):
    return check(evidence, KIT, descriptor, lambda d: d['source_receipt']['binding'], assess,
                 lambda header, rows: uncovered(modes, header['inventory'], rows))
