# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Installed-worker feeder witnesses with native admission timestamps."""
import argparse
import json
from pathlib import Path

import numpy as np
from interop_kit import sha256, write_receipt
from interop_sweep import harness_identity
from ardop.contracts import BLOCK
from ardop.host import encode_data, PENDING_LIMIT
from throughput_runner import FlowArdop
from throughput_workload import Feeder, Payload, CHUNK, HIGH

NAMES = ('fastest_no_idle', 'partial_io', 'delayed_admission', 'stopped_retirement')


def start(endpoint, at=0, heard=None):
    for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
        endpoint.stage(stage, at, np.empty(0) if heard is None else heard) if stage == 'RX' else endpoint.stage(stage, at)


def finish(endpoint):
    endpoint.stage('TIMERS', endpoint.now)
    endpoint.barrier(endpoint.now)


def exercise(endpoint, emit, native_bound, maximum):
    start(endpoint)
    for command in endpoint.initial_commands:
        endpoint.command(command, 0)
    feeder = Feeder(Payload('A', HIGH * 8), endpoint, emit, native_bound=native_bound)
    feeder.stage(0, deadline=48000)
    combined = endpoint.native_record_combined()
    if combined:
        finish(endpoint)
        feeder.settle(0)
    if feeder.offered != HIGH or feeder.max_generated != 256:
        raise ValueError('every-HOST fill did not reach HIGH')
    stopped = endpoint.snapshot(0)
    if stopped['host_pending'] != HIGH:
        raise ValueError('native pending credit differs')
    count = feeder.sequence
    for _ in range(32):
        feeder.stage(0, deadline=48000)
        if endpoint.snapshot(0) != stopped or feeder.sequence != count:
            raise ValueError('stopped retirement generated more offers')
    return dict(fastest_no_idle=dict(passed=True, maximum_native_round=maximum, high=HIGH,
                                    every_host=feeder.receipt(), demand_basis='validated HIGH/reference native round equality'),
                stopped_retirement=dict(passed=True, unchanged_stages=32, flow=stopped,
                                        offered=feeder.offered, generated=feeder.max_generated))


def partial(endpoint):
    endpoint.native.process.write_chunk = 1
    start(endpoint)
    blob = bytes(range(256))
    wire = encode_data(blob, 'to-modem')
    before = endpoint.snapshot(0)
    observations = []
    for seq, fragment in enumerate((wire[:1], wire[1:19], wire[19:])):
        reply, _ = endpoint.request(dict(op='host', at=0, host=[dict(at=0, seq=seq, kind='data', hex=fragment.hex())]))
        observations.append(dict(flow=reply['flow'], admissions=reply['host_admissions']))
    combined = endpoint.native_record_combined()
    if combined:
        if any(r['admissions'] for r in observations) or observations[-1]['flow']['admitted'] != before['admitted']:
            raise ValueError('combined native admission preceded settlement')
        reply, _ = endpoint.request(dict(op='stage', stage='TIMERS', at=0))
        observations.append(dict(flow=reply['flow'], admissions=reply['host_admissions']))
        endpoint.barrier(0)
    if (observations[0]['flow']['admitted'] != before['admitted'] or
            observations[1]['flow']['admitted'] != before['admitted'] or
            observations[1]['flow']['host_reserved'] != 17 or
            observations[-1]['flow']['admitted'] - before['admitted'] != len(blob) or
            observations[-1]['flow']['host_reserved'] != 0):
        raise ValueError('partial wire admission differs')
    return dict(passed=True, write_chunk=1, fragments=[1, 18, len(wire)-19], observations=observations)


