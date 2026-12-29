# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Measure native synchronous round demand without changing policy or admission."""
import itertools
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys

from interop_kit import sha256, write_receipt
from single_impl.sources import fetch, pins
from throughput_demand import COVERAGE, REFERENCE, check, produced, read_capture, write_capture
from throughput_workload import CHUNK, HIGH, LOW

KIT = 'mercury'
KEY = ('bandwidth', 'floor', 'piece', 'level', 'loss_percent', 'available')
BOUNDS = (LOW+1, LOW+CHUNK, HIGH, REFERENCE)


def cases(inventory):
    """Every round the native inventory enables, at each host bound."""
    low, high = inventory['pieces']
    return {(int(bw), floor, piece, level, loss, available)
            for bw, floors in inventory['floors'].items() for floor in floors
            for piece, level, loss, available in itertools.product(
                range(low, high+1), range(inventory['levels']), (0, 10), BOUNDS)}


def assess(header, rows):
    expected = cases(header['inventory'])
    indexed = {tuple(row[k] for k in KEY): row for row in rows}
    if len(rows) != len(expected) or set(indexed) != expected:
        raise ValueError('native round-demand inventory differs')
    shortened = []
    for key, row in indexed.items():
        values = [row[k] for k in (*KEY, 'mode', 'requested_frames', 'frames', 'consumed',
                                  'retained', 'reads', 'largest_read')]
        if (any(type(v) is not int for v in values)
                or not 0 < row['consumed'] == row['retained'] <= row['available']
                or not 1 <= row['frames'] <= row['requested_frames'] <= 15
                or not 1 <= row['reads'] <= 8
                or not 0 < row['largest_read'] <= min(2300, row['consumed'])):
            raise ValueError('native round-demand accounting differs')
        reference = indexed[(*key[:-1], REFERENCE)]
        if row['requested_frames'] != reference['requested_frames'] or row['mode'] != reference['mode']:
            raise ValueError('requested round differs across host bounds')
        if row['frames'] < reference['frames']:
            shortened.append(dict(bounded=row, reference=reference))
    maximum = max(r['consumed'] for r in rows if r['available'] == REFERENCE)
    high_shortened = [r for r in shortened if r['bounded']['available'] == HIGH]
    overflow = maximum > HIGH
    return dict(schema='hfinterop.mercury-round-demand/4',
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


def native_axes():
    """The ladder levels and piece sizes the pinned carousel defines."""
    text = (fetch(KIT, offline=True)/'datalink_arq/carousel.h').read_text()
    value = {name: int(re.search(rf'^#define {name}\s+(\d+)', text, re.M)[1])
             for name in ('CAR_NLEVELS', 'CAR_PIECE_FLOOR', 'CAR_PIECE')}
    return dict(levels=value['CAR_NLEVELS'], pieces=[value['CAR_PIECE_FLOOR'], value['CAR_PIECE']])


def measured(header, rows):
    try:
        native = native_axes()
    except RuntimeError as exc:
        raise ValueError(f'pinned carousel unavailable: {exc}') from None
    if {k: header['inventory'][k] for k in ('levels', 'pieces')} != native:
        raise ValueError('native round-demand inventory differs from the pinned carousel')
    result = assess(header, rows)
    return result['maximum_synchronous_read_bytes'], [result['reason_code']] if result['reason_code'] else []


def uncovered(modes, setting, rows):
    """Ladder modes the admission enables at the setting; each ladder mode's shapes include NAV."""
    ladder = {m['shape']['mode'] for m in modes or () if m['shape']['nav'] == 1}
    found = {row['mode'] for row in rows if setting is None or row['bandwidth'] == int(setting)}
    return [f'{mode} at {setting} Hz' for mode in sorted(ladder - found)]


def validate(evidence, descriptor=None, setting=None, modes=None, protocol=None):
    return check(evidence, KIT, descriptor, lambda d: d['source_receipt']['native']['sources'][KIT], measured,
                 lambda header, rows: uncovered(modes, setting, rows))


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
    for name in ('capture', 'replay'):
        with (out/(name+'.stderr')).open('xb') as log:
            inventory, *rows = subprocess.run([str(executable), str(LOW), str(HIGH)], stdout=subprocess.PIPE,
                                              stderr=log, check=True, timeout=60).stdout.splitlines()
        write_capture(out/(name+'.jsonl'), dict(kit=KIT, implementation=pins()[KIT], inventory=json.loads(inventory)),
                      map(json.loads, rows))
    if (out/'capture.jsonl').read_bytes() != (out/'replay.jsonl').read_bytes():
        raise RuntimeError('native round-demand replay differs')
    result = assess(*read_capture(out/'capture.jsonl'))
    evidence = produced(KIT, out/'capture.jsonl', out/'replay.jsonl', result['maximum_synchronous_read_bytes'],
                        'incomplete' if result['reason_code'] else COVERAGE)
    result.update(source_pin=pins()[KIT], fixture_sha256=sha256(fixture),
                  executable_sha256=sha256(executable), compile_argv=argv,
                  compiler=subprocess.check_output([cc, '--version'], text=True),
                  platform=platform.platform(), repeated_identically=True,
                  capture_sha256=evidence['capture']['sha256'], native_round_demand=evidence)
    write_receipt(out/'round-demand.json', result)
    return result


if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit('usage: python -m mercury.round_demand OUTPUT')
    result = probe(sys.argv[1])
    print(json.dumps({k: v for k, v in result.items() if k not in ('rows', 'shortened_rounds')}, indent=2))
    raise SystemExit(2 if result['status'] != 'high-limit-covers-native-rounds' else 0)
