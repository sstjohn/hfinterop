# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned Besra maximum bursts through native render_frame and Modem.send."""
import argparse
import hashlib
from pathlib import Path

import numpy as np
from ardop.besra import Besra, assert_burst_off
from ardop.besra_demand_support import inventory
from ardop_admit import HERE, bus, files, read
from ardop_admit.ardopcf import assessment
from interop_kit import sha256, write_receipt
from throughput_fixtures import SEEDS, payload, retain, setting_calibration, level_errors


def defaults(station):
    # An opt-in parameter is compatible only while all native burst hooks are off.
    import inspect
    parameters = inspect.signature(type(station.modem)).parameters
    assert_burst_off(station.modem)
    if station.modem._start_threaded or station.modem._cwid != 'FALSE':
        raise ValueError('Besra passive/default identification configuration differs')
    return dict(burst=False, burst_basis=('native option and hooks verified off' if 'burst' in parameters
                                         else 'pinned constructor has no burst option'),
                threaded=False, cwid=station.modem._cwid,
                leader_ms=station.modem._leader_ms, trailer_ms=station.modem._trailer_ms,
                drive=station.modem._drivelevel)


def readback(station, setting):
    station.events()
    for command in ('MYCALL N0AAA', 'PROTOCOLMODE ARQ', 'LISTEN TRUE', f'ARQBW {setting}FORCED',
                    'ARQTIMEOUT 120', 'MYCALL', 'PROTOCOLMODE', 'LISTEN', 'ARQBW', 'ARQTIMEOUT',
                    'BUSYBLOCK', 'CWID'):
        station.host(command, 0)
    lines = station.events()
    if any('FAULT' in line for line in lines):
        raise ValueError('Besra native control readback failed: '+repr(lines))
    return lines


def control_payload(fd):
    from hfmodem.besra.frame import callsign
    if fd.name.startswith('ConAck'):
        return bytes([24])*3
    if fd.name.startswith('ConReq'):
        return callsign.pack_callsign('N0AAA') + callsign.pack_callsign('N0BBB')
    if fd.name == 'IDFrame':
        return callsign.pack_callsign('N0AAA') + callsign.packed6_encode('NO-GS')
    return b''


def capture(out, root, setting):
    """Standalone source/PCM diagnostic; no endpoint qualification is asserted here."""
    modes = inventory(root, setting)
    station = Besra(root)
    config = defaults(station)
    capacity = station.modem._session.host_buffer_limit
    from hfmodem.besra.frame.frame import FRAMES
    from hfmodem.besra.phy.modulator import render_frame
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    for name in ('reference', 'candidate', 'fixtures', 'calibration'):
        (out/name).mkdir()
    geometry, jobs, events = {}, [], {}
    for mode in modes:
        ft = mode['native_type']
        fd = FRAMES[ft]
        geometry[mode['id']] = dict(name=fd.name, modulation=fd.mod.value, carriers=fd.carriers,
                                    baud=fd.baud, data_bytes=fd.k, rs_bytes=fd.r)
        maximum = fd.net_payload if mode['kind'] == 'data' else 0
        if maximum != mode.get('setup_frame_bytes', 0):
            raise ValueError('Besra native maximum payload differs')
        for seed in SEEDS[mode['kind']]:
            blob = payload(seed, maximum) if maximum else control_payload(fd)
            native = render_frame(ft, payload=blob, session_id=0xff if fd.forces_session else 0x42,
                                  leader_ms=config['leader_ms'], trailer_ms=config['trailer_ms'])
            candidate = Besra(root)
            candidate.events()
            candidate.fixture(ft, blob)
            due = candidate.next_event()
            if not len(native) or due != len(native)*4 or len(candidate.tx.frames) != 1:
                raise ValueError('Besra complete native emission boundary differs')
            actual = candidate.output(len(native))
            candidate.complete(due)
            emitted = candidate.events()
            keys = [e for e in emitted if e.startswith('TXFAMILY ')]
            if keys != ['TXFAMILY '+fd.name] or candidate.next_event() is not None:
                raise ValueError('Besra native emission coverage differs')
            name = f"{mode['id']}-{seed}"
            reference, adapted = out/'reference'/f'{name}.pcm16le', out/'candidate'/f'{name}.f64le'
            native.astype('<i2').tofile(reference)
            actual.astype('<f8').tofile(adapted)
            write_receipt(out/'candidate'/f'{name}.events.json', emitted)
            events[mode['id']] = keys
            jobs.append(dict(mode=mode['id'], seed=seed, maximum=maximum, frame=ft,
                native_samples=len(native), adapter_equal=bool(np.array_equal(actual, native/32768)),
                native_capture=dict(path=str(reference), sha256=sha256(reference)),
                adapter_capture=dict(path=str(adapted), sha256=sha256(adapted)),
                payload_sha256=hashlib.sha256(blob).hexdigest()))
    calibration = setting_calibration(out/'calibration', setting,
        ((j['mode'], j['seed'], bus(np.fromfile(j['native_capture']['path'], '<i2')/32768, 1))
         for j in jobs), modes)
    gain = calibration['gain']
    rows = [retain(out/'fixtures', j['mode'], j['seed'], j['maximum'],
                   bus(np.fromfile(j['native_capture']['path'], '<i2')/32768, 1)*gain,
                   native_complete_burst=True, frame_type=j['frame'], native_samples=j['native_samples'],
                   gain=gain, adapter_equal=j['adapter_equal'], native_capture=j['native_capture'],
                   adapter_capture=j['adapter_capture'], native_sha256=j['native_capture']['sha256'],
                   payload_sha256=j['payload_sha256']) for j in jobs]
    result = dict(kit='besra', setting_hz=setting, native_capacity=capacity,
        native_configuration=config, calibration=calibration, geometry=geometry,
        inventories={str(setting): modes}, events=events, readback={str(setting): readback(station, setting)},
        missing_modes=[], level_errors=level_errors(rows, modes), fixtures=rows,
        qualification_scope='standalone pinned-source PCM diagnostic; no endpoint admission')
    write_receipt(out/'capture.json', result)
    if result['level_errors'] or any(r['adapter_equal'] is not True for r in rows):
        raise ValueError('Besra maximum-payload equality or PEP ceiling failed')
    return result


def render(out, demand_path):
    from sweep_backends import resolve
    from ardop.demand_capture import read_capture, validate
    descriptor = resolve('ardop1', 'besra', 'native-host-parser')
    if descriptor.get('status') != 'ready':
        raise ValueError(descriptor.get('reason') or 'Besra endpoint is not ready')
    record = descriptor['source_receipt']
    demand = read(demand_path)
    modes = read_capture(demand['capture']['path'])[0]['modes']
    errors = validate(demand, descriptor, demand['setting_hz'], modes)
    if errors or modes != inventory(record['source_copy'], demand['setting_hz']):
        raise ValueError('; '.join(errors) or 'native Besra inventory differs')
    result = capture(out, record['source_copy'], demand['setting_hz'])
    artifact = next(iter(record['artifacts']))
    result.update(schema='hfinterop.ardop-tx-fixtures/2', binding=record['binding'],
        artifact=dict(path=artifact, sha256=sha256(artifact)),
        bus_scope='frozen setting scalar after bus conversion; installed-worker witness required',
        qualification_scope='fidelity/demand-validated feasibility',
        tooling=files(Path(__file__), HERE/'__init__.py', HERE/'ardopcf.py',
                      HERE.parent/'throughput_fixtures.py', HERE.parent/'throughput_admission.py'))
    write_receipt(Path(out)/'fixtures.json', result)
    assessment(Path(out), result)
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
