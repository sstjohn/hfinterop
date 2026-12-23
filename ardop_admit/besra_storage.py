# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Besra native host capacity and bounded bench TX storage, excluding RX/RSS."""
import argparse
import ast
from pathlib import Path

from ardop.besra_bounds import PCM_BYTES, TX_ITEMS
from ardop.besra_demand_support import SESSION, FRAME, MODEM, PACKAGE, assignment, source_audit, audit_complete
from ardop.host import PENDING_LIMIT
from ardop.limits import COMMAND_BYTES, DATA_BYTES, RESPONSE_BYTES
from ardop_admit.m0lte_storage import passing
from ardop_admit.storage import python_terms
from interop_kit import sha256, write_receipt


def audit_source(record):
    root = Path(record['source_copy'])
    reviewed = source_audit(root)
    if not audit_complete(reviewed):
        raise ValueError('Besra storage requires reviewed pinned source')
    session = (root/SESSION).read_text()
    tree = ast.parse(session)
    limits = [ast.literal_eval(n.value) for n in ast.walk(tree) if isinstance(n, ast.Assign)
              and any(isinstance(t, ast.Attribute) and t.attr == 'host_buffer_limit' for t in n.targets)]
    if (len(limits) != 1 or type(limits[0]) is not int or limits[0] < 16384
            or 'if len(self._outbound) + len(data) > self.host_buffer_limit:' not in session
            or 'raise ValueError("transmit buffer full")' not in session):
        raise ValueError('native Besra host capacity enforcement differs')
    for name in (SESSION, MODEM):
        if 'self.retired = deque(maxlen=16)' not in (root/name).read_text():
            raise ValueError('native Besra retired history bound differs')
    rows = assignment(ast.parse((root/FRAME).read_text()), '_DATA').elts
    encoded = max(2+ast.literal_eval(r.elts[2])*(ast.literal_eval(r.elts[5])+ast.literal_eval(r.elts[6])+3)
                  for r in rows)
    # Serializing all carriers at the slowest baud overbounds parallel PSK and 600 Bd FSK.
    samples = (encoded*4+256)*240
    return dict(binding=record['binding'], source_audit=reviewed, native_capacity=limits[0],
        maximum_encoded_frame=encoded, maximum_pcm_samples=samples,
        pcm_basis='4 symbols per encoded byte at 50 Bd plus 256 symbols for 2500 ms leader, header, reference, 200 ms trailer and filter tail',
        source_files={str(p.relative_to(root)): sha256(p) for p in sorted((root/PACKAGE).rglob('*.py'))},
        native_enforcement=SESSION+':ArqSession.queue_data before bytearray extension')


def budget(audit):
    capacity, encoded, samples = (audit[k] for k in ('native_capacity', 'maximum_encoded_frame', 'maximum_pcm_samples'))
    if (type(capacity) is not int or capacity < 16384 or encoded <= 0
            or samples != (encoded*4+256)*240):
        raise ValueError('Besra native storage geometry differs')
    terms = python_terms(COMMAND_BYTES) + [
        dict(name='native host, retained ARQ and retirement histories', bytes=80*capacity,
             enforced_by='native host_buffer_limit; outbound includes ARQ; session/modem histories each deque(maxlen=16); payload/status copies and bytearray growth charged twice'),
        dict(name='bench PCM queue and in-flight conversions', bytes=4*PCM_BYTES+TX_ITEMS*1024,
             enforced_by='besra_bounds.Playback byte/item guards before copying; emit preflight before float conversion; consume pull guard'),
        dict(name='native encode/modulate scratch', bytes=256*samples+64*encoded,
             enforced_by='pinned frame catalog, native leader/trailer setters and synchronous Modem.send; conservative simultaneous NumPy integer/float arrays and symbol lists'),
        dict(name='bench event strings and metadata', bytes=128*RESPONSE_BYTES,
             enforced_by='besra_bounds.Events escaped-byte charge before append; at least four charged bytes per item'),
    ]
    next(t for t in terms if t['name'] == 'parser fragments')['enforced_by'] = (
        'ardop.limits.COMMAND_BYTES/DATA_BYTES; Commands.feed/Data.feed')
    return dict(schema='hfinterop.ardop-declared-storage/1', kit='besra',
        native_capacity=capacity, host_capacity=capacity,
        capacity_enforced_by=audit['native_enforcement'],
        native_storage_bound=capacity+PENDING_LIMIT+DATA_BYTES,
        encoded_storage_bound=4*PCM_BYTES+256*samples+64*encoded,
        fixed_copy_bound=sum(t['bytes'] for t in terms), terms=terms,
        scope='declared live host/TX queue, buffer, IPC and converter storage; conservative object/capacity slack; excludes GC-uncollected garbage, runtime baseline, native RX/decoder state and process RSS')


def run(out, pure, native):
    from ardop.sources import validate
    record = validate('besra')
    passing(pure, {'test_besra_playback_bound_before_copy', 'test_besra_pending_completion_bound',
                   'test_besra_event_bound', 'test_besra_storage_budget', 'test_besra_fragmented_delay',
                   'test_wire_limit_before_serialization_growth', 'test_pcm_block_limit_precedes_native_and_converter',
                   'test_pending_charges_large_integer_owners_before_append'})
    passing(native, {'test_besra_native_capacity_and_rejection', 'test_besra_native_worker_witnesses',
                     'test_besra_native_fixture_inventory'})
    out = Path(out).resolve()
    audit = audit_source(record)
    path = out.with_name('besra-native-storage-audit.json')
    write_receipt(path, audit)
    result = budget(audit) | dict(binding=record['binding'], tests_passed=True,
        native_audit=dict(path=str(path), sha256=sha256(path)),
        native_tests=dict(path=str(Path(native).resolve()), sha256=sha256(native)),
        tests=dict(path=str(Path(pure).resolve()), sha256=sha256(pure)))
    write_receipt(out, result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('out', 'pure_tests', 'native_tests'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    run(args.out, args.pure_tests, args.native_tests)


if __name__ == '__main__':
    main()
