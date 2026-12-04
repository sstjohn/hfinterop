# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Validate application delivery and replay gaps at primary delivery boundaries."""


class DeliveryError(Exception):
    pass


def check_prefix(actual, expected):
    if len(actual) > len(expected) or not expected.startswith(bytes(actual)):
        raise DeliveryError('corrupt or duplicate application delivery')


def check_segments(deliveries, expected, starts):
    """Compare replay deliveries with expected bytes in order and return the gaps.

    The implementation advances when the primary endpoint acknowledges an over.
    A replay that misses that over cannot receive it again.
    Its next delivery can start later only at a primary delivery boundary.
    Repeats and corruption cause failure."""
    cursor, gaps = 0, []
    for chunk in deliveries:
        if expected[cursor:cursor+len(chunk)] != chunk:
            at = next((s for s in sorted(starts) if s > cursor and expected[s:s+len(chunk)] == chunk), None)
            if at is None:
                raise DeliveryError('corrupt or duplicate application delivery')
            gaps.append((cursor, at))
            cursor = at
        cursor += len(chunk)
    return gaps


def delivery_starts(deliveries):
    starts, at = set(), 0
    for chunk in deliveries:
        starts.add(at)
        at += len(chunk)
    return starts
