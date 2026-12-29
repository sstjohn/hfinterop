# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Kit-independent observation semantics, denominators and competing events."""
import math
from collections import Counter

RATE = 48000
TERMINAL = {'unexpected-disconnect', 'protocol-abort', 'arq-timeout', 'integrity-failure'}
CENSOR = 'administrative-deadline'


def unavailable(reason):
    return dict(value=None, reason=reason)


def first_difference(expected, received):
    """Offset of the first delivered byte that differs from `expected`; bytes past its end all differ."""
    return next((i for i, (a, b) in enumerate(zip(expected, received)) if a != b),
                len(expected) if len(received) > len(expected) else None)


def diagnose(expected_bytes, delivered_bytes, first_difference, *, start, last_progress, end, closed,
             longest_gap=None, misdelivered=None):
    """Why a transfer fell short, from the delivered bytes alone. Evidence only: it never decides a verdict.

    A correct prefix is not called stalled: ARQ turns and bursts make long healthy gaps, so the quiet time at the
    end and the longest gap between earlier deliveries are recorded for the reader to judge. `misdelivered` is
    the (endpoint, offset) where bytes reached an endpoint that expected other ones."""
    if first_difference is not None:
        return dict(category='corrupted', first_difference_offset=first_difference, delivered_bytes=delivered_bytes)
    if misdelivered is not None:
        return dict(category='misdelivered', endpoint=misdelivered[0], offset=misdelivered[1],
                    delivered_prefix_bytes=delivered_bytes)
    if delivered_bytes == expected_bytes:
        return dict(category='complete')
    quiet = end-(start if last_progress is None else last_progress)
    return dict(category='truncated-then-closed' if closed else 'incomplete-open', delivered_prefix_bytes=delivered_bytes,
                last_progress_sample=last_progress, quiet_seconds_at_end=round(quiet/RATE, 4),
                longest_earlier_gap_seconds=None if longest_gap is None else round(longest_gap/RATE, 4))


def transfer(expected, received, *, offered, completed, end, budget,
             first_accepted=None, last_accepted=None, first_delivered=None, last_progress=None, longest_gap=None, closed=False, misdelivered=None):
    if not expected or offered < 0 or end < offered or budget <= 0:
        raise ValueError('nonempty transfer and positive sample-time interval required')
    correct = 0
    for a, b in zip(expected, received):
        if a != b:
            break
        correct += 1
    integrity = len(received) > len(expected) or not expected.startswith(received)
    success = bytes(expected) == bytes(received) and completed is not None and offered < completed <= end
    duration = completed-offered if success else None
    return dict(success=success, integrity_failure=integrity, expected_bytes=len(expected), received_bytes=len(received),
                unique_correct_bytes=correct, offered_sample=offered, first_accepted_sample=first_accepted,
                last_accepted_sample=last_accepted, first_delivery_sample=first_delivered,
                admission_unavailable_reason=None if first_accepted is not None and last_accepted is not None else 'adapter does not timestamp byte admission',
                time_to_deliver_samples=duration, time_to_deliver_unavailable_reason=None if success else 'transfer did not complete correctly',
                completion_sample=completed if success else None, observed_until_sample=end,
                completion_conditioned_goodput_bps=correct*8*RATE/duration if duration else None,
                budget_goodput_bps=correct*8*RATE/budget, observation_budget_samples=budget,
                delivery_diagnosis=diagnose(len(expected), len(received), first_difference(expected, received), start=offered,
                                            last_progress=last_progress, end=end, closed=closed, longest_gap=longest_gap,
                                            misdelivered=misdelivered))


def wilson(successes, denominator):
    if not denominator:
        return dict(successes=successes, denominator=0, probability=None, interval95=None,
                    reason='no valid attempted observations')
    z, n, p = 1.959963984540054, denominator, successes/denominator
    middle = (p+z*z/(2*n))/(1+z*z/n)
    half = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
    return dict(successes=successes, denominator=n, probability=p, interval95=[middle-half, middle+half])


