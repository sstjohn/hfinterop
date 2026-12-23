# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Original-offset ledger, including Besra's retained-prefix/tail purge."""
from ardop.demand_capture import OriginalBytes, STAGES, original_payload
from ardop.besra_demand_support import FINAL_ENTRIES, ZERO_ENTRIES, reader_lines


def integer(value):
    if type(value) is not int or value < 0:
        raise ValueError('invalid original-byte count')
    return value


class Ledger:
    def __init__(self, origin=0, admitted=0):
        self.admitted = integer(admitted)
        self.ranges = [[integer(origin), admitted-origin]] if admitted > origin else []
        if origin > admitted:
            raise ValueError('invalid original queue origin')

    @property
    def size(self):
        return sum(n for _, n in self.ranges)

    def admit(self, count):
        count = integer(count)
        if count:
            if self.ranges and sum(self.ranges[-1]) == self.admitted:
                self.ranges[-1][1] += count
            else:
                self.ranges.append([self.admitted, count])
            self.admitted += count

    def prefix(self, count):
        count = integer(count)
        if count > self.size:
            raise ValueError('reader outside admitted original bytes')
        result = []
        for start, length in self.ranges:
            take = min(count, length)
            if take:
                result.append([start, take])
            count -= take
        return result

    def remove(self, count, tail=False):
        count = integer(count)
        if count > self.size:
            raise ValueError('retirement outside admitted bytes')
        removed = []
        while count:
            index = -1 if tail else 0
            start, length = self.ranges[index]
            take = min(length, count)
            removed.append([start+length-take if tail else start, take])
            if length == take:
                self.ranges.pop(index)
            else:
                self.ranges[index] = [start if tail else start+take, length-take]
            count -= take
        return sorted(removed)


def trace_intervals(row):
    readers = {f'session.py:{line}' for line in reader_lines().values()}
    capacity, bound = integer(row['native_capacity']), integer(row['queue_bound'])
    ledger = Ledger(row['queue_origin'], row['initial_admitted'])
    if not 0 < bound < capacity or ledger.size != row['available'] or ledger.size > bound:
        raise ValueError('invalid initial native queue')
    meter = OriginalBytes(row['retained_ranges'])
    if any(start < 0 or count < 0 or start+count > ledger.admitted
           for start, count in row['retained_ranges']):
        raise ValueError('retained range outside admitted original bytes')
    events = row['events']
    if not events or any(events[i].get('event') != 'HOST' or not events[i].get('usable') for i in (0, -1)):
        raise ValueError('trace must open and close at usable HOST')
    final = row['case']['entry'] in FINAL_ENTRIES
    if final != (row['case']['window'] == 'final'):
        raise ValueError('completion requires final window')
    totals, controls, txs = [], set(), []
    total = largest = reads = interval_reads = 0
    read_payloads = []
    expected_parts = []
    for index, event in enumerate(events):
        kind = event['event']
        if kind == 'HOST':
            if expected_parts:
                raise ValueError('unfinished native reader')
            if type(event['usable']) is not bool:
                raise ValueError('missing HOST usability')
            added = integer(event['added'])
            if event['usable']:
                if event['native_free'] != capacity-ledger.size or event['native_free'] <= 0:
                    raise ValueError('HOST free space differs')
                if added != (0 if final else bound-ledger.size):
                    raise ValueError('usable HOST did not refill to case bound')
                if index:
                    totals.append(total)
                    if txs and all(t['kind'] == 'control' for t in txs):
                        if interval_reads:
                            raise ValueError('control-only interval contains application reads')
                        controls.update(t['mode'] for t in txs)
                total = interval_reads = 0
                txs = []
            elif added or event['native_free']:
                raise ValueError('admission during unusable HOST')
            ledger.admit(added)
            if event['admitted'] != ledger.admitted or event['queue'] != ledger.size or ledger.size > bound:
                raise ValueError('HOST admission/retirement ledger differs')
            continue
        if event.get('stage') not in STAGES:
            raise ValueError('unaccounted stage in trace')
        if kind in ('retire', 'discard'):
            removed = ledger.remove(event['bytes'], tail=event.get('position') == 'tail')
            if removed != event['ranges'] or event['offset'] != removed[0][0]:
                raise ValueError('retirement original ranges differ')
        elif kind == 'read':
            # One event per contiguous original span, with a shared native call size.
            if not expected_parts:
                expected_parts = ledger.prefix(event['call_bytes'])
                if not expected_parts:
                    raise ValueError('empty native reader')
                largest = max(largest, event['call_bytes'])
                reads += 1
                interval_reads += 1
            if expected_parts.pop(0) != [event['offset'], event['bytes']]:
                raise ValueError('reader outside queue head')
            if event['reader'] not in readers:
                raise ValueError('unknown Besra reader')
            payload = bytes.fromhex(event['payload_hex'])
            if payload != original_payload(event['offset'], event['bytes'], row['case']['pattern']):
                raise ValueError('payload/offset mismatch')
            fresh = meter.read(event['offset'], event['bytes'])
            if event['fresh_bytes'] != fresh or event.get('triggered') is not True:
                raise ValueError('retransmission counted as fresh bytes')
            total += fresh
            read_payloads.append(event)
        elif kind == 'TX':
            if event['kind'] not in ('data', 'control'):
                raise ValueError('unclassified native TX')
            txs.append(event)
        elif kind == 'rx-frame':
            if type(event.get('decoded')) is not bool:
                raise ValueError('missing native RX outcome')
        else:
            raise ValueError('unaccounted event in trace')
    maximum = max(totals, default=0)
    if row['consumed_original'] != maximum or row['triggered_consumed'] != maximum:
        raise ValueError('native interval maximum differs')
    if row['reads'] != reads or row['native_host_free'] != capacity-ledger.size:
        raise ValueError('native final ledger differs')
    if row.get('final_ranges') != ledger.ranges:
        raise ValueError('native final original ranges differ')
    if final:
        wanted = 'IDLE' if row['case']['entry'] == 'completion' else 'DISC'
        if (ledger.size or reads or row['available'] != bound or row['final_state'] != wanted or
                row['retained_ranges'] != [[row['queue_origin'], bound]] or
                any(e.get('added', 0) for e in events)):
            raise ValueError('final completion did not drain retained frame')
    zero = row['case']['entry'] in ZERO_ENTRIES
    # A completed entry includes the NAK repeat timer; quiet HOSTs are not silence.
    if bool(reads) == zero:
        raise ValueError('entry reader coverage differs')
    if any(e['mode'] != row['case']['mode'] for e in read_payloads):
        raise ValueError('reader actual mode differs')
    return dict(maximum=maximum, largest_read=largest, totals=totals, controls=controls)
