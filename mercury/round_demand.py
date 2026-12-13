# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Measure native synchronous round demand without changing policy or admission."""
import itertools
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

from interop_kit import sha256, write_receipt
from single_impl.sources import fetch, pins
from throughput_workload import CHUNK, HIGH, LOW

CASES = tuple(itertools.product((500, 2300, 2750), (23, 24), range(7),
                                (0, 10), (LOW+1, LOW+CHUNK, HIGH, 65536)))


def assess(rows):
    keys = ('bandwidth', 'piece', 'level', 'loss_percent', 'available')
    indexed = {tuple(row[k] for k in keys): row for row in rows}
    if len(rows) != len(CASES) or set(indexed) != set(CASES):
        raise ValueError('native round-demand inventory differs')
    shortened = []
    for key, row in indexed.items():
        values = [row[k] for k in (*keys, 'requested_frames', 'frames', 'consumed',
                                  'retained', 'reads', 'largest_read')]
        if (any(type(v) is not int for v in values)
                or not 0 < row['consumed'] == row['retained'] <= row['available']
                or not 1 <= row['frames'] <= row['requested_frames'] <= 15
                or not 1 <= row['reads'] <= 8
                or not 0 < row['largest_read'] <= min(2300, row['consumed'])):
            raise ValueError('native round-demand accounting differs')
        reference = indexed[(*key[:-1], 65536)]
        if row['requested_frames'] != reference['requested_frames']:
            raise ValueError('requested round differs across host bounds')
        if row['frames'] < reference['frames']:
            shortened.append(dict(bounded=row, reference=reference))
    maximum = max(r['consumed'] for r in rows if r['available'] == 65536)
    high_shortened = [r for r in shortened if r['bounded']['available'] == HIGH]
    overflow = maximum > HIGH
    return dict(schema='hfinterop.mercury-round-demand/3',
                status=('harness-defect' if overflow or high_shortened else
                        'high-limit-covers-native-rounds'),
                reason_code=('host-queue-demand-exceeded' if overflow else
                             'host-queue-round-shortened' if high_shortened else
                             None),
                high_watermark_covers_measured_demand=not overflow,
                high_watermark_shortened_rounds=high_shortened,
                chunk=CHUNK, high=HIGH, low_reference=LOW, refill='every-HOST', shortened_rounds=shortened,
                maximum_synchronous_read_bytes=maximum,
                throughput_qualified=False, rows=rows)


def probe(directory):
    if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
        raise RuntimeError('native round-demand probe requires Linux ARM64')
    out = Path(directory); out.mkdir(parents=True, exist_ok=False)
    source = fetch('mercury', offline=True)  # hash-strict pristine pinned source
    cc = shutil.which('cc')
    if not cc: raise RuntimeError('C compiler required')
    fixture = Path(__file__).with_suffix('.c')
    executable = out/'round-demand'
    includes = ('datalink_arq', 'common', 'modem', 'modem/freedv')
    # Function sections discard unrelated entry points; no substituted timing
    # table, codec, carousel policy, clock or native implementation is linked.
    argv = [cc, '-std=gnu11', '-O2', '-ffunction-sections', '-fdata-sections',
            *['-I'+str(source/p) for p in includes], str(fixture),
            str(source/'datalink_arq/arq_protocol.c'),
            str(source/'datalink_arq/rs_erasure.c'),
            '-Wl,--gc-sections', '-lm', '-o', str(executable)]
    with (out/'build.log').open('xb') as log:
        subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=120)
    captures = []
    for name in ('first', 'second'):
        with (out/(name+'.jsonl')).open('xb') as capture, (out/(name+'.stderr')).open('xb') as log:
            subprocess.run([str(executable), str(LOW), str(HIGH)], stdout=capture, stderr=log, check=True, timeout=60)
        captures.append((out/(name+'.jsonl')).read_bytes())
    if captures[0] != captures[1]: raise RuntimeError('native round-demand replay differs')
    result = assess([json.loads(line) for line in captures[0].splitlines()])
    result.update(source_pin=pins()['mercury'], fixture_sha256=sha256(fixture),
                  executable_sha256=sha256(executable), compile_argv=argv,
                  compiler=subprocess.check_output([cc, '--version'], text=True),
                  platform=platform.platform(), repeated_identically=True,
                  capture_sha256=sha256(out/'first.jsonl'))
    result['native_round_demand'] = dict(maximum_bytes=result['maximum_synchronous_read_bytes'],
        coverage='all-enabled-native-rounds/1',
        capture=dict(path=str(out/'first.jsonl'), sha256=sha256(out/'first.jsonl')))
    write_receipt(out/'round-demand.json', result)
    return result


if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit('usage: python -m mercury.round_demand OUTPUT')
    result = probe(sys.argv[1])
    print(json.dumps({k: v for k, v in result.items() if k not in ('rows', 'shortened_rounds')}, indent=2))
    raise SystemExit(2 if result['status'] != 'high-limit-covers-native-rounds' else 0)
