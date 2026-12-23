# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded managed queues and copies, separate from runtime baseline/RSS."""
import argparse
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from ardop.host import PENDING_LIMIT
from ardop.limits import COMMAND_BYTES, DATA_BYTES, RESPONSE_BYTES
from ardop.m0lte_capacity import CAPACITY, declaration
from ardop.native import M0LTE
from ardop_admit.storage import python_terms
from interop_kit import sha256, write_receipt

ENCODED_BYTES = 67108864


def audit_source(record):
    from ardop.m0lte_demand_support import source_audit, audit_complete, BASE, HOST
    root = Path(record['source_copy'])
    bridge = Path(__file__).resolve().parents[1]/'ardop/m0lte'
    limits = (bridge/'BenchLimits.cs').read_text()
    if (f'EncodedBytes={ENCODED_BYTES};' not in limits or f'ResponseBytes={RESPONSE_BYTES};' not in limits
            or 'Items => Capacity+4096;' not in limits):
        raise ValueError('managed bridge storage declarations differ')
    audited = source_audit(root)
    if not audit_complete(audited) or audited['variant'] != 'runtime-staged':
        raise ValueError('managed storage requires reviewed staged native source')
    frame = (root/(BASE+'ArdopFrameInfo.cs')).read_text()
    shapes = re.findall(r'new ArdopFrameInfo\(type, name, odd, (\d+), ArdopModulation\.\w+, (\d+), (\d+), (\d+),', frame)
    if not shapes:
        raise ValueError('native storage geometry missing')
    encoded = max(2+int(c)*(int(d)+int(r)+3) for c, _, d, r in shapes)
    host = (root/HOST).read_text()
    if (f'BenchStorage > {ENCODED_BYTES}' not in host or
            host.count('BenchQueue(new TxItem(') != 3 or
            'static i => i is >= 120 and <= 2500' not in host or
            'static i => i is >= 0 and <= 200' not in host):
        raise ValueError('native queue or timing bound differs')
    # Charging every byte at 50 Bd exceeds both parallel PSK and 600 Bd FSK lengths.
    samples = (encoded*4+256)*240
    return dict(binding=record['binding'], source_audit=audited, maximum_encoded_frame=encoded,
        maximum_pcm_samples=samples, pcm_basis='ArdopModulator: 4 symbols/byte at 50 Bd; 256 extra symbols cover 2500 ms leader, type/sync, reference, 200 ms trailer and filter tail',
        bridge_files={p.name: sha256(p) for p in (bridge/'BenchLimits.cs', bridge/'Program.cs')},
        source_files={str(p.relative_to(root)): sha256(p) for p in sorted((root/BASE).rglob('*.cs'))})


def budget(audit):
    encoded, samples = audit['maximum_encoded_frame'], audit['maximum_pcm_samples']
    if encoded <= 0 or samples != (encoded*4+256)*240:
        raise ValueError('native storage geometry differs')
    cap = declaration()
    items = CAPACITY+4096
    # Each queued native TxItem owns at least a two-byte encoded frame or nonempty PCM.
    native_items = (ENCODED_BYTES+encoded)//2+1
    terms = python_terms(COMMAND_BYTES) + [
        dict(name='managed outbound and rejected FEC ingress', bytes=4*CAPACITY+256,
             enforced_by=cap['enforced_by']+'; List<byte> geometric backing growth and one rejected non-ARQ offer'),
        dict(name='native TX channel and engine in-flight metadata', bytes=1024*native_items+2*ENCODED_BYTES+encoded,
             enforced_by='staged ArdopHostTnc.BenchQueue; 2-byte minimum encoded frame; 1024 bytes/item covers channel, request, task, in-flight tuple and container slack'),
        dict(name='managed PCM, retained retry and modulation scratch', bytes=2*ENCODED_BYTES+16*samples+4*encoded,
             enforced_by='Program.Transmit; ArdopModulator symbol geometry; one active native TX worker; _lastTx'),
        dict(name='bridge continuations, timers and TX descriptors', bytes=3*items*1024,
             enforced_by='BenchLimits.Items; Pump.Post; Program.BenchDelay; Program.Transmit'),
        dict(name='Python combined HOST staging', bytes=items*(2*COMMAND_BYTES+512)+4*CAPACITY,
             enforced_by='M0LTE.host/data item and payload guards; COMMAND_BYTES; declared bench capacity'),
        dict(name='managed request, JSON, host decoding and configuration', bytes=(M0LTE.request_limit+1)*1024,
             enforced_by='Program.Line RequestLimit; bounded JSON text and one decoded host entry'),
        dict(name='managed event strings, JSON and response copies', bytes=RESPONSE_BYTES*1024,
             enforced_by='Program.Event escape charge; BenchLimits.ResponseBytes; Process.request'),
    ]
    next(t for t in terms if t['name'] == 'parser fragments')['enforced_by'] = (
        'ardop.limits.COMMAND_BYTES/DATA_BYTES; Commands.feed/Data.feed')
    return dict(schema='hfinterop.ardop-declared-storage/1', kit='m0lte',
        native_capacity=cap['native_capacity'], bench_capacity=CAPACITY, capacity_enforced_by=cap['enforced_by'],
        host_capacity=CAPACITY, native_storage_bound=CAPACITY+PENDING_LIMIT+DATA_BYTES,
        encoded_storage_bound=2*ENCODED_BYTES+16*samples+4*encoded,
        fixed_copy_bound=sum(t['bytes'] for t in terms), terms=terms,
        scope='declared live host/TX queue, buffer, IPC and converter storage; conservative object/capacity slack; excludes GC-uncollected garbage, runtime baseline, fixed native RX/static arrays and process RSS')


def passing(path, required):
    cases = ET.parse(path).findall('.//testcase')
    if not required <= {c.attrib['name'].split('[')[0] for c in cases} or any(list(c) for c in cases):
        raise ValueError('managed storage regression evidence incomplete')


def run(out, pure, native):
    from ardop.sources import validate
    record = validate('m0lte')
    passing(pure, {'test_m0lte_capacity_is_shared', 'test_m0lte_capacity_rejects_before_copy',
                   'test_m0lte_combined_witnesses', 'test_m0lte_storage_budget',
                   'test_wire_limit_before_serialization_growth', 'test_pcm_block_limit_precedes_native_and_converter',
                   'test_pending_charges_large_integer_owners_before_append'})
    passing(native, {'test_m0lte_managed_bounds', 'test_native_queue_pending_retirement_and_frozen_observation'})
    out = Path(out).resolve()
    audit = audit_source(record)
    audit['native_tests'] = dict(path=str(Path(native).resolve()), sha256=sha256(native))
    audit_path = out.with_name('m0lte-native-storage-audit.json')
    write_receipt(audit_path, audit)
    result = budget(audit) | dict(binding=record['binding'], tests_passed=True,
        native_audit=dict(path=str(audit_path), sha256=sha256(audit_path)),
        native_tests=audit['native_tests'],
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
