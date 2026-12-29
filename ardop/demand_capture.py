# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Original-byte accounting and fail-closed component capture validation."""
import json
from pathlib import Path

from interop_kit import sha256
from interop_sweep import digest
from throughput_demand import DIFFERS, review_refusal
from throughput_workload import HIGH
from ardop.demand_matrix import LEGACY_STATES as STATES, ZERO_ENTRIES, declaration

SCHEMA = 'hfinterop.ardop-round-capture/2'
COVERAGE = 'all-enabled-native-rounds/1'
STAGES = ('COMPLETE', 'TX-COMPLETE', 'RX', 'HOST', 'TIMERS')


def identity(descriptor, setting, kit):
    from throughput_admission import binding
    return dict(binding=binding(descriptor, setting, []), protocol='ardop1', kit=kit,
                probe_files=probe_identity())


def probe_identity():
    from ardop.sources import HERE, adapter_files, demand_probe
    return {p.relative_to(HERE).as_posix(): sha256(p) for p in adapter_files() if demand_probe(p)}


class OriginalBytes:
    """Union of original application offsets, including previously framed bytes."""
    def __init__(self, retained=()):
        self.spans = []
        for start, length in retained:
            self.read(start, length)

    def read(self, start, length):
        if type(start) is not int or type(length) is not int or min(start, length) < 0:
            raise ValueError('invalid original-byte range')
        old = sum(b-a for a, b in self.spans)
        spans = sorted([*self.spans, (start, start+length)])
        merged = []
        for a, b in spans:
            if a == b:
                continue
            if merged and a <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
            else:
                merged.append((a, b))
        self.spans = merged
        return sum(b-a for a, b in merged)-old


def legacy_interval(row):
    available = row['available']
    if type(available) is not int or available <= 0:
        raise ValueError('invalid available queue')
    retired = row['queue_origin']
    if type(retired) is not int or retired < 0:
        raise ValueError('invalid queue origin')
    retained = row['retained_ranges']
    if any(type(start) is not int or type(length) is not int or
           min(start, length) < 0 or start+length > retired+available for start, length in retained):
        raise ValueError('retained range outside admitted original bytes')
    meter = OriginalBytes(retained)
    total = 0
    reads = []
    events = row['events']
    if not events or events[-1] != dict(event='HOST', usable=True):
        raise ValueError('interval does not end at usable HOST')
    if type(row.get('native_host_free')) is not int or row['native_host_free'] <= 0:
        raise ValueError('HOST cannot admit original bytes at interval end')
    for event in events[:-1]:
        if event['event'] == 'yield':
            if event.get('usable') is not False:
                raise ValueError('interval crossed a usable HOST opportunity')
            continue
        if event['event'] != 'read' or event.get('stage') not in STAGES:
            raise ValueError('unaccounted event in HOST interval')
        if not isinstance(event.get('reader'), str) or not event['reader']:
            raise ValueError('missing native reader')
        start, count = event['offset'], event['bytes']
        if type(start) is not int or type(count) is not int or count < 0:
            raise ValueError('invalid native reader count')
        if start < retired or start+count > retired+available:
            raise ValueError('reader outside admitted original bytes')
        fresh = meter.read(start, count)
        if type(event.get('fresh_bytes')) is not int or event['fresh_bytes'] != fresh:
            raise ValueError('retransmission or retirement counted as fresh bytes')
        reads.append(count)
        total += fresh
    if type(row.get('consumed_original')) is not int or row['consumed_original'] != total:
        raise ValueError('native interval total differs')
    return total, max(reads, default=0)


def cases(kit, modes, reference=65536):
    return declaration(kit, modes, reference)['cases']


def original_payload(offset, count, pattern):
    mask = (1 << 64)-1
    out = bytearray()
    for i in range(offset, offset+count):
        z = (i + 0x9e3779b97f4a7c15*(pattern+1)) & mask
        z = ((z ^ (z >> 30))*0xbf58476d1ce4e5b9) & mask
        z = ((z ^ (z >> 27))*0x94d049bb133111eb) & mask
        out.append((z ^ (z >> 31)) & 255)
    return bytes(out)


