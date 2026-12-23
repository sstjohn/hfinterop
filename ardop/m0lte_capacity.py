# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Declared admission capacity for the native growable outbound queue."""
import json
from pathlib import Path


def declaration():
    result = json.loads(Path(__file__).with_name('m0lte-capacity.json').read_text())
    if (result['native_capacity'] != 'unbounded' or type(result['bench_capacity']) is not int
            or result['bench_capacity'] < 16384 or not result['enforced_by']):
        raise ValueError('invalid M0LTE bench capacity')
    return result


CAPACITY = declaration()['bench_capacity']
