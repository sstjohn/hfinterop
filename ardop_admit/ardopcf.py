# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""ardopcf frozen-gain feasibility probe; this does not issue admissions.

    python -m ardop_admit.ardopcf render OUT DEMAND... --only 0x48,0x49,0x23
"""
import argparse
import ctypes as C
import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import numpy as np
from interop_kit import sha256, write_receipt
from ardop.native import command_capacity as bridge_command_limit
from ardop_admit import HERE, bus, files, read
from throughput_fixtures import SEEDS, level_errors, payload, retain, setting_calibration

KIT = 'ardopcf'
NAMES = ('ARDOPC ARDOPCommon ardopSampleArrays ARQ BusyDetect FEC FFT HostInterface Locator Modulate '
         'Packed6 RXO sdft SoundInput StationId txframe wav noise').split()
BRIDGE = HERE.parent/'ardop/ardopcf/bridge.c'


def control_commands():
    """One native TXFRAME per control type; ACK/NAK quality q encodes type q/2-19."""
    yield from (f'TXFRAME DataNAK {2*(k+19)}' for k in range(32))
    yield from (f'TXFRAME DataACK {2*(k+19)}' for k in range(32))
    yield from ('TXFRAME BREAK', 'TXFRAME IDLE', 'TXFRAME DISC', 'TXFRAME END', 'TXFRAME ConRejBusy',
                'TXFRAME ConRejBW', 'TXFRAME IDFrame', 'TXFRAME PingAck', 'TXFRAME Ping N0BBB')
    yield from (f'TXFRAME ConReq{bw} N0BBB' for bw in ('200F', '500F', '1000F', '2000F', '200M', '500M', '1000M', '2000M'))
    yield from (f'TXFRAME ConAck{bw}' for bw in (200, 500, 1000, 2000))


def geometry(lib, ft):
    odd, car, baud, data, rs = (C.c_int() for _ in range(5))
    mod, name, quality = C.create_string_buffer(16), C.create_string_buffer(64), C.c_ubyte()
    lib.FrameInfo.restype = C.c_int
    if not lib.FrameInfo(C.c_ubyte(ft), C.byref(odd), C.byref(car), mod, C.byref(baud), C.byref(data), C.byref(rs),
                         C.byref(quality), name):
        raise ValueError(f'native FrameInfo rejects 0x{ft:02x}')
    return dict(name=name.value.decode(), modulation=mod.value.decode(), carriers=car.value, baud=baud.value,
                data_bytes=data.value, rs_bytes=rs.value)


def build(record, out):
    source = Path(record['source_copy'])
    src = ([source/'src/common'/f'{n}.c' for n in NAMES]+[source/'lib/rockliff/rrs.c',
           HERE.parent/'ardop/ardopcf/platform.c', HERE.parent/'ardop/ardopcf/display.c', HERE/'ardopcf.c'])
    flags = [f for f in record['build_flags'] if f not in ('-shared', '-fPIC')]
    binary = out/'reference-bin'
    subprocess.run([record['toolchain']['path'], *flags, *map(str, src), '-lm', '-o', str(binary)], check=True)
    return binary


def reference(binary, jobs, directory):
    lines = ''.join(f"{directory/f'{i:04d}.pcm16le'}\t{job['command']}\n" for i, job in enumerate(jobs))
    proc = subprocess.run([str(binary)], input=lines, capture_output=True, text=True, check=True, timeout=600)
    rows = proc.stdout.splitlines()
    if len(rows) != len(jobs) or 'none' in rows:
        raise ValueError('native reference did not transmit every fixture command')
    return [(int(row.split()[0], 16), directory/f'{i:04d}.pcm16le') for i, row in enumerate(rows)]


def readback(station, setting, at):
    """Runner initial commands, then native queries; replies are the evidence."""
    station.events()
    for command in ('MYCALL N0CALL', 'PROTOCOLMODE ARQ', 'LISTEN TRUE', f'ARQBW {setting}FORCED', 'ARQTIMEOUT 120',
                    'MYCALL', 'PROTOCOLMODE', 'LISTEN', 'ARQBW', 'ARQTIMEOUT', 'BUSYBLOCK', 'BUSYDET'):
        station.host(command, at)
    return [e for e in station.events() if e.startswith('CMD ')]


def render(out, demands, only=None, *, candidate_setting=None):
    from sweep_backends import resolve
    from ardop.native import ArdopB
    from ardop.demand_capture import read_capture, validate as validate_demand
    from ardop.demand_inventory import inventory
    if candidate_setting is None and len(demands) != 1:
        raise ValueError('one setting per frozen-gain probe required')
    if candidate_setting is not None:
        from ardop.sources import validate
        if demands or candidate_setting not in (200, 500, 1000, 2000):
            raise ValueError('candidate probe requires one native setting and no demand receipts')
        record = validate(KIT, require_enabled=False)
        descriptor, level_path, level = None, None, None
    else:
        descriptor = resolve('ardop1', KIT, 'native-host-parser')
        if descriptor.get('status') != 'ready':
            raise ValueError(descriptor.get('reason') or 'endpoint is not ready')
        record = descriptor['source_receipt']
        level_path = Path(record['fidelity_path']).parent/'level.json'
        level = read(level_path)
    artifact = next(iter(record['artifacts']))
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    for d in ('fixtures', 'reference', 'calibration'):
        (out/d).mkdir()
    station = ArdopB(artifact)
    inventories = {}
    if candidate_setting is not None:
        inventories[candidate_setting] = inventory(KIT, candidate_setting, record['source_copy'])
    for path in demands:
        receipt = read(path)
        modes = read_capture(receipt['capture']['path'])[0]['modes']
        if modes != inventory(KIT, receipt['setting_hz'], record['source_copy']):
            raise ValueError('capture inventory differs from native frame types')
        errors = validate_demand(receipt, descriptor, receipt['setting_hz'], modes)
        if errors:
            raise ValueError('; '.join(errors))
        inventories[receipt['setting_hz']] = modes
    setting = next(iter(inventories))
    ids = sorted({m['id'] for modes in inventories.values() for m in modes}, key=lambda i: int(i, 16))
    if only and not only <= set(ids):
        raise ValueError('requested modes outside supplied inventories: '+', '.join(sorted(only-set(ids))))
    shapes = {i: geometry(station.lib, int(i, 16)) for i in ids}
    kinds = {m['id']: m['kind'] for modes in inventories.values() for m in modes}
    jobs = []
    for i in ids:
        if kinds[i] != 'data':
            continue
        size = shapes[i]['carriers']*shapes[i]['data_bytes']
        for seed in SEEDS['data']:
            blob = payload(seed, size)
            jobs.append(dict(mode=i, seed=seed, payload_bytes=size, payload_sha256=hashlib.sha256(blob).hexdigest(),
                             command=f"TXFRAME {shapes[i]['name']} {blob.hex()}"))
    jobs += [dict(mode=None, seed=0, payload_bytes=0, command=c) for c in control_commands()]
    if only:
        jobs = [j for j in jobs if j['mode'] in only or j['mode'] is None]
    rendered = reference(build(record, out), jobs, out/'reference')
    for job, (ft, path) in zip(jobs, rendered):
        mode = f'0x{ft:02x}'
        if job['mode'] not in (None, mode) or (job['mode'] is None and kinds.get(mode) != 'control'):
            raise ValueError(f"native frame type differs: {job['command'][:40]} -> {mode}")
    calibration = setting_calibration(out/'calibration', setting,
        ((f'0x{ft:02x}', j['seed'], bus(np.fromfile(path, '<i2')/32768, 1))
         for j, (ft, path) in zip(jobs, rendered) if not only or f'0x{ft:02x}' in only), inventories[setting])
    gain = calibration['gain']
    limit = bridge_command_limit(station.lib)
    station.host('MYCALL N0AAA', 0)
    station.events()
    at, rows, events, seen = 0, [], {}, set()
    for job, (ft, path) in zip(jobs, rendered):
        mode = f'0x{ft:02x}'
        if job['mode'] not in (None, mode) or (job['mode'] is None and kinds.get(mode) != 'control'):
            raise ValueError(f"native frame type differs: {job['command'][:40]} -> {mode}")
        if (mode, job['seed']) in seen:
            raise ValueError('duplicate native fixture: '+mode)
        seen.add((mode, job['seed']))
        if only and mode not in only:
            continue
        native = np.fromfile(path, '<i2')
        if len(job['command']) >= limit:
            equal = f'host command of {len(job["command"])} bytes exceeds the adapter bridge command[{limit}]'
        else:
            station.host(job['command'], at)
            emitted = station.events()
            due = station.next_event()
            if due is None:
                raise ValueError('adapter did not transmit: '+job['command'][:40])
            candidate = station.output(due//4-at//4)
            ft_candidate = station.frame_type()
            station.complete(due)
            emitted += station.events()
            at = due
            equal = bool(ft_candidate == ft and np.array_equal(np.rint(candidate*32768).astype('<i2'), native))
            events.setdefault(mode, set()).update(e for e in emitted if e.startswith('TX '))
        rows.append(retain(out/'fixtures', mode, job['seed'], job['payload_bytes'], bus(native/32768, 1) * gain,
                           native_complete_burst=True, frame_type=ft, native_samples=len(native), native_sha256=sha256(path), gain=gain,
                           adapter_equal=equal, payload_sha256=job.get('payload_sha256')))
        print(f"{mode} seed={job['seed']} peak={rows[-1]['peak_db']:+.4f} dB "
              f"RMS offset={rows[-1]['level_db']:+.4f} dB equal={equal}", flush=True)
    covered = {r['mode'] for r in rows}
    missing = [i for i in ids if i not in covered and (not only or i in only)]
    lines = {str(s): readback(station, s, at) for s in sorted(inventories)}
    result = dict(schema='hfinterop.ardop-tx-fixtures/2', kit=KIT, binding=record['binding'], setting_hz=setting,
                  calibration=calibration,
                  bus_scope='frozen setting scalar after the bus converter; installed-worker witness required',
                  artifact=dict(path=artifact, sha256=sha256(artifact)),
                  qualification_scope=('candidate-native-probe; fidelity/demand unproved' if candidate_setting is not None
                                       else 'fidelity/demand-validated feasibility'),
                  level=(dict(path=str(level_path), sha256=sha256(level_path), policy=level['policy']) if level else None),
                  tooling=files(HERE/'__init__.py', HERE/'ardopcf.c', Path(__file__), HERE.parent/'throughput_fixtures.py',
                                HERE.parent/'throughput_admission.py'),
                  reference_binary_sha256=sha256(out/'reference-bin'), bridge_command_bytes=limit,
                  geometry=shapes, inventories={str(k): v for k, v in inventories.items()},
                  events={k: sorted(v) for k, v in events.items()}, readback=lines,
                  missing_modes=missing, level_errors=level_errors(rows, inventories[setting]), fixtures=rows)
    write_receipt(out/'fixtures.json', result)
    assessment(out, result)
    return result


def assessment(out, result):
    """Retain gate failures separately from any admission claim."""
    rows = result['fixtures']
    kinds = {m['id']: m['kind'] for m in result['inventories'][str(result['setting_hz'])]}
    failures = [dict(mode=r['mode'], fixture_seed=r['fixture_seed'], evidence=r['adapter_equal'])
                for r in rows if r['adapter_equal'] is not True]
    gates = ([] if not failures else ['maximum-payload native/adapter equality unproved'])
    if result['level_errors']:
        gates.append('PEP ceiling')
    if result['missing_modes']:
        gates.append('native inventory coverage')
    write_receipt(out/'assessment.json', dict(schema='hfinterop.ardop-pep-assessment/1', admission=False,
        setting_hz=result['setting_hz'], policy=result['calibration']['policy'],
        fixture_receipt=dict(path=str((out/'fixtures.json').resolve()), sha256=sha256(out/'fixtures.json')),
        fixture_count=len(rows), data_fixtures=sum(kinds[r['mode']] == 'data' for r in rows),
        control_fixtures=sum(kinds[r['mode']] == 'control' for r in rows),
        maximum_payload=max(r['payload_bytes'] for r in rows), gain=result['calibration']['gain'],
        peak_offset_range_db=[min(r['peak_db'] for r in rows), max(r['peak_db'] for r in rows)],
        peak_shortfall_range_db=[min(r['peak_shortfall_db'] for r in rows), max(r['peak_shortfall_db'] for r in rows)],
        rms_offset_range_db=[min(r['level_db'] for r in rows), max(r['level_db'] for r in rows)],
        native_equal=len(rows)-len(failures), equality_failures=failures, failed_gates=gates,
        level_errors=result['level_errors'], missing_modes=result['missing_modes']))
    fields = ['mode', 'kind', 'fixture_seed', 'payload_bytes', 'gain', 'peak', 'peak_db', 'peak_shortfall_db',
              'rms', 'level_db', 'width_hz', 'adapter_equal']
    with (out/'levels.csv').open('x') as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        writer.writerows(dict(r, kind=kinds[r['mode']]) for r in rows)
    for name, digest in result['tooling'].items():
        source = Path(name)
        target = out/'tooling'/source.relative_to(HERE.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if sha256(target) != digest:
            raise ValueError('tooling changed during capture')


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='verb', required=True)
    r = sub.add_parser('render')
    r.add_argument('out', type=Path)
    r.add_argument('demand', type=Path, nargs='+')
    r.add_argument('--only', type=lambda s: set(s.split(',')))
    c = sub.add_parser('candidate', help='standalone native feasibility; never enables a build or issues admission')
    c.add_argument('out', type=Path)
    c.add_argument('--bandwidth', type=int, choices=(200, 500, 1000, 2000), required=True)
    args = p.parse_args(argv)
    if args.verb in ('render', 'candidate'):
        result = (render(args.out, [], candidate_setting=args.bandwidth) if args.verb == 'candidate'
                  else render(args.out, args.demand, args.only))
        print(json.dumps(dict(fixtures=len(result['fixtures']), missing=result['missing_modes'],
                              level_errors=result['level_errors'])))
        return 2 if (result['level_errors'] or result['missing_modes'] or
                     any(f['adapter_equal'] is not True for f in result['fixtures'])) else 0


if __name__ == '__main__':
    sys.exit(main())