def trace_intervals(row):
    if row.get('kit') == 'm0lte':
        from ardop.m0lte_demand_trace import trace_intervals as m0lte_trace
        return m0lte_trace(row)
    if row.get('kit') == 'besra':
        from ardop.besra_demand_trace import trace_intervals as besra_trace
        return besra_trace(row)
    def integer(value):
        if type(value) is not int or value < 0:
            raise ValueError('invalid original-byte count')
        return value

    capacity = integer(row['native_capacity'])
    bound = integer(row['queue_bound'])
    origin = integer(row['queue_origin'])
    admitted = integer(row['initial_admitted'])
    available = integer(row['available'])
    final = row['case'].get('window') == 'final'
    if not 0 < bound <= capacity or admitted-origin != available or available > bound:
        raise ValueError('invalid initial native queue')
    retained = row['retained_ranges']
    for start, length in retained:
        if integer(start)+integer(length) > admitted:
            raise ValueError('retained range outside admitted original bytes')
    meter = OriginalBytes(retained)
    events = row['events']
    if (not events or events[0].get('event') != 'HOST' or not events[0].get('usable') or
            events[-1].get('event') != 'HOST' or not events[-1].get('usable')):
        raise ValueError('trace must open and close at usable HOST')
    totals, triggered, controls = [], [], set()
    total = largest = 0
    trigger = False
    reads_in_interval = 0
    tx_in_interval = []
    for index, event in enumerate(events):
        kind = event['event']
        if kind == 'HOST':
            if type(event.get('usable')) is not bool:
                raise ValueError('missing HOST usability')
            added = integer(event['added'])
            if not event['usable'] and added:
                raise ValueError('admission during unusable HOST')
            if event['usable']:
                if integer(event['native_free']) != capacity-(admitted-origin):
                    raise ValueError('native free space differs from queue ledger')
                if event['native_free'] <= 0:
                    raise ValueError('HOST cannot admit original bytes at interval end')
                if final:
                    if added:
                        raise ValueError('exhausted final feeder admitted more bytes')
                elif added != bound-(admitted-origin):
                    raise ValueError('usable HOST did not refill to case bound')
                if index:
                    totals.append(total)
                    if trigger:
                        triggered.append(total)
                    if tx_in_interval and all(t['kind'] == 'control' for t in tx_in_interval):
                        if reads_in_interval:
                            raise ValueError('control-only interval contains application reads')
                        controls.update(t['mode'] for t in tx_in_interval)
                total = 0
                trigger = False
                reads_in_interval = 0
                tx_in_interval = []
            admitted += added
            if event['admitted'] != admitted or event['queue'] != admitted-origin:
                raise ValueError('HOST admission/retirement ledger differs')
            if admitted-origin > bound:
                raise ValueError('native admission exceeded queue bound')
            continue
        if event.get('stage') not in STAGES:
            raise ValueError('unaccounted stage in trace')
        if kind in ('retire', 'discard'):
            count = integer(event['bytes'])
            if event['offset'] != origin or count > admitted-origin:
                raise ValueError('retirement outside admitted bytes')
            origin += count
        elif kind == 'read':
            start, count = integer(event['offset']), integer(event['bytes'])
            if not count or start != origin or start+count > admitted:
                raise ValueError('reader outside admitted original bytes or queue head')
            if not isinstance(event.get('reader'), str) or not event['reader']:
                raise ValueError('missing native reader')
            if bytes.fromhex(event['payload_hex']) != original_payload(start, count, row['case']['pattern']):
                raise ValueError('payload/offset mismatch')
            fresh = meter.read(start, count)
            if type(event.get('fresh_bytes')) is not int or event['fresh_bytes'] != fresh:
                raise ValueError('retransmission or retirement counted as fresh bytes')
            total += fresh
            largest = max(largest, count)
            reads_in_interval += 1
            trigger |= event.get('triggered') is True
        elif kind == 'TX':
            if event['kind'] not in ('data', 'control'):
                raise ValueError('unclassified native TX')
            tx_in_interval.append(event)
        elif kind == 'rx-frame':
            if type(event.get('decoded')) is not bool:
                raise ValueError('missing native RX outcome')
        else:
            raise ValueError('unaccounted event in trace')
    maximum = max(totals, default=0)
    if type(row['consumed_original']) is not int or row['consumed_original'] != maximum:
        raise ValueError('native interval maximum differs')
    if max(triggered, default=0) != maximum or row['triggered_consumed'] != maximum:
        raise ValueError('maximum is outside the triggered read interval')
    if row.get('native_host_free') != capacity-(admitted-origin) or row['native_host_free'] <= 0:
        raise ValueError('HOST cannot admit original bytes at interval end')
    if final and (row['case'].get('entry') != 'completion' or available != bound or
                  list(map(list, retained)) != [[row['queue_origin'], available]] or
                  largest or admitted != origin or row.get('final_state') != 'IDLE' or
                  row.get('reads') != 0):
        raise ValueError('final completion must retire exactly the retained frame, read nothing and enter IDLE')
    return dict(maximum=maximum, largest_read=largest, totals=totals, controls=controls)


