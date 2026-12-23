# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Shared ARDOP manifest assembly from retained, bound evidence."""
import argparse
import json
from pathlib import Path

from interop_kit import sha256, write_receipt
from interop_sweep import harness_identity
from throughput_admission import SCHEMA, setting_level_errors
from throughput_demand import validate as validate_demand
from ardop_admit.rates import mode_rates
from ardop_admit.witnesses import NAMES


def retained(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=sha256(path))


def assemble(fixtures, demand, storage, witnesses, worker_gain, descriptor):
    if fixtures['kit'] not in ('ardopcf', 'm0lte', 'besra'):
        raise ValueError('unsupported ARDOP manifest kit')
    setting = fixtures['setting_hz']
    binding = descriptor['source_receipt']['binding']
    if (fixtures['binding'] != binding or witnesses['binding'] != binding or
            storage['binding'] != binding or fixtures['kit'] != witnesses['kit'] or
            fixtures['kit'] != demand['kit'] or setting != witnesses['setting_hz'] or setting != demand['setting_hz']):
        raise ValueError('manifest source/kit/setting differs')
    if any(proof.get('harness') != harness_identity() for proof in (witnesses, worker_gain)):
        raise ValueError('witness harness differs')
    if (worker_gain.get('passed') is not True or worker_gain['binding'] != binding or
            worker_gain['setting_hz'] != setting or worker_gain['gain'] != fixtures['calibration']['gain'] or
            not worker_gain['cases']):
        raise ValueError('installed worker gain witness missing or stale')
    for artifact in [worker_gain['fixtures'], *worker_gain['cases'], storage['native_audit'], storage['tests'],
                     *([storage['native_tests']] if 'native_tests' in storage else [])]:
        if sha256(artifact['path']) != artifact['sha256']:
            raise ValueError('retained admission evidence changed')
    inventory = fixtures['inventories'][str(setting)]
    modes = mode_rates(inventory, fixtures['geometry'], fixtures['events'])
    errors = validate_demand(dict(modes=modes, feeder=dict(native_round_demand=demand)), descriptor, setting, 'ardop1')
    if errors:
        raise ValueError('; '.join(errors))
    keys = [(f['mode'], f['fixture_seed']) for f in fixtures['fixtures']]
    wanted = {(m['id'], seed) for m in modes for seed in (range(4) if m['kind'] == 'data' else [0])}
    if (fixtures['missing_modes'] or fixtures['level_errors'] or set(keys) != wanted or len(keys) != len(wanted)
            or any(f['adapter_equal'] is not True for f in fixtures['fixtures'])):
        raise ValueError('maximum-payload fixture coverage/equality differs')
    if setting_level_errors(descriptor['calibration'], modes, fixtures['fixtures'], setting):
        raise ValueError('installed setting gain differs')
    for f in fixtures['fixtures']:
        if sha256(f['path']) != f['sha256'] or Path(f['path']).stat().st_size != f['bytes']:
            raise ValueError('fixture capture changed')
        for key in ('native_capture', 'adapter_capture'):
            if key in f and sha256(f[key]['path']) != f[key]['sha256']:
                raise ValueError('native/adapter equality capture changed')
    if (witnesses.get('error') or set(witnesses['tests']) != set(NAMES) or
            any(witnesses['tests'][name].get('passed') is not True for name in NAMES) or
            not witnesses['cleanup'] or any(c['error'] or c['live_processes'] or c['returncode'] for c in witnesses['cleanup'])):
        raise ValueError('feeder witnesses missing, failed or not cleaned up')
    if sha256(witnesses['journal']['path']) != witnesses['journal']['sha256']:
        raise ValueError('feeder witness journal changed')
    if not storage.get('tests_passed') or storage['fixed_copy_bound'] != sum(t['bytes'] for t in storage['terms']):
        raise ValueError('storage proof incomplete')
    capacity = {}
    if type(storage.get('native_capacity')) is int:
        if (storage['native_capacity'] != storage['host_capacity']
                or fixtures.get('native_capacity') != storage['native_capacity']
                or not storage.get('capacity_enforced_by')):
            raise ValueError('finite native capacity proof differs')
        capacity = {k: storage[k] for k in ('native_capacity', 'capacity_enforced_by')}
    if fixtures['kit'] == 'm0lte' or storage.get('native_capacity') == 'unbounded':
        capacity = {k: storage.get(k) for k in ('native_capacity', 'bench_capacity', 'capacity_enforced_by')}
        if (capacity['native_capacity'] != 'unbounded' or type(capacity['bench_capacity']) is not int
                or capacity['bench_capacity'] != storage['host_capacity']
                or not isinstance(capacity['capacity_enforced_by'], str) or not capacity['capacity_enforced_by'].strip()):
            raise ValueError('unbounded native queue requires declared enforced bench capacity')
        if fixtures['kit'] == 'm0lte':
            from ardop.m0lte_capacity import declaration
            declared = declaration()
            if (capacity['bench_capacity'] != declared['bench_capacity']
                    or capacity['capacity_enforced_by'] != declared['enforced_by']):
                raise ValueError('M0LTE bench capacity differs')
    readback = fixtures['readback'][str(setting)]
    if not readback or not any(f'ARQBW {setting}FORCED' in line for line in readback):
        raise ValueError('forced bandwidth readback missing')
    return dict(schema=SCHEMA, modes=modes, fixtures=fixtures['fixtures'],
        feeder=dict(policy='saturation-feeder/2', semantics='aggregate-host-pending-excludes-arq/1',
                    **capacity,
                    **{k: storage[k] for k in ('host_capacity', 'native_storage_bound', 'encoded_storage_bound', 'fixed_copy_bound')},
                    rate_ceiling_bps=max(m['rate_ceiling_bps'] for m in modes),
                    largest_burst_bytes=demand['maximum_bytes'], native_round_demand=demand,
                    tests={name: witnesses['tests'][name]['passed'] for name in NAMES}),
        controls_mapping=dict(registered='not applicable; no registration control',
                              compression='native; no bench compression control', busy='native-default',
                              bandwidth=f'ARQBW {setting}FORCED', mode='native adaptive ladder', host_chunk_bytes=256),
        evidence=dict(native_readback=readback, storage=storage, feeder_witnesses=witnesses,
                      calibration=descriptor['calibration'], worker_gain=worker_gain))


def main():
    from sweep_backends import resolve
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    for name in ('fixtures', 'demand', 'storage', 'witnesses', 'worker_gain'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    inputs = {name: json.loads(getattr(args, name).read_text()) for name in ('fixtures', 'demand', 'storage', 'witnesses', 'worker_gain')}
    descriptor = resolve('ardop1', inputs['fixtures']['kit'], 'native-host-parser')
    manifest = assemble(**inputs, descriptor=descriptor)
    manifest['evidence']['inputs'] = {name: retained(getattr(args, name)) for name in inputs}
    write_receipt(args.out, manifest)


if __name__ == '__main__':
    main()
