# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Declared live storage budget; excludes interpreter and modem-global baseline."""
import sys
import argparse
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from ardop.audio import COEFFICIENTS
from ardop.contracts import BLOCK
from ardop.host import PENDING_LIMIT, PENDING_ITEM_CHARGE
from ardop.limits import DATA_BYTES, REQUEST_LINE_BYTES, RESPONSE_BYTES, PCM_BLOCK_BYTES


def budget(audit, *, command_capacity):
    native = audit['components'][:7]
    if (command_capacity < 1 or
            [r['allocation_bytes'] for r in native] != [4194304, 2880000, 4800, 262144, command_capacity, 100000, 1800]):
        raise ValueError('recorded native allocation inventory differs')
    command_limit = command_capacity - 1
    terms = [dict(name=r['owner'], bytes=r['allocation_bytes'], enforced_by=r['basis']) for r in native]
    terms += python_terms(command_limit)
    return dict(schema='hfinterop.ardop-declared-storage/1', terms=terms,
                fixed_copy_bound=sum(r['bytes'] for r in terms),
                native_storage_bound=native[5]['allocation_bytes'] + PENDING_LIMIT + DATA_BYTES,
                encoded_storage_bound=native[1]['allocation_bytes'] + native[2]['allocation_bytes'] + native[6]['allocation_bytes'],
                host_capacity=native[5]['usable_bytes'], maximum_pending_items=PENDING_LIMIT // PENDING_ITEM_CHARGE,
                scope='declared live queue, buffer, IPC and converter storage; not process RSS or unenumerated native globals')


def python_terms(command_limit):
    nodes = max(sys.getsizeof(v) for v in ({0: 0}, [0], (0,), '', b'', 0, 0.))
    # Each wire byte can introduce at most one container or scalar; allow two owners during decoding.
    json_unit = 2 * (nodes + 4 + 2 * sys.getsizeof(0))
    return [
        dict(name='pending items', bytes=PENDING_LIMIT + sys.getsizeof([]),
             enforced_by='ardop.host.PENDING_LIMIT; BoundaryWorker.enqueue; pending_charge'),
        dict(name='parser fragments', bytes=2 * (command_limit + DATA_BYTES + 2) + 2 * sys.getsizeof(bytearray()),
             enforced_by='bench_command_capacity() - 1; ardop.limits.DATA_BYTES; Commands.feed/Data.feed'),
        dict(name='IPC request and decoded host items', bytes=(REQUEST_LINE_BYTES + 1) * (json_unit + 16),
             enforced_by='ardop.limits.REQUEST_LINE_BYTES; main.readline; json_bytes'),
        dict(name='IPC response and decoded events', bytes=RESPONSE_BYTES * (json_unit + 16),
             enforced_by='ardop.limits.RESPONSE_BYTES; json_bytes; Process.request'),
        dict(name='frozen level configuration', bytes=(RESPONSE_BYTES + 1) * (json_unit + 4),
             enforced_by='ardop.limits.RESPONSE_BYTES; worker.main bounded configuration read'),
        dict(name='PCM blocks and conversion scratch', bytes=16 * PCM_BLOCK_BYTES + 2 * (BLOCK + len(COEFFICIENTS) - 1) * 8,
             enforced_by='ardop.limits.PCM_BLOCK_BYTES; BoundaryWorker.input_size/pull; Convert.max_block'),
        dict(name='converter state and taps', bytes=(2 * (len(COEFFICIENTS) - 1) + 2 * len(COEFFICIENTS)) * 8,
             enforced_by='ardop.audio.COEFFICIENTS; Convert._filter state copy'),
    ]


def main():
    import ctypes as C
    from ardop.native import command_capacity
    from ardop.sources import validate
    from interop_kit import sha256, write_receipt
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('audit', type=Path)
    parser.add_argument('tests', type=Path)
    args = parser.parse_args()
    cases = ET.parse(args.tests).findall('.//testcase')
    required = {'test_native_terms_use_recorded_allocations', 'test_budget_is_sum_of_named_limits',
                'test_parser_budget_tracks_native_command_capacity', 'test_worker_command_limit_matches_bridge',
                'test_other_kits_keep_command_limit', 'test_worker_2000hz_maximum_txframe',
                'test_parser_fragment_limits_at_boundary', 'test_pending_charges_large_integer_owners_before_append',
                'test_wire_limit_before_serialization_growth', 'test_bounded_json_preserves_wire_encoding',
                'test_pcm_block_limit_precedes_native_and_converter', 'test_converter_state_does_not_retain_convolution_backing',
                'test_level_configuration_limit_precedes_native_calls'}
    if not required <= {c.attrib['name'].split('[')[0] for c in cases} or any(list(c) for c in cases):
        raise ValueError('storage regression evidence incomplete')
    audit = json.loads(args.audit.read_text())
    record = validate('ardopcf')
    if audit['binding']['source'] != record['binding']['source']:
        raise ValueError('recorded native source differs')
    capacity = command_capacity(C.CDLL(next(iter(record['artifacts']))))
    result = budget(audit, command_capacity=capacity) | dict(binding=record['binding'], tests_passed=True,
        native_audit=dict(path=str(args.audit.resolve()), sha256=sha256(args.audit)),
        tests=dict(path=str(args.tests.resolve()), sha256=sha256(args.tests)))
    write_receipt(args.out, result)


if __name__ == '__main__':
    main()
