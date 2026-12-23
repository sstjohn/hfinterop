# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Maximum native M0LTE bursts against a pristine-source reference."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

import numpy as np
from interop_kit import sha256, write_receipt
from ardop_admit import HERE, bus, files, read
from ardop_admit.ardopcf import assessment
from ardop.m0lte_capacity import declaration
from throughput_fixtures import SEEDS, payload, retain, setting_calibration, level_errors

MODULATION = dict(Fsk4='4FSK', Psk4='4PSK', Psk8='8PSK', Qam16='16QAM')


def reference(record, jobs, out):
    from ardop.sources import HERE as ADAPTER, cache, verify_source
    source = cache()/'sources/m0lte'
    verify_source('m0lte', source)
    build = out/'reference-build'
    build.mkdir()
    chain = record['toolchain']
    (build/'global.json').write_text(json.dumps(dict(sdk=dict(version=chain['sdk'], rollForward='disable'))))
    project = (ADAPTER/'m0lte/Adapter.csproj.in').read_text()
    project = project.replace('@ADAPTER@/Program.cs', str(HERE/'M0lteReference.cs'))
    project = project.replace('@SOURCE@', str(source)).replace('@ADAPTER@', str(ADAPTER/'m0lte'))
    (build/'Adapter.csproj').write_text(project.replace('net10.0', chain['framework']))
    (build/'packages.lock.json').write_text(json.dumps(chain['lock']))
    env = dict(os.environ, DOTNET_CLI_HOME=str(build/'home'), NUGET_PACKAGES=str(build/'packages'),
               DOTNET_CLI_TELEMETRY_OPTOUT='1', DOTNET_NOLOGO='1')
    commands = [[chain['path'], 'restore', 'Adapter.csproj', '--source', str(cache()/'nuget'), '--locked-mode'],
                [chain['path'], 'build', 'Adapter.csproj', '--no-restore', '-c', 'Release', '-m:1',
                 '-p:BuildInParallel=false', '-p:UseSharedCompilation=false', '--disable-build-servers']]
    with (out/'reference-build.log').open('x') as log:
        for command in commands:
            subprocess.run(command, cwd=build, env=env, stdout=log, stderr=log, check=True, timeout=300)
    path = out/'reference-jobs.json'
    write_receipt(path, jobs)
    binary = build/f"bin/Release/{chain['framework']}/hfinterop-ardop.dll"
    with (out/'reference.jsonl').open('x') as log, (out/'reference.log').open('x') as errors:
        subprocess.run([chain['path'], str(binary), str(path)], env=env, stdout=log, stderr=errors,
                       check=True, timeout=600)
    rows = [json.loads(line) for line in (out/'reference.jsonl').read_text().splitlines()]
    if len(rows) != len(jobs) or any(r['frame'] != j['frame'] for r, j in zip(rows, jobs)):
        raise ValueError('native reference fixture inventory differs')
    return rows, binary


def candidate(record, job, samples, log):
    from ardop.ipc import Process
    artifact = next(p for p in record['artifacts'] if p.endswith('/hfinterop-ardop.dll'))
    process = Process([record['toolchain']['path'], artifact], log)
    audio, events, at = [], [], 0
    try:
        reply, _ = process.request(dict(op='admit-fixture', frame=job['frame'], hex=job['hex']))
        events.extend(reply['events'])
        if f'FIXTURE {samples}' not in events:
            raise ValueError('native transmit boundary differs')
        while at < samples*4:
            n = min(480, samples*4-at)
            reply, raw = process.request(dict(op='pull', n=n), size=n*2)
            events.extend(reply['events'])
            audio.append(np.frombuffer(raw, '<f8'))
            at += n
            reply, _ = process.request(dict(op='barrier', at=at, n=n, host=[]), bytes(n*8))
            events.extend(reply['events'])
        keys = sorted({e for e in events if e.startswith(('TX ', 'TXBEGIN '))})
        if keys != [f"TX {job['frame']:02x}", f"TXBEGIN {job['frame']:02x}"]:
            raise ValueError('native emission event coverage differs')
        actual = np.concatenate(audio)
        capture = log.with_suffix('.f64le')
        with capture.open('xb') as output:
            output.write(actual.astype('<f8').tobytes())
        write_receipt(log.with_suffix('.events.json'), events)
        return actual, keys
    finally:
        process.close_checked()


def readback(record, setting, log):
    from ardop.ipc import Process
    artifact = next(p for p in record['artifacts'] if p.endswith('/hfinterop-ardop.dll'))
    process = Process([record['toolchain']['path'], artifact], log)
    try:
        commands = ['MYCALL N0AAA', 'PROTOCOLMODE ARQ', 'LISTEN TRUE', f'ARQBW {setting}FORCED',
                    'ARQTIMEOUT 120', 'MYCALL', 'PROTOCOLMODE', 'LISTEN', 'ARQBW', 'ARQTIMEOUT', 'BUSYBLOCK']
        reply, _ = process.request(dict(op='barrier', at=0, n=0,
            host=[dict(kind='command', hex=c.encode('ascii').hex()) for c in commands]))
        lines = reply['events']
        if any('FAULT' in line for line in lines):
            raise ValueError('native controls readback failed')
        return [e for e in lines if e.startswith('CMD ')]
    finally:
        process.close_checked()