def delayed(endpoint, emit, native_bound):
    if endpoint.native_record_combined():
        return delayed_combined(endpoint, emit)
    if endpoint.cell['resolved']['endpoints'][0].get('source_receipt', {}).get('kit') == 'besra':
        return delayed_fragmented(endpoint, emit)
    start(endpoint)
    for command in (*endpoint.initial_commands, 'CONNECT'):
        endpoint.command(command, 0)
    finish(endpoint)
    wake = endpoint.next_event
    if wake is None or wake <= 4:
        raise ValueError('connection request did not enter a native wait')
    endpoint.pull_tx(4, 0)
    start(endpoint, 4, np.zeros(4))
    before = endpoint.snapshot(4)
    if (before['native_free'] != 0 or before['host_pending'] or before['native_arq']
            or before['admitted'] or HIGH > native_bound):
        raise ValueError('native wait did not start with empty queues and zero credit')
    payload, offers, admissions = Payload('A', HIGH), [], []
    # Zero native credit correctly stops the feeder; parser deferral needs host ingress.
    for offset in range(0, HIGH, CHUNK):
        blob = payload.read(offset, min(CHUNK, HIGH-offset))
        seq = endpoint.host_sequence
        endpoint.host_sequence += 1
        emit(dict(event='HOST-OFFER', sample=4, sequence=seq, offset=offset, bytes=len(blob)))
        reply, _ = endpoint.request(dict(op='host', at=4, host=[dict(
            at=4, seq=seq, kind='data', hex=encode_data(blob, 'to-modem').hex())]))
        if reply.get('ack') != dict(op='host', at=4, seq=seq):
            raise ValueError('missing delayed host acknowledgement')
        emit(dict(event='HOST-ACK', sample=4, sequence=seq, offset=offset))
        offers.append(dict(submitted_at=4, seq=seq, kind='data', bytes=len(blob)))
        held = reply['flow']
        emit(dict(event='FLOW-OBSERVATION', **held))
        if (reply['host_admissions'] or held['admitted'] or held['native_arq']
                or held['host_reserved'] != offset+len(blob)
                or held['host_pending'] != held['host_reserved'] or held['native_free'] != 0
                or not held['host_reserved'] < held['host_memory_reserved'] <= PENDING_LIMIT
                or reply['next_boundary'] != wake):
            raise ValueError('native wait did not defer a bounded HIGH offer')

    def settle():
        reply, _ = endpoint.request(dict(op='stage', stage='TIMERS', at=endpoint.now))
        if reply.get('ack') != dict(op='stage', at=endpoint.now, stage='TIMERS'):
            raise ValueError('missing delayed stage acknowledgement')
        for row in reply['host_admissions']:
            index = len(admissions)
            if (index >= len(offers) or row != dict(offers[index], at=endpoint.now)
                    or row['at'] < wake or row['at'] <= 4):
                raise ValueError('deferred native admission identity or timestamp differs')
            admissions.append(row)
        endpoint.barrier(endpoint.now)

    settle()
    while len(admissions) < len(offers) and endpoint.now < 120 * 48000:
        count = min(BLOCK, endpoint.next_event - endpoint.now if endpoint.next_event is not None else BLOCK)
        endpoint.pull_tx(count, endpoint.now)
        start(endpoint, endpoint.now + count, np.zeros(count))
        settle()
    released = endpoint.snapshot(endpoint.now)
    if (len(admissions) != len(offers) or released['admitted'] != HIGH
            or released['host_reserved'] or released['host_memory_reserved']
            or released['host_pending']+released['native_arq'] > native_bound):
        raise ValueError('deferred native admissions did not settle with their actual timestamps')
    return dict(passed=True, scope='bounded host-parser ingress during zero-credit native wait',
                held=held, released=released, wait_boundary=wake, offered_bytes=HIGH,
                chunk_bytes=CHUNK, admissions=admissions, released_at=endpoint.now)


def delayed_fragmented(endpoint, emit):
    # Besra accepts complete host frames inline. Hold the final wire byte across
    # a real sample boundary to witness parser reservation and later admission.
    start(endpoint)
    before = endpoint.snapshot(0)
    wire = encode_data(bytes(range(256)), 'to-modem')
    seq = endpoint.host_sequence
    endpoint.host_sequence += 2
    def offer(at, sequence, fragment):
        emit(dict(event='HOST-OFFER', sample=at, sequence=sequence, wire_bytes=len(fragment)))
        reply, _ = endpoint.request(dict(op='host', at=at, host=[dict(
            at=at, seq=sequence, kind='data', hex=fragment.hex())]))
        if reply.get('ack') != dict(op='host', at=at, seq=sequence):
            raise ValueError('missing fragmented host acknowledgement')
        emit(dict(event='HOST-ACK', sample=at, sequence=sequence))
        emit(dict(event='FLOW-OBSERVATION', **reply['flow']))
        return reply
    held = offer(0, seq, wire[:-1])
    if (held['host_admissions'] or held['flow']['admitted'] != before['admitted']
            or held['flow']['host_reserved'] != 255):
        raise ValueError('fragmented native admission was not deferred')
    for _ in range(32):
        if endpoint.snapshot(0) != held['flow']:
            raise ValueError('observation changed fragmented admission')
    finish(endpoint)
    endpoint.pull_tx(4, 0)
    start(endpoint, 4, np.zeros(4))
    intermediate = endpoint.snapshot(4)
    if intermediate['admitted'] != before['admitted'] or intermediate['host_reserved'] != 255:
        raise ValueError('incomplete frame admitted at sample boundary')
    released = offer(4, seq+1, wire[-1:])
    expected = [dict(at=4, submitted_at=4, seq=seq+1, kind='data', bytes=256)]
    if (released['host_admissions'] != expected or released['flow']['admitted']-before['admitted'] != 256
            or released['flow']['host_reserved'] or released['flow']['host_memory_reserved']):
        raise ValueError('fragmented native admission identity or timestamp differs')
    finish(endpoint)
    return dict(passed=True, scope='incomplete host frame held across sample boundary until final byte',
                held=held['flow'], released=released['flow'], admissions=expected,
                first_fragment_at=0, released_at=4, unchanged_observations=32)


