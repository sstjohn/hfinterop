# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""M0LTE combined-barrier ordering, followed by the common original-byte ledger."""
PHASES = {'TX-COMPLETE': 0, 'RX': 1, 'HOST': 2, 'TIMERS': 3, 'POLL': 4}
from ardop.m0lte_capacity import CAPACITY, declaration


def trace_intervals(row):
    from ardop.demand_capture import trace_intervals as common
    capacity = declaration()
    current = (row.get('native_capacity') == capacity['native_capacity']
               and row.get('bench_capacity') == CAPACITY
               and row.get('capacity_enforced_by') == capacity['enforced_by'])
    # Historical captures retain their original numeric label and immutable hashes.
    legacy = row.get('native_capacity') == CAPACITY and 'bench_capacity' not in row
    if not (current or legacy) or not 0 < row['queue_bound'] < CAPACITY:
        raise ValueError('M0LTE native capacity/reference differs')
    previous = None
    hosts = set()
    host_seen = False
    for event in row['events']:
        barrier, at, stage = event.get('barrier'), event.get('at'), event.get('stage')
        if type(barrier) is not int or barrier < 0 or type(at) is not int or at < 0 or stage not in PHASES:
            raise ValueError('missing combined barrier position')
        if previous:
            b, t, phase = previous
            if barrier < b or (barrier == b and (at != t or PHASES[stage] < phase)):
                raise ValueError('combined barrier stages are out of order')
            if barrier != b:
                if barrier != b+1 or b not in hosts or not 0 < at-t <= 480 or (at-t) % 4:
                    raise ValueError('missing HOST or invalid combined barrier step')
                host_seen = False
        if event['event'] == 'HOST':
            if stage != 'HOST' or barrier in hosts:
                raise ValueError('duplicate/misplaced HOST marker')
            hosts.add(barrier)
            host_seen = True
        elif stage == 'HOST' and not host_seen:
            raise ValueError('HOST action precedes its marker')
        previous = (barrier, at, PHASES[stage])
    if not previous or previous[0] not in hosts:
        raise ValueError('missing closing HOST')
    # POLL is a distinct recorded phase, mapped only for the older common ledger.
    plain = dict(row, kit='m0lte-ledger', native_capacity=CAPACITY, events=[dict(e, stage='TIMERS') if e['stage']=='POLL' else e
                                               for e in row['events']])
    result = common(plain)
    retired = sum(e['bytes'] for e in row['events'] if e['event'] in ('retire', 'discard'))
    admitted = row['initial_admitted']+sum(e['added'] for e in row['events'] if e['event']=='HOST')
    if (row['final_origin'] != row['queue_origin']+retired or row['final_admitted'] != admitted or
            row['final_queue'] != admitted-row['final_origin']):
        raise ValueError('M0LTE final queue ledger differs')
    if row['reads'] != sum(e['event']=='read' for e in row['events']):
        raise ValueError('M0LTE native reader count differs')
    return result