def render(out, demand_path):
    from sweep_backends import resolve
    from ardop.demand_capture import read_capture, validate
    from ardop.demand_inventory import inventory
    descriptor = resolve('ardop1', 'm0lte', 'native-host-parser')
    if descriptor.get('status') != 'ready':
        raise ValueError(descriptor.get('reason') or 'M0LTE endpoint is not ready')
    record = descriptor['source_receipt']
    demand = read(demand_path)
    setting = demand['setting_hz']
    modes = read_capture(demand['capture']['path'])[0]['modes']
    errors = validate(demand, descriptor, setting, modes)
    if errors or modes != inventory('m0lte', setting, record['source_copy']):
        raise ValueError('; '.join(errors) or 'native inventory differs')
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    for name in ('reference', 'fixtures', 'calibration', 'candidate'):
        (out/name).mkdir()
    jobs = []
    for mode in modes:
        for seed in SEEDS[mode['kind']]:
            count = mode['setup_frame_bytes'] if mode['kind'] == 'data' else 0
            blob = payload(seed, count) if count else b''
            jobs.append(dict(mode=mode['id'], frame=mode['native_type'], seed=seed, payload_bytes=count,
                             hex=blob.hex(), path=str(out/'reference'/f'{len(jobs):04d}.pcm16le')))
    references, binary = reference(record, jobs, out)
    geometry, raw, events = {}, [], {}
    for j, r in zip(jobs, references):
        geometry[j['mode']] = {k: r[k] for k in ('name', 'carriers', 'baud', 'data_bytes', 'rs_bytes')}
        geometry[j['mode']]['modulation'] = MODULATION[r['modulation']]
        maximum = r['carriers']*r['data_bytes'] if j['payload_bytes'] else 0
        native = np.fromfile(j['path'], '<i2')
        if maximum != j['payload_bytes'] or len(native) != r['samples'] or not len(native):
            raise ValueError('native maximum payload or sample boundary differs')
        actual, emitted = candidate(record, j, len(native), out/'candidate'/f"{j['mode']}-{j['seed']}.log")
        equal = bool(np.array_equal(actual, native/32768))
        events.setdefault(j['mode'], set()).update(emitted)
        raw.append((j, native, equal))
    calibration = setting_calibration(out/'calibration', setting,
        ((j['mode'], j['seed'], bus(native/32768, 1)) for j, native, _ in raw), modes)
    gain = calibration['gain']
    rows = [retain(out/'fixtures', j['mode'], j['seed'], j['payload_bytes'], bus(native/32768, 1)*gain,
                   native_complete_burst=True, frame_type=j['frame'], native_samples=len(native),
                   native_sha256=sha256(j['path']), gain=gain, adapter_equal=equal,
                   native_capture=dict(path=j['path'], sha256=sha256(j['path'])),
                   adapter_capture=dict(path=str(out/'candidate'/f"{j['mode']}-{j['seed']}.f64le"),
                                        sha256=sha256(out/'candidate'/f"{j['mode']}-{j['seed']}.f64le")),
                   payload_sha256=hashlib.sha256(bytes.fromhex(j['hex'])).hexdigest()) for j, native, equal in raw]
    artifact = next(p for p in record['artifacts'] if p.endswith('/hfinterop-ardop.dll'))
    result = dict(schema='hfinterop.ardop-tx-fixtures/2', kit='m0lte', binding=record['binding'], setting_hz=setting,
        capacity=declaration(), calibration=calibration, artifact=dict(path=artifact, sha256=sha256(artifact)),
        bus_scope='frozen setting scalar after bus conversion; installed-worker witness required',
        qualification_scope='fidelity/demand-validated feasibility',
        tooling=files(HERE/'__init__.py', Path(__file__), HERE/'M0lteReference.cs', HERE/'ardopcf.py',
                      HERE.parent/'ardop/m0lte/Frames.cs', HERE.parent/'throughput_fixtures.py',
                      HERE.parent/'throughput_admission.py'), reference_binary_sha256=sha256(binary),
        geometry=geometry, inventories={str(setting): modes}, events={k: sorted(v) for k, v in events.items()},
        readback={str(setting): readback(record, setting, out/'readback.log')},
        missing_modes=[], level_errors=level_errors(rows, modes), fixtures=rows)
    write_receipt(out/'fixtures.json', result)
    assessment(out, result)
    if result['level_errors'] or any(r['adapter_equal'] is not True for r in rows):
        raise ValueError('maximum-payload equality or PEP ceiling failed; see assessment.json')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('verb', choices=['render'])
    parser.add_argument('out', type=Path)
    parser.add_argument('demand', type=Path)
    args = parser.parse_args()
    render(args.out, args.demand)


if __name__ == '__main__':
    main()