def interval(row):
    if row.get('trace_version') != 2:
        return legacy_interval(row)
    result = trace_intervals(row)
    return result['maximum'], result['largest_read']


def assess(header, rows):
    modes = header['modes']
    ids = [m['id'] for m in modes]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError('missing or duplicate native inventory')
    reference = header['reference_bytes']
    if type(reference) is not int or reference <= HIGH:
        raise ValueError('reference queue must exceed HIGH')
    kit = header['provenance']['kit']
    matrix = declaration(kit, modes, reference)
    native = kit in ('ardopcf', 'besra', 'm0lte')
    if native and header.get('matrix') != matrix:
        raise ValueError('declared native matrix differs')
    expected = ({digest(c) for c in matrix['cases']} if native else
                {(digest(c), n) for c in matrix['cases'] for n in (HIGH, reference)})
    indexed = {}
    maximum = 0
    exhausted = []
    for row in rows:
        key = digest(row['case']) if native else (digest(row['case']), row['queue_bound'])
        if key in indexed or key not in expected:
            raise ValueError('duplicate or unexpected native round')
        if row['actual_mode'] != row['case']['mode']:
            raise ValueError('requested and exercised native modes differ')
        if native:
            if row.get('trace_version') != 2:
                raise ValueError('native matrix requires a HOST trace')
            result = trace_intervals(row)
            consumed = result['maximum']
            reads = [e for e in row['events'] if e['event'] == 'read']
            entry = row['case']['entry']
            if kit == 'm0lte':
                from ardop.m0lte_demand_support import ZERO_ENTRIES as zero_entries
                if row.get('kit') != 'm0lte':
                    raise ValueError('M0LTE requires combined barrier positions')
            elif kit == 'besra':
                from ardop.besra_demand_support import ZERO_ENTRIES as zero_entries
                if row.get('kit') != 'besra':
                    raise ValueError('Besra requires its original-offset ledger')
            else:
                zero_entries = ZERO_ENTRIES
            if (entry in zero_entries and reads) or (entry not in zero_entries and not reads):
                raise ValueError('entry reader coverage differs')
            data_tx = [e['mode'] for e in row['events'] if e['event'] == 'TX' and e['kind'] == 'data']
            if reads and row['actual_mode'] not in data_tx:
                raise ValueError('triggered read did not transmit')
            if any(e['mode'] != row['actual_mode'] for e in reads):
                raise ValueError('reader actual mode differs')
            if row['case']['window'] == 'partial':
                retained = sum(n for _, n in row['retained_ranges'])
                if row['queue_bound'] != retained+1:
                    raise ValueError('partial window differs from retained prefix plus one')
            if row['queue_bound'] != row['case']['bound']:
                raise ValueError('declared queue bound differs')
        else:
            consumed, _ = interval(row)
        if row['available'] > row['queue_bound']:
            raise ValueError('native admission exceeded queue bound')
        capacity = row.get('native_capacity')
        # The M0LTE trace already verifies the declared bench guard for its growable native queue.
        if kit == 'm0lte' and capacity == 'unbounded':
            capacity = row['bench_capacity']
        if type(capacity) is not int or capacity < row['queue_bound']:
            raise ValueError('native capacity cannot admit the requested queue')
        full = row['case']['window'] in ('full', 'HIGH', 'reference')
        if full and (row['events'][0]['queue'] if kit == 'besra' else row['available']) != row['queue_bound']:
            raise ValueError('full queue was not admitted')
        if consumed >= (row['events'][0]['queue'] if kit == 'besra' else row['available']) and full:
            exhausted.append(key)
        maximum = max(maximum, consumed)
        indexed[key] = row
    missing = sorted(expected-set(indexed))
    # A native round that departs from its source review is neither a pass nor a fault of the bench.
    review_differences = [dict(status=DIFFERS, case=row['case'], differences=row['observed_differences'])
                          for row in rows if row.get('observed_differences')]
    differences = []
    self_comparisons = []
    for case in matrix['cases']:
        if native:
            if case['entry'] == 'completion' or (kit == 'besra' and case['entry'] == 'close'):
                # An exhausted feeder cannot be enlarged to HIGH/reference.
                # The validated final window is explicitly its own reference.
                a = b = indexed.get(digest(case))
                if a is not None:
                    self_comparisons.append(case)
            elif case['window'] == 'HIGH':
                other = dict(case, window='reference', bound=reference)
                a, b = indexed.get(digest(case)), indexed.get(digest(other))
            else:
                continue
        else:
            a, b = indexed.get((digest(case), HIGH)), indexed.get((digest(case), reference))
        if a and b and a['consumed_original'] != b['consumed_original']:
            differences.append(case)
    gaps = list(header.get('gaps', []))
    if missing:
        gaps.append(f'missing {len(missing)} native round configurations')
    if exhausted:
        gaps.append('reference or HIGH queue exhausted')
    controls = [dict(mode=m['id'], consumed_original=0) for m in modes if m['kind'] == 'control']
    if header.get('controls') != controls:
        gaps.append('control zero-consumption coverage differs')
    if not controls:
        gaps.append('native control inventory is not established')
    if native:
        from ardop.demand_audit import audit_complete
        if kit == 'besra':
            from ardop.besra_demand_support import audit_complete
        if kit == 'm0lte':
            from ardop.m0lte_demand_support import audit_complete
        if not audit_complete(header.get('source_audit')):
            gaps.append('native queue reference audit is incomplete')
    return dict(maximum_bytes=maximum or None, missing_cases=missing,
                high_reference_differences=differences, gaps=gaps,
                **(dict(high_reference_self_comparisons=self_comparisons) if native else {}),
                review_differences=review_differences,
                coverage=('incomplete' if gaps or differences else
                          DIFFERS if review_differences else COVERAGE),
                reason_code=('host-queue-demand-exceeded' if maximum > HIGH else
                             'host-queue-round-shortened' if differences else
                             'native-round-demand-unverified' if gaps else
                             'native-differs-from-review' if review_differences else None))