def delayed_combined(endpoint, emit):
    # Combined hosts acknowledge ingress in HOST and admit only in TIMERS at that sample.
    start(endpoint)
    before = endpoint.snapshot(0)
    seq = endpoint.host_sequence
    wire = encode_data(bytes(range(256)), 'to-modem')
    endpoint.host_sequence += 1
    emit(dict(event='HOST-OFFER', sample=0, sequence=seq, bytes=256))
    held, _ = endpoint.request(dict(op='host', at=0, host=[dict(at=0, seq=seq, kind='data', hex=wire.hex())]))
    if (held.get('ack') != dict(op='host', at=0, seq=seq)
            or held['host_admissions'] or held['flow']['admitted'] != before['admitted']
            or held['flow']['host_reserved'] != 256):
        raise ValueError('combined admission did not defer to native barrier')
    emit(dict(event='HOST-ACK', sample=0, sequence=seq))
    emit(dict(event='FLOW-OBSERVATION', **held['flow']))
    for _ in range(32):
        if endpoint.snapshot(0) != held['flow']:
            raise ValueError('observation changed deferred admission')
    released, _ = endpoint.request(dict(op='stage', stage='TIMERS', at=0))
    expected = [dict(at=0, submitted_at=0, seq=seq, kind='data', bytes=256)]
    if (released['host_admissions'] != expected or released['flow']['admitted']-before['admitted'] != 256
            or released['flow']['host_reserved'] or released['flow']['host_memory_reserved']):
        raise ValueError('combined native barrier admission differs')
    endpoint.barrier(0)
    emit(dict(event='NATIVE-ADMISSION', sample=0, sequence=seq, bytes=256))
    emit(dict(event='FLOW-OBSERVATION', **released['flow']))
    return dict(passed=True, scope='HOST acknowledgement precedes TIMERS native acceptance at the same sample',
                held=held['flow'], released=released['flow'], admissions=expected, unchanged_observations=32)


def run(out, demand_path, storage_path):
    from sweep_backends import resolve
    from ardop.demand_capture import read_capture, validate
    demand = json.loads(Path(demand_path).read_text())
    storage = json.loads(Path(storage_path).read_text())
    descriptor = resolve('ardop1', demand['kit'], 'native-host-parser')
    modes = read_capture(demand['capture']['path'])[0]['modes']
    errors = validate(demand, descriptor, demand['setting_hz'], modes)
    if errors:
        raise ValueError('; '.join(errors))
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    result = dict(schema='hfinterop.ardop-feeder-witnesses/1', kit=demand['kit'], setting_hz=demand['setting_hz'],
                  binding=descriptor['source_receipt']['binding'], harness=harness_identity(), tests={}, cleanup=[],
                  demand=dict(path=str(Path(demand_path).resolve()), sha256=sha256(demand_path)))
    cell = dict(bandwidth_hz=demand['setting_hz'], resolved=dict(endpoints=[descriptor, descriptor], workload={}, native_controls={}))
    try:
        with (out/'events.jsonl').open('x') as journal:
            def emit(event):
                journal.write(json.dumps(event, sort_keys=True) + '\n')
            for name in ('fill', 'partial', 'delayed'):
                root = out/name
                root.mkdir()
                endpoint = FlowArdop(descriptor, cell, 'A', root, emit)
                try:
                    if name == 'fill':
                        result['tests'].update(exercise(endpoint, emit, storage['native_storage_bound'], demand['maximum_bytes']))
                    elif name == 'partial':
                        result['tests']['partial_io'] = partial(endpoint)
                    else:
                        result['tests']['delayed_admission'] = delayed(endpoint, emit, storage['native_storage_bound'])
                finally:
                    endpoint.close()
                    cleanup = endpoint.native.process.cleanup_result
                    result['cleanup'].append(cleanup)
                    if endpoint.cleanup_status != 'ok' or cleanup['returncode'] != 0:
                        raise ValueError('witness worker cleanup failed')
        result['journal'] = dict(path=str(out/'events.jsonl'), sha256=sha256(out/'events.jsonl'))
    except Exception as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
        raise
    finally:
        write_receipt(out/'assessment.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('demand', type=Path)
    parser.add_argument('storage', type=Path)
    args = parser.parse_args()
    run(args.out, args.demand, args.storage)


if __name__ == '__main__':
    main()