def delivery_incidence(events):
    """Aalen–Johansen delivery CIF; terminal failures remain competing events.

    Ties: process all events before administrative censoring at that index.
    Infrastructure interruptions must be excluded and disclosed by the caller.
    """
    if any(e['event'] not in {'delivery', CENSOR, *TERMINAL} or e['sample'] < 0 for e in events):
        raise ValueError('invalid competing-event observation')
    risk, survival, incidence, points, median = len(events), 1., 0., [], None
    for at in sorted({e['sample'] for e in events}):
        group = Counter(e['event'] for e in events if e['sample'] == at)
        delivery, failures, censored = group['delivery'], sum(group[k] for k in TERMINAL), group[CENSOR]
        incidence += survival*delivery/risk
        survival *= 1-(delivery+failures)/risk
        if median is None and incidence >= .5:
            median = at
        points.append(dict(sample=at, at_risk=risk, deliveries=delivery, terminal_failures=failures,
                           censored=censored, delivery_cumulative_incidence=incidence))
        risk -= delivery+failures+censored
    return dict(denominator=len(events), points=points, median_samples=median,
                median_unavailable_reason=None if median is not None else 'delivery cumulative incidence did not reach 0.5')


def requested_level_eligible(row):
    """Verified fallback bytes remain diagnostic when the requested level was absent."""
    return (row.get('requested_level_eligible', True)
            and row.get('protocol_outcome') != 'requested-level-not-delivered')


def aggregate(rows, *, requested):
    if requested < len(rows):
        raise ValueError('more selected observations than requested cells')
    valid = [r for r in rows if r.get('valid_protocol_observation')]
    goodput = [r for r in valid if requested_level_eligible(r)]
    exercised = [r for r in valid if r.get('coverage') != 'unexercised']
    eligible = [r for r in exercised if r.get('termination') != 'integrity-failure' and requested_level_eligible(r)]
    attempted = [r for r in valid if r.get('connection_attempted')]
    established = [r for r in attempted if r.get('connected')]
    unsupported = sum(r.get('infrastructure_status') == 'not-applicable' for r in rows)
    not_run = sum(r.get('infrastructure_status') == 'not-run' for r in rows)
    infra = len(rows)-len(valid)-unsupported-not_run
    failures = [r for r in valid if r.get('termination') in TERMINAL]
    censored = sum(r.get('termination') == CENSOR for r in valid)
    times = sum(r.get('observation_samples', 0) for r in goodput)
    events = [dict(sample=r['terminal_sample'], event=r['termination']) for r in exercised
              if r.get('termination') in {'delivery', CENSOR, *TERMINAL} and r.get('terminal_sample') is not None]
    successes = sorted(t['time_to_deliver_samples'] for r in eligible for t in r.get('transfers', []) if t.get('success') and t.get('time_to_deliver_samples') is not None)
    def percentile(p):
        if not successes: return None
        position = (len(successes)-1)*p
        lo = int(position)
        return successes[lo]+(successes[min(lo+1, len(successes)-1)]-successes[lo])*(position-lo)
    directions = {}
    for direction in ('A->B', 'B->A'):
        transfers = [t for r in goodput for t in r.get('transfers', []) if t.get('direction') == direction]
        completed = [t for r in eligible for t in r.get('transfers', [])
                     if t.get('direction') == direction and t.get('success')]
        duration = sum(t['time_to_deliver_samples'] for t in completed)
        directions[direction] = dict(successes=len(completed), denominator=len(transfers),
            completion_conditioned_goodput_bps=sum(t['unique_correct_bytes'] for t in completed)*8*RATE/duration if duration else None,
            budget_goodput_bps=sum(t['unique_correct_bytes'] for t in transfers)*8*RATE/times if times else None)
    cleanup = [a['status'] for r in rows for a in r.get('attempt_cleanup', [dict(status=r.get('cleanup_status', 'unknown'))])]
    return dict(schema='hfinterop.summary/1', requested=requested, started=len(rows)-unsupported-not_run, valid=len(valid),
                failed=sum(r.get('coverage') == 'unexercised' or r.get('termination') == 'integrity-failure' or
                           r.get('protocol_outcome') not in ('delivery', 'expected-rejection', 'intentional-abort') for r in valid),
                censored=censored, unsupported=unsupported, not_run=requested-len(rows)+not_run, infrastructure_only=infra,
                cleanup_failures=cleanup.count('failed'), cleanup_unknown=cleanup.count('unknown'),
                unexercised=sum(r.get('coverage') == 'unexercised' for r in rows),
                complete_matrix=len(exercised) == requested and all(status == 'ok' for status in cleanup) and all(r.get('cleanup_status') == 'ok' and
                    r.get('termination') != 'integrity-failure' for r in rows),
                connection=wilson(sum(bool(r.get('connected')) for r in attempted), len(attempted)),
                delivery=wilson(sum(r.get('protocol_outcome') == 'delivery' for r in eligible if r.get('connection_attempted')), len(attempted)),
                aggregate_budget_goodput_bps=sum(r.get('useful_bits', 0) for r in goodput)*RATE/times if times else None,
                failure_per_attempt=wilson(len(failures), len(attempted)),
                failure_per_established=wilson(sum(bool(r.get('connected')) for r in failures), len(established)),
                competing_events=delivery_incidence(events),
                successful_transfer_latency_samples=dict(denominator=len(successes), median=percentile(.5), p90=percentile(.9), p95=percentile(.95)),
                directions=directions,
                categories=dict(Counter(r.get('termination') or r.get('infrastructure_status') for r in rows)),
                delivery_diagnoses=dict(Counter(diagnosed(r, t) for r in valid for t in r.get('transfers', [])
                                                if t.get('delivery_diagnosis'))))