def read_capture(path):
    with Path(path).open() as stream:
        header = json.loads(next(stream))
        rows = [json.loads(line) for line in stream]
    if header.get('schema') != SCHEMA:
        raise ValueError('native round capture schema differs')
    return header, rows


def validate(evidence, descriptor=None, setting=None, modes=None):
    errors = []
    try:
        header, rows = read_capture(evidence['capture']['path'])
        if header['provenance']['probe_files'] != probe_identity():
            errors.append('stale native round probe')
        if descriptor is not None:
            kit = descriptor['source_receipt']['kit']
            if header['provenance'] != identity(descriptor, setting, kit):
                errors.append('native round capture provenance differs')
            from ardop.demand_inventory import inventory
            expected = inventory(kit, setting, Path(descriptor['source_receipt']['source_copy']))
            if kit in ('ardopcf', 'besra', 'm0lte'):
                from ardop.demand_audit import source_audit
                if kit == 'besra':
                    from ardop.besra_demand_support import source_audit
                if kit == 'm0lte':
                    from ardop.m0lte_demand_support import source_audit
                if header.get('source_audit') != source_audit(descriptor['source_receipt']['source_copy']):
                    errors.append('native queue reference source audit differs')
            if header['modes'] != expected:
                errors.append('native round source inventory differs')
            if header['build']['toolchain'] != descriptor['source_receipt']['toolchain']:
                errors.append('native round build toolchain differs')
            if header['build'].get('kind') == 'c' and header['build'].get('compiler_sha256') != descriptor['source_receipt']['toolchain'].get('sha256'):
                errors.append('native round compiler differs')
        for path, checksum in header['build'].get('artifacts', {}).items():
            if sha256(path) != checksum:
                errors.append('native round build artifact differs')
        if modes is not None:
            selected = [dict(id=m['id'], kind=m['kind']) for m in modes]
            captured = [dict(id=m['id'], kind=m['kind']) for m in header['modes']]
            if sorted(selected, key=lambda m: m['id']) != sorted(captured, key=lambda m: m['id']):
                errors.append('native round enabled TX inventory differs')
        replay = evidence['replay']
        if sha256(replay['path']) != replay['sha256'] or replay['sha256'] != evidence['capture']['sha256']:
            errors.append('native round replay differs')
        measured = assess(header, rows)
        if measured['coverage'] == DIFFERS:
            errors.append(review_refusal(measured['review_differences']))
        elif measured['coverage'] != COVERAGE:
            errors.append('incomplete native round capture coverage')
        if measured['maximum_bytes'] != evidence['maximum_bytes']:
            errors.append('native round capture maximum differs')
        if measured['reason_code'] and measured['coverage'] != DIFFERS:
            errors.append(measured['reason_code'])
    except (KeyError, TypeError, ValueError, OSError, StopIteration, AttributeError, SyntaxError) as exc:
        errors.append(f'invalid native round capture: {exc}')
    return sorted(set(errors))
