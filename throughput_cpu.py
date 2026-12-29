# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Endpoint CPU scopes and the exclusive remainder of the cell receipt."""
import portable


def endpoint_owner(endpoint):
    if getattr(endpoint, 'pipe', None) is not None:
        return endpoint.pipe, endpoint.pipe.process
    if getattr(endpoint, 'process', None) is not None:
        return endpoint, endpoint.process
    owner = getattr(getattr(endpoint, 'native', None), 'process', None)
    return (owner, owner.p) if owner is not None else (None, None)


def endpoint_receipt(endpoint, descriptor, station):
    owner, process = endpoint_owner(endpoint)
    usage = getattr(process, '_cpu_usage', None)
    cleanup = getattr(owner, 'cleanup_result', None) or {}
    scope = 'endpoint process and waited descendants, launch through reap; includes colocated adapters/converters'
    reason = None
    worker = descriptor.get('worker') or {}
    if endpoint is None:
        reason = 'endpoint not started or construction did not return an owner'
    elif process is None:
        scope = 'endpoint runs in the cell worker; CPU is included in the cell receipt'
        reason = 'in-process endpoint CPU cannot be separated'
    elif worker.get('throughput', {}).get('endpoint') == 'signum-local/1':
        scope = 'native bridge and waited descendants only; local adapter/converter CPU is in the cell worker'
        reason = 'in-process adapter/converter CPU cannot be separated'
    elif station in ('m0lte', 'hf'):
        reason = 'endpoint reaps its own children; descendant usage/cleanup receipt is not propagated'
    if reason is None:
        if portable.cpu_method() is None:
            reason = 'unsupported-platform'
        elif usage is None:
            reason = 'endpoint wait4 receipt unavailable (possibly already reaped)'
        elif not cleanup:
            reason = 'endpoint cleanup evidence missing'
        elif (cleanup.get('error') or cleanup.get('live_processes')
                or getattr(endpoint, 'cleanup_status', None) != 'ok'
                or getattr(owner, 'cleanup_status', None) != 'ok'):
            reason = 'endpoint cleanup incomplete'
        elif process.returncode != 0:
            reason = 'endpoint exit did not confirm descendant reaping'
    return dict(seconds=usage.ru_utime + usage.ru_stime if reason is None else None,
                user_seconds=usage.ru_utime if usage is not None else None,
                system_seconds=usage.ru_stime if usage is not None else None,
                complete=reason is None, reason=reason, method=portable.cpu_method() if usage is not None else None,
                scope=scope)


def endpoint_cpu_fields(receipts):
    receipts = {side: receipts.get(side) or endpoint_receipt(None, {}, '') for side in ('A', 'B')}
    return dict(cpu_endpoints=receipts, cpu_a_seconds=receipts['A']['seconds'],
                cpu_b_seconds=receipts['B']['seconds'],
                cpu_endpoint_complete=all(r['complete'] for r in receipts.values()))


def bench_cpu_fields(row):
    seconds = None
    if row.get('cpu_complete') and row.get('cpu_endpoint_complete'):
        seconds = row['cpu_user_seconds'] + row['cpu_system_seconds'] - row['cpu_a_seconds'] - row['cpu_b_seconds']
        if seconds < 0:
            return dict(bench_cpu_seconds=None, bench_cpu_reason='endpoint CPU exceeds cell CPU')
    return dict(bench_cpu_seconds=seconds,
                bench_cpu_reason=None if seconds is not None else 'cell or endpoint CPU scope incomplete')