def diagnosed(row, transfer):
    category = transfer['delivery_diagnosis']['category']
    # Every byte arrived, but not on the requested PACTOR level: not a plain complete transfer.
    return category+'-at-other-level' if category == 'complete' and not requested_level_eligible(row) else category


def flatten(value, prefix=''):
    result = {}
    for key, item in value.items():
        name = f'{prefix}.{key}' if prefix else key
        if isinstance(item, dict):
            result.update(flatten(item, name))
        else:
            result[name] = item
    return result


def compatible(a, b, *, axes):
    """List every differing/missing non-axis condition; never silently pool."""
    if not axes or len(axes) != len(set(axes)):
        raise ValueError('explicit unique comparison axes required')
    aa, bb = flatten(a), flatten(b)
    if any(axis not in aa or axis not in bb for axis in axes):
        raise ValueError('comparison axis absent from a condition')
    missing = object()
    return sorted(k for k in aa.keys() | bb.keys() if (k not in axes or k in ('surface', 'surfaces','channel_implementation') or k.endswith('.schema') or k.endswith('.latency.policy')) and aa.get(k, missing) != bb.get(k, missing))


def comparison_conditions(row):
    from channel_rng import canonical
    import hashlib
    c = row['condition']
    def identity(value):
        return hashlib.sha256(canonical(value)).hexdigest()
    def channel(value):
        return {k: v for k, v in value.items() if k not in ('root_seed_hex', 'replicate', 'realization_group')} if value else None
    resolved = c['resolved']
    result = dict(protocol=c['protocol'], endpoint_a=identity(resolved['endpoints'][0]['source_receipt']),
                endpoint_b=identity(resolved['endpoints'][1]['source_receipt']),
                surfaces=row.get('surfaces', [e['surface'] for e in resolved['endpoints']]),
                caller=c['caller'], bandwidth_hz=c['bandwidth_hz'], bandwidth_policy=c['bandwidth_policy'],
                scenario=c['scenario'], payload_sha256=resolved['payload_sha256'],
                channel=channel(c['channel']), reverse_channel=channel(c['reverse_channel']),
                filtering=resolved['filter'], calibration=[e['calibration'] for e in resolved['endpoints']],
                native_controls=resolved['native_controls'], deadlines=resolved['deadlines'],
                clock=resolved['clock'], observation_samples=resolved['observation_samples'],
                coverage=row.get('coverage', 'exercised'), channel_implementation='hfinterop-channel/1')
    if 'audio_faults' in c:
        result['audio_faults'] = c['audio_faults']['declared']
    if 'realtime' in resolved:
        result['realtime'] = resolved['realtime']
    if 'front_end' in c:
        result['front_end'] = c['front_end']
    if c['channel']['schema']=='hfinterop.channel/2':
        from propagation import checked_conditions, comparison_fields
        expected_schema = 'hfinterop.throughput-observation/2' if 'workload' in resolved else 'hfinterop.observation/2'
        if row.get('schema') != expected_schema:
            raise ValueError('observation schema does not match propagation channel/2 condition')
        if row.get('propagation_conditions') != checked_conditions(c):
            raise ValueError('missing or inconsistent observation propagation conditions')
        result.update(propagation=comparison_fields(c),channel_implementation='hfinterop-channel/2')
    return result


