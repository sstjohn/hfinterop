# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Strict connection evidence shared by every session oracle."""
import re


def is_connected_report(event):
    return event.startswith(('CONNECTED', 'Host(Connected', 'CMD CONNECTED'))


def connected_fields(event):
    plain = re.fullmatch(r'CONNECTED (\S+) (\S+) ([0-9]+)', event)
    native = re.fullmatch(r'Host\(Connected \{ caller: "([^"\s]+)", answerer: "([^"\s]+)", vias: \[\], bw: Hf\(Hz([0-9]+)\) \}\)', event)
    match = plain or native
    if not match:
        raise ValueError(f'connected report has missing or ambiguous calls/bandwidth: {event!r}')
    return match[1], match[2], int(match[3])


def ardop_connected_fields(event):
    match = re.fullmatch(r'CMD CONNECTED (\S+) ([0-9]+)', event)
    if not match:
        raise ValueError(f'ARDOP connected report has missing or ambiguous remote/bandwidth: {event!r}')
    return match[1], int(match[2])


def connection_evidence(messages, caller, answerer, bw):
    lines = [line for line in messages if is_connected_report(line)]
    reports, errors = [], []
    for line in lines:
        try:
            actual = connected_fields(line)
            reports.append(dict(caller=actual[0], answerer=actual[1], bandwidth_hz=actual[2]))
            if actual != (caller, answerer, int(bw)):
                errors.append(f'connected calls/bandwidth mismatch: {line!r}')
        except ValueError as exc:
            errors.append(str(exc))
    if len(lines) > 1:
        errors.append('multiple connection reports for one session')
    return dict(ok=len(lines) == 1 and not errors, reports=reports, errors=errors,
                lines=lines, expected=dict(caller=caller, answerer=answerer, bandwidth_hz=int(bw)))


def connection_ready(messages, expected):
    evidence = connection_evidence(messages, *expected)
    if evidence['errors']:
        raise ValueError('; '.join(evidence['errors']))
    return evidence['ok']