def compare_observations(rows, *, axes):
    """Compare selected observations only; preserve replicate pairing and missingness."""
    from channel_rng import canonical
    if not rows:
        raise ValueError('no selected observations to compare')
    conditions = [comparison_conditions(r) for r in rows]
    if 'physical-delay' in axes:
        if any(c['channel']['schema']!='hfinterop.channel/2' for c in conditions):
            raise ValueError('physical-delay axis requires channel/2')
        leaves=flatten(conditions[0])
        wanted={'channel.delay_seconds','reverse_channel.delay_seconds'}
        for direction in ('A->B','B->A'):
            prefix='propagation.'+direction
            wanted.update(prefix+'.path.'+key for key in ('requested_delay_seconds','delay_samples','realized_delay_seconds'))
            wanted.update(prefix+'.latency.'+key for key in ('physical_samples','channel_total_samples','total_including_adapter_samples'))
        axes=[axis for axis in axes if axis!='physical-delay']+sorted(wanted&leaves.keys())
    mismatches = set()
    for condition in conditions:
        mismatches.update(compatible(conditions[0], condition, axes=axes))
    groups, seen, unavailable_observations = {}, set(), []
    for row, condition in zip(rows, conditions):
        flattened = flatten(condition)
        axis_values = {k: flattened[k] for k in axes}
        key = canonical(axis_values).decode()
        realization = row['condition']['channel']
        paired = (realization['root_seed_hex'], realization['realization_group'], realization['replicate'])
        if (key, paired) in seen:
            raise ValueError('duplicate realization/condition; retries and diagnostic reruns are not independent samples')
        seen.add((key, paired))
        group = groups.setdefault(key, dict(axes=axis_values, rows=[], pairs={}))
        group['rows'].append(row)
        if row.get('valid_protocol_observation') and requested_level_eligible(row):
            group['pairs'][paired] = row
        for endpoint, descriptor in zip(('A', 'B'), row['condition']['resolved']['endpoints']):
            calibration = descriptor.get('calibration')
            if calibration is None or calibration.get('native_rms') is None:
                unavailable_observations.append(dict(cell_id=row['condition']['cell_id'], endpoint=endpoint,
                    observation='level-matched calibration', value=None,
                    reason=(calibration or {}).get('reason', descriptor.get('calibration_unavailable_reason', 'calibration not observed'))))
    if unavailable_observations:
        mismatches.add('level-matched calibration unavailable')
    summaries, differences = [], []
    if not mismatches:
        ordered = [groups[k] for k in sorted(groups)]
        for group in ordered:
            summaries.append(dict(axes=group['axes'], summary=aggregate(group['rows'], requested=len(group['rows']))))
        baseline = ordered[0]
        for other in ordered[1:]:
            pairs = sorted(baseline['pairs'].keys() & other['pairs'].keys())
            differences.append(dict(baseline=baseline['axes'], comparison=other['axes'], independent_pairs=len(pairs),
                rows=[dict(root_seed_hex=k[0], realization_group=k[1], replicate=k[2],
                           connected_difference=int(other['pairs'][k]['connected'])-int(baseline['pairs'][k]['connected']),
                           useful_bits_difference=other['pairs'][k]['useful_bits']-baseline['pairs'][k]['useful_bits']) for k in pairs]))
    return dict(schema='hfinterop.comparison/1', axes=axes, compatible=not mismatches, mismatches=sorted(mismatches),
                unavailable_observations=unavailable_observations, groups=summaries, paired_differences=differences)
