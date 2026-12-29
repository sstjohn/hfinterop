# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Declarative plans, immutable attempts and local exports for common channels."""
import argparse
import copy
from dataclasses import asdict
from contextlib import contextmanager, nullcontext
import csv
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import sys
import time
import tomllib
import uuid
from interop_ipc import defer_termination
import portable

from channel_rng import canonical
from channel_filters import filter_receipt
from interop_channel import ChannelSpec, OPTIONAL, PRESETS, spec_dict, spec_from_dict
from propagation import ChannelSpec2, conditions as propagation_conditions, clock_settings
from interop_metrics import aggregate

SCHEMA = 'hfinterop.sweep/1'
# Policies applied to each attempt once its result is durable.
CELL_RETENTION = ('failures-and-controls', 'summaries')
RATE = 48000
UNQUALIFIED = 'staged endpoint transmits only the TX shapes a current explicit qualification admits'
# A not-applicable single-protocol cell with no blocking endpoint takes its first reason's code.
CELL_REASON_CODES = {
    'qualified endpoint supports throughput workloads only; ordinary sweep commands are unsupported': 'throughput-only',
    UNQUALIFIED: 'native-qualification-required',
    'adapter lacks staged sample barriers; paced STEP is excluded from deterministic sweeps': 'staged-barrier-unavailable',
    'requested bandwidth unavailable at an endpoint': 'bandwidth-unavailable',
    'adapter lacks station-clock/1 local count and TX-completion mapping; ppm unavailable': 'station-clock-unavailable',
}
SCENARIOS = {
    'pactor-acked-close': dict(lengths=[2048], idle_seconds=0, connect_seconds=60, transfer_seconds=300, close_seconds=180),
    'p1-late-idle-close': dict(lengths=[257], idle_seconds=12.5, connect_seconds=60, transfer_seconds=180, close_seconds=180),
    'smoke-bidi': dict(lengths=[257], idle_seconds=0, connect_seconds=30, transfer_seconds=60, close_seconds=20),
    'baseline-bidi': dict(lengths=[1024, 257], idle_seconds=5, connect_seconds=120, transfer_seconds=300, close_seconds=60),
    'bulk-a': dict(lengths=[65536], directions=['A->B'], idle_seconds=0, connect_seconds=120, transfer_seconds=7200, close_seconds=60),
    'bulk-b': dict(lengths=[65536], directions=['B->A'], idle_seconds=0, connect_seconds=120, transfer_seconds=7200, close_seconds=60),
    'bulk-30k-a': dict(lengths=[30000], directions=['A->B'], idle_seconds=0, connect_seconds=120, transfer_seconds=1800, close_seconds=60),
    'bulk-10k': dict(lengths=[10000], idle_seconds=0, connect_seconds=120, transfer_seconds=1800, close_seconds=60),
    'sizes-and-turns': dict(lengths=[1, 255, 256, 257, 1024, 4096], idle_seconds=0, connect_seconds=120, transfer_seconds=300, close_seconds=60),
    'loss-recovery': dict(lengths=[1024], idle_seconds=0, connect_seconds=120, transfer_seconds=300, close_seconds=60),
}


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def harness_identity():
    names = ('interop_connection.py', 'interop_sweep.py', 'interop_metrics.py', 'sweep_runner.py', 'interop_ipc.py', 'portable.py',
             'sweep_backends.py', 'interop_kit.py', 'interop_channel.py', 'channel_rng.py', 'channel_filters.py', 'propagation.py', 'propagation_channel.py', 'station_clock.py', 'propagation_validation.py',
             'throughput.py', 'throughput_campaign.py', 'throughput_plan.py', 'throughput_workload.py', 'throughput_admission.py', 'occupied_classes.py',
             'throughput_metrics.py', 'throughput_runner.py', 'throughput_execution.py', 'throughput_worker.py', 'throughput_report.py', 'throughput_cpu.py',
             'throughput_standard.py', 'winlink/standard.py', 'winlink/spectrum.py', 'verdict_stats.py',
             'audio_faults.py', 'realtime.py', 'front_end.py', 'single_impl/contracts.py',
             'single_impl/hfmodem.py', 'single_impl/hfmodem_station.py')
    here = Path(__file__).parent
    if (here/'throughput_demand.py').is_file():
        names += ('throughput_demand.py',)
    return {name: hashlib.sha256((here/name).read_bytes()).hexdigest() for name in names}


def payload(direction, size, generation=0):
    # A deterministic all-byte prefix followed by high entropy; no compressible
    # repeated prose. Payload identity is independent of kit/caller/SNR.
    if direction not in ('A', 'B') or size < 1:
        raise ValueError('payload requires direction and positive size')
    prefix = bytes(range(256)) if direction == 'A' else bytes(reversed(range(256)))
    out = bytearray(prefix)
    counter = 0
    while len(out) < size:
        out.extend(hashlib.sha256(canonical(dict(generator='hfinterop.payload/1', direction=direction,
                                                generation=generation, counter=counter))).digest())
        counter += 1
    return bytes(out[:size])


def unique_list(value, name):
    if not isinstance(value, list) or not value or len({canonical(v) for v in value}) != len(value):
        raise ValueError(f'{name} must be a nonempty list without duplicate values')
    return value


def channel_conditions(spec, bandwidth_hz, directory=None):
    """Resolve public defaults before counting or expanding realizations.

    Relative keyed-audio source paths resolve against directory, by default the working directory.
    """
    channel = dict(spec.get('channel', {}))
    common = {}
    for key, value in list(channel.items()):
        if key in ('directions', 'oscillator_coupling', 'snr_reference_band_hz'):
            common[key] = channel.pop(key)
    if common.get('directions', 'same-parameters-independent-randomness') != 'same-parameters-independent-randomness':
        raise ValueError('use an explicit reverse condition for asymmetry; correlated paths are deferred')
    if common.get('oscillator_coupling', 'opposite-signs') != 'opposite-signs':
        raise ValueError('independent oscillators require explicit reverse condition')
    if 'snr_reference_band_hz' in common and common['snr_reference_band_hz'] != ([250, 2750] if channel.get('snr_reference_hz', 2500) == 2500 else [0, 3000]):
        raise ValueError('reference interval differs from noise convention')
    if 'conditions' in channel:
        if len(channel) != 1:
            raise ValueError('zipped conditions cannot be mixed with Cartesian channel fields')
        conditions = unique_list(channel['conditions'], 'conditions')
    else:
        models = unique_list(channel.pop('models', ['awgn/1']), 'models')
        axes = {name: channel.pop(name, [default]) for name, default in
                (('snr_db', 20), ('offset_hz', 0), ('drift_hz_per_s', 0))}
        for name, values in axes.items():
            unique_list(values, name)
        sir = channel.pop('sir_db', None)
        conditions = [dict(channel, model=model, **dict(zip(axes, values))) for model in models
                      for values in itertools.product(*axes.values())]
        if sir is not None:
            if not channel.get('interferers') or any('sir_db' in i for i in channel['interferers']):
                raise ValueError('the sir_db axis sets every interferer; list interferers without sir_db')
            conditions = [dict(c, interferers=[dict(i, sir_db=v) for i in c['interferers']])
                          for c in conditions for v in unique_list(sir, 'sir_db')]
    normalized = []
    contextual = {'root_seed_hex', 'realization_group', 'replicate', 'direction',
                  'horizon_samples', 'signal_band_hz'}
    for condition in conditions:
        condition = dict(condition)
        defaults = asdict(ChannelSpec2() if condition.get('schema')=='hfinterop.channel/2' else ChannelSpec())
        if defaults['schema']=='hfinterop.channel/2' and spec.get('schema')!='hfinterop.sweep/2':
            raise ValueError('channel/2 requires sweep/2')
        reverse = condition.pop('reverse', None)
        faults = condition.pop('faults', None)
        front_end = condition.pop('front_end', None)
        close_event = condition.pop('close_event', None)
        if close_event not in (None, 'drop-confirmation'):
            raise ValueError('close_event is drop-confirmation')
        if set(condition) & {'root_seed_hex', 'realization_group', 'replicate', 'direction'}:
            raise ValueError('random identity belongs to the sweep')
        if set(condition)-defaults.keys():
            raise ValueError('unknown channel fields')
        values = {k: v for k, v in defaults.items() if k not in contextual}
        values['signal_band_hz'] = [1500-bandwidth_hz/2, 1500+bandwidth_hz/2]
        if condition.get('model') == 'identity/1': values['noise_enabled'] = False
        values.update(condition)
        if values['schema']=='hfinterop.channel/2':
            from station_clock import ClockSpec
            for name in ('clock_a','clock_b'):values[name]=asdict(ClockSpec(**values[name]))
        # JSON distinguishes 20 from 20.0; the physical condition does not.
        for key in ('snr_db', 'receive_gain', 'offset_hz', 'drift_hz_per_s', 'phase0_rad'):
            values[key] = float(values[key])
        if 'signal_band_hz' in values:
            values['signal_band_hz'] = [float(v) for v in values['signal_band_hz']]
        sources = interference(values, directory)
        if reverse is not None:
            if set(reverse)-defaults.keys() or set(reverse) & contextual-{'signal_band_hz', 'horizon_samples'}:
                raise ValueError('invalid reverse channel fields')
            resolved = values | reverse
            if values['schema']=='hfinterop.channel/2':
                for name in ('clock_a','clock_b'):resolved[name]=asdict(ClockSpec(**resolved[name]))
            for key in ('snr_db', 'receive_gain', 'offset_hz', 'drift_hz_per_s', 'phase0_rad'):
                resolved[key] = float(resolved[key])
            resolved['signal_band_hz'] = [float(v) for v in resolved['signal_band_hz']]
            sources += interference(resolved, directory)
            implicit = values | {k: -values[k] for k in ('offset_hz', 'drift_hz_per_s', 'phase0_rad')}
            if resolved != implicit: values['reverse'] = resolved
        keyed = {i.get('source_sha256') for v in (values, values.get('reverse', {})) for i in v.get('interferers', ())
                 if i.get('kind') == 'keyed-audio/1'}
        if keyed - {s['sha256'] for s in sources}:
            raise ValueError('a sweep keyed-audio interferer names its source file by path')
        if sources:
            values['sources'] = sorted({canonical(s): s for s in sources}.values(), key=canonical)
        if faults is not None:
            from audio_faults import declare
            values['faults'] = declare(faults)
        if front_end is not None:
            from front_end import declare
            if declared := declare(front_end):
                values['front_end'] = declared
        if close_event is not None:
            values['close_event'] = close_event
        normalized.append(values)
    return unique_list(normalized, 'canonical conditions')


def interference(values, directory=None):
    """Float the numeric interference settings and drop them when off, as receipts do.

    Returns the source files of keyed audio declared by path.
    """
    def floats(d):
        return {k: float(v) if type(v) is int else v for k, v in d.items()}
    if values.get('impulsive'):
        values['impulsive'] = floats(values['impulsive'])
    sources = []
    if values.get('interferers'):
        values['interferers'] = [floats(i) for i in values['interferers']]
        sources = [keyed_source(i, directory) for i in values['interferers'] if 'source' in i]
    for key, off in OPTIONAL.items():
        if not values.get(key, off):
            values.pop(key, None)
    return sources


def keyed_source(interferer, directory=None):
    """Replace a keyed interferer's `source` path by its sha256; refuse a file the channel would refuse."""
    from interop_channel import ACTIVE_FRAME_SAMPLES, ACTIVE_THRESHOLD_DB, active_samples, keyed_audio, read_source
    path = interferer.pop('source')
    if interferer.get('kind') != 'keyed-audio/1' or not isinstance(path, str):
        raise ValueError('only keyed-audio/1 takes a source, a file path')
    path = str((Path(directory or '.')/Path(path).expanduser()).resolve())
    try:
        sha256 = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as exc:
        raise ValueError(f'keyed audio source {path}: {exc.strerror}') from exc
    if interferer.setdefault('source_sha256', sha256) != sha256:
        raise ValueError(f'{path} differs from its declared source_sha256')
    pcm = read_source(path, sha256)
    offset = interferer.get('offset_hz')
    active = keyed_audio(pcm, offset)[3] if type(offset) is float else active_samples(pcm)
    return dict(path=path, sha256=sha256, active_fraction=float(active.mean()),
                active_threshold_db=ACTIVE_THRESHOLD_DB, active_frame_samples=ACTIVE_FRAME_SAMPLES)


def cardinality(spec, directory=None):
    """Compute counts without materializing a matrix or resolving any peer."""
    n = len(spec['stations'])
    pairs = n*(n+1)//2 if spec['pairs'] == 'all-unordered-plus-self' else len(spec['pairs'])
    controls = n if spec['pairs'] == 'all-unordered-plus-self' else sum(a == b for a, b in spec['pairs'])
    conditions = sum(len(channel_conditions(spec, bw, directory)) for bw in spec['bandwidths_hz'])
    factor = len(spec.get('callers', ['A', 'B']))*len(spec['scenarios'])*spec.get('replicates', 1)*conditions
    return dict(cells=pairs*factor, self_controls=controls*factor)


def warm_seconds(protocol):
    """Seconds a pair runs before the first call."""
    if protocol == 'ardop-burst':
        from ardop.burst import WARM_SECONDS
        return WARM_SECONDS
    return 1


def without_ideal_rigs(spec):
    """An all-ideal front end is no front end: drop it, so the plan and its hash are the same."""
    from front_end import declare
    channel = spec.get('channel')
    if not isinstance(channel, dict):
        return spec
    def strip(fields):
        if isinstance(fields, dict) and 'front_end' in fields and declare(fields['front_end']) is None:
            return {k: v for k, v in fields.items() if k != 'front_end'}
        return fields
    channel = strip(channel)
    if isinstance(channel.get('conditions'), list):
        channel = dict(channel, conditions=[strip(c) for c in channel['conditions']])
    return spec if channel == spec['channel'] else dict(spec, channel=channel)


def expand(spec, *, full=False, operation='sweep', directory=None):
    if operation not in ('sweep','throughput'):raise ValueError('unsupported sweep operation')
    from sweep_backends import contact_unqualified, resolve
    canonical(spec)
    spec = without_ideal_rigs(spec)
    allowed = {'schema', 'protocol', 'stations', 'pairs', 'callers', 'bandwidths_hz', 'bandwidth_policy',
               'scenarios', 'root_seed_hex', 'replicates', 'realization_group', 'disk_budget_bytes',
               'channel', 'deadlines', 'native_controls', 'surface', 'retention', 'station_receipts', 'sequential',
               'realtime'}
    if set(spec)-allowed:
        raise ValueError(f'unknown sweep fields: {sorted(set(spec)-allowed)}')
    from single_impl.contracts import KITS, applicability, speaks
    singles={v['protocol'] for v in KITS.values()}
    if spec.get('protocol') == 'gqtor':
        raise ValueError('GQTor runs in hfinterop winlink only')
    if spec.get('schema') not in (SCHEMA,'hfinterop.sweep/2') or spec.get('protocol') not in ('vara', 'ardop1', 'ardop-burst', 'pactor1', 'pactor2', 'pactor3', 'pactor4', 'bench-fixture', *singles):
        raise ValueError('unsupported sweep schema or protocol')
    if type(spec.get('disk_budget_bytes')) is not int or spec['disk_budget_bytes'] <= 0:
        raise ValueError('declare a positive disk budget in bytes')
    replicas = spec.get('replicates', 1)
    if type(replicas) is not int or not 1 <= replicas <= 10000:
        raise ValueError('replicates outside 1..10000')
    stations = sorted(unique_list(spec['stations'], 'stations'))
    callers = unique_list(spec.get('callers', ['A', 'B']), 'callers')
    if not set(callers) <= {'A', 'B'} or spec.get('bandwidth_policy') != ('max-both' if spec['protocol'] == 'ardop-burst' else 'forced-both'):
        raise ValueError('callers are A/B; this version requires forced-both bandwidth, or max-both for ardop-burst')
    bandwidths = unique_list(spec['bandwidths_hz'], 'bandwidths_hz')
    allowed_bw = (200, 500, 1000, 2000) if spec['protocol'] == 'ardop1' else (500, 2300, 2750)
    if spec['protocol'] == 'ardop-burst':
        from ardop.contracts import BURST_WIDTHS as allowed_bw, BURST_CALLS
    if spec['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4'):
        allowed_bw = (2400 if spec['protocol'] in ('pactor3', 'pactor4') else 500,)
    if spec['protocol'] in singles:
        for station in stations:speaks(station,spec['protocol'])
        allowed_bw=set.intersection(*(set(KITS[s]['settings']) for s in stations))
    if not set(bandwidths) <= set(allowed_bw):
        raise ValueError('bandwidth outside protocol capability matrix')
    scenarios = unique_list(spec['scenarios'], 'scenarios')
    if 'pactor-acked-close' in scenarios and spec['protocol'] not in ('pactor1', 'pactor2', 'pactor3', 'pactor4'):
        raise ValueError('PACTOR close scenario requires a PACTOR setting')
    if 'p1-late-idle-close' in scenarios and spec['protocol'] != 'pactor1':
        raise ValueError('late idle-close scenario is P1 only')
    if not set(scenarios) <= SCENARIOS.keys():
        raise ValueError('unsupported scenario; no silent substitution')
    if (cardinality(spec, directory)['cells'] > 24 or replicas != 1) and not full:
        raise ValueError('full expansion requires explicit --full authorization')
    if spec.get('pairs') == 'all-unordered-plus-self':
        pairs = list(itertools.combinations_with_replacement(stations, 2))
    else:
        pairs = unique_list(spec.get('pairs'), 'pairs')
        if any(len(p) != 2 or any(s not in stations for s in p) for p in pairs):
            raise ValueError('pair endpoints absent from selected stations')
    if spec['protocol'] in singles:
        for pair in pairs:applicability(*pair)
    conditions = [(condition, bw) for bw in bandwidths for condition in channel_conditions(spec, bw, directory)]
    def order(c):
        if c.get('front_end'): return 22
        if c.get('faults'): return 21
        if c['model'] == 'identity/1': return 0
        if c['model'] == 'awgn/1' and not c.get('noise_enabled', True): return 1
        if c.get('offset_hz') or c.get('drift_hz_per_s') or c.get('impulsive') or c.get('interferers'): return 20
        return 2 if c['model'] == 'awgn/1' else 3+list(PRESETS).index(c['model']) if c['model'] in PRESETS else 99
    conditions = sorted(conditions, key=lambda item: (order(item[0]), canonical(item[0]), item[1]))
    controls = dict(registered=True, compression='OFF', busy_policy='native-default', host_chunk_bytes=256)
    controls.update(spec.get('native_controls', {}))
    call = controls.pop('call', 'ARQCALL') if spec['protocol'] == 'ardop-burst' else None
    if call is not None and call not in BURST_CALLS: raise ValueError('unsupported Burst call')
    if set(controls) != {'registered', 'compression', 'busy_policy', 'host_chunk_bytes'} or controls['compression'] not in ('OFF', 'TEXT', 'FILES') or controls['busy_policy'] != 'native-default' or type(controls['registered']) is not bool or type(controls['host_chunk_bytes']) is not int or controls['host_chunk_bytes'] < 1:
        raise ValueError('unsupported native controls')
    if call is not None: controls['call'] = call
    surface = spec.get('surface', 'adapter-default')
    endpoints = {s: resolve(spec['protocol'], s, surface, spec.get('station_receipts', {}).get(s)) for s in stations}
    cells = []
    # Condition-major order enforces controls before impaired rows.
    for (condition, bw), scenario, pair, caller, replicate in itertools.product(conditions, scenarios, pairs, callers, range(replicas)):
        settings = dict(SCENARIOS[scenario])
        deadlines = dict(connect_seconds=settings['connect_seconds'], transfer_seconds=settings['transfer_seconds'],
                         close_seconds=settings['close_seconds'], cleanup_seconds=10, wall_seconds=3600)
        deadlines.update(spec.get('deadlines', {}))
        if set(deadlines) != {'connect_seconds', 'transfer_seconds', 'close_seconds', 'cleanup_seconds', 'wall_seconds'} or any(type(v) not in (int, float) or v <= 0 for v in deadlines.values()):
            raise ValueError('invalid sample/wall deadlines')
        directions = settings.get('directions', ['A->B', 'B->A'])
        horizon = math_ceil_samples(warm_seconds(spec['protocol'])+deadlines['connect_seconds'] + len(directions)*len(settings['lengths'])*deadlines['transfer_seconds'] + settings['idle_seconds']*len(settings['lengths']) + deadlines['close_seconds'] + 5)
        overrides = dict(condition)
        reverse = overrides.pop('reverse', None)
        faults = overrides.pop('faults', None)
        front_end = overrides.pop('front_end', None)
        close_event = overrides.pop('close_event', None)
        if close_event is not None and (operation != 'sweep' or spec['protocol'] == 'bench-fixture'):
            raise ValueError('close events need a sweep contact with a close; the bench sees its keyings only there')
        sources = overrides.pop('sources', None)
        if 'realization_group' in overrides or 'root_seed_hex' in overrides or 'replicate' in overrides or 'direction' in overrides:
            raise ValueError('random identity belongs to the sweep')
        group = spec['realization_group'] + '/' + overrides['model']
        base = dict(root_seed_hex=spec['root_seed_hex'], realization_group=group, replicate=replicate,
                    horizon_samples=horizon, signal_band_hz=(1500-bw/2, 1500+bw/2))
        if overrides['model'] == 'identity/1':
            overrides.setdefault('noise_enabled', False)
        parameters = spec_from_dict(base | overrides)
        parameters.validate()
        reverse_spec = None
        if reverse is not None:
            reverse_spec = spec_from_dict(spec_dict(parameters) | reverse | {'direction': 'B->A'})
            reverse_spec.validate()
        else:
            spec_from_dict(spec_dict(parameters) | dict(direction='B->A', offset_hz=-parameters.offset_hz, drift_hz_per_s=-parameters.drift_hz_per_s)).validate()
        selected = [endpoints[s] for s in pair]
        unavailable = [d['reason'] for d in selected if d['status'] != 'ready']
        throughput_only = operation=='sweep' and any(
            (d.get('worker') or {}).get('kind')=='freedata-sample-ipc' for d in selected)
        if throughput_only:
            unavailable.append('qualified endpoint supports throughput workloads only; ordinary sweep commands are unsupported')
        unqualified = operation=='sweep' and any(contact_unqualified(d) for d in selected if d['status']=='ready')
        if unqualified:
            unavailable.append(UNQUALIFIED)
        if spec['protocol'] != 'bench-fixture' and any(
                not d.get('worker') or d['worker'].get('clock_contract') != 'staged-sample/1' for d in selected):
            unavailable.append('adapter lacks staged sample barriers; paced STEP is excluded from deterministic sweeps')
        if any(bw not in d.get('bandwidths_hz', []) for d in selected):
            unavailable.append('requested bandwidth unavailable at an endpoint')
        expanded_propagation = None
        if parameters.schema=='hfinterop.channel/2':
            expanded_propagation=propagation_conditions(parameters,reverse_spec,selected)
            if any(c.enabled for c in clock_settings(parameters)) and any((d.get('worker') or {}).get('station_clock_contract')!='station-clock/1' for d in selected):
                unavailable.append('adapter lacks station-clock/1 local count and TX-completion mapping; ppm unavailable')
        hashes = {d: [hashlib.sha256(payload(d, size, i)).hexdigest() for i, size in enumerate(settings['lengths'])] for d in ('A', 'B')}
        cells.append(dict(a=pair[0], b=pair[1], self_control=pair[0] == pair[1], caller=caller, bandwidth_hz=bw,
                          bandwidth_policy=spec['bandwidth_policy'], scenario=scenario, protocol=spec['protocol'], replicate=replicate,
                          channel=spec_dict(parameters), reverse_channel=spec_dict(reverse_spec) if reverse_spec else None,
                          surface=surface, capability=dict(status='not-applicable' if unavailable else 'ready', reason='; '.join(unavailable) or None),
                          resolved=dict(scenario=settings, deadlines=deadlines, native_controls=controls, endpoints=selected,
                                        payload_generator='hfinterop.payload/1', payload_sha256=hashes, directions=directions,
                                        filter=filter_receipt(), clock='staged-sample/1',
                                        initialization='stationary noise/taps; zero TX history', observation_samples=horizon)))
        if throughput_only:cells[-1]['capability']['reason_code']='throughput-only'
        elif unqualified:cells[-1]['capability']['reason_code']='native-qualification-required'
        if sources:
            cells[-1]['resolved']['sources'] = sources
        if faults is not None:
            from audio_faults import plan_record
            cells[-1]['audio_faults'] = plan_record(faults, cells[-1]['channel'])
        if front_end is not None:
            from front_end import plan_record
            cells[-1]['front_end'] = plan_record(front_end)
        if close_event is not None:
            cells[-1]['close_event'] = dict(kind='drop-confirmation/1')
        if 'realtime' in spec:
            from realtime import declare
            resolved = cells[-1]['resolved']
            resolved['realtime'] = declare(spec['realtime'])
            if resolved['realtime']['paced']:
                resolved['deadlines']['wall_seconds'] = max(resolved['deadlines']['wall_seconds'], -(-horizon//RATE)+300)
        if expanded_propagation is not None:
            cells[-1]['resolved']['propagation_conditions']=expanded_propagation
            cells[-1]['resolved']['validation_requirement']='hfinterop.channel-validation/2; extended propagation'
    if spec['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4'):
        for cell in cells:
            identities = [d.get('setting_identity', spec['protocol'])
                          for d in cell['resolved']['endpoints']]
            cell.update(pair_labels(cell))
            cell['resolved']['setting_identity'] = '/'.join(dict.fromkeys(identities))
    unique_list(cells, 'expanded cells')
    if spec['protocol'] in singles:
        from single_impl.contracts import capability
        for cell in cells:
            cell.update(applicability(cell['a'],cell['b']))
            sides=list(zip((cell['a'],cell['b']),cell['resolved']['endpoints']))
            blocking=[(s,d) for s,d in sides if d['status']!='ready' or (d.get('worker') or {}).get('clock_contract')!='staged-sample/1']
            station,descriptor=blocking[0] if blocking else sides[0]
            cap=capability(station)
            joined=cell['capability']['reason']
            if blocking:
                own=descriptor.get('reason') or cap['reason']
                # A not-ready endpoint's own reason leads the joined text; keep it once.
                rest=None if joined==own else joined[len(own)+2:] if joined and joined.startswith(own+'; ') else joined
                cell['capability'].update(endpoint=station,reason='; '.join(filter(None,(f'{station}: {own}',rest))),
                                          reason_code=descriptor.get('reason_code') or cap['reason_code'])
            elif cell['capability']['status']!='ready':
                cell['capability']['reason_code']=next(c for t,c in CELL_REASON_CODES.items() if joined.startswith(t))
            else:cell['capability']['reason_code']=None
            cell['resolved']['clock']=(descriptor.get('worker') or cap)['clock_contract']
    body = dict(schema='hfinterop.expanded-sweep/2' if spec['schema']=='hfinterop.sweep/2' else 'hfinterop.expanded-sweep/1', specification=spec, cells=cells,
                implementation='hfinterop-sweep/2' if spec['schema']=='hfinterop.sweep/2' else 'hfinterop-sweep/1', harness_sha256=harness_identity(), disk_budget_bytes=spec['disk_budget_bytes'],
                retention=spec.get('retention', 'all-audio'),
                requires_full_authorization=replicas != 1 or len(cells) > 24 or any(c['scenario'] != 'smoke-bidi' for c in cells),
                maximum_simulated_samples=sum(c['resolved']['observation_samples'] for c in cells),
                estimated_audio_bytes=plan_reservation(cells, spec.get('retention', 'all-audio')),
                dependencies=endpoints)
    if body['retention'] not in ('all-audio', *CELL_RETENTION):
        raise ValueError('unknown retention policy')
    if 'sequential' in spec:
        if operation != 'sweep':
            raise ValueError('a sequential test belongs to a sweep plan')
        from verdict_stats import sequential_design
        body['sequential'] = sequential_design(spec['sequential'], replicas)
    plan_hash = digest(body)
    body['plan_sha256'] = plan_hash
    for i, c in enumerate(cells):
        c['cell_id'] = hashlib.sha256(bytes.fromhex(plan_hash)+i.to_bytes(8, 'big')+canonical(c)).hexdigest()
    return body


def pair_labels(cell):
    if cell['self_control']:
        return dict(pair_kind='self', interop='not-applicable', interop_reason='no-second-implementation')
    return dict(pair_kind='mixed', interop='exercised', interop_reason=None)


def math_ceil_samples(seconds):
    import math
    return math.ceil(seconds*RATE/480)*480


def verify_plan(plan):
    body = {k: v for k, v in plan.items() if k != 'plan_sha256'}
    body['cells'] = [{k: v for k, v in c.items() if k != 'cell_id'} for c in plan['cells']]
    if digest(body) != plan['plan_sha256']:
        raise ValueError('expanded plan hash mismatch')
    for i, (raw, cell) in enumerate(zip(body['cells'], plan['cells'])):
        if cell['cell_id'] != hashlib.sha256(bytes.fromhex(plan['plan_sha256'])+i.to_bytes(8, 'big')+canonical(raw)).hexdigest():
            raise ValueError('cell identity mismatch')
    spec = plan.get('specification', {})
    if 'sequential' in plan or 'sequential' in spec:
        from verdict_stats import sequential_design
        expected = json.loads(json.dumps(sequential_design(spec.get('sequential'), spec.get('replicates', 1))))
        if plan.get('sequential') != expected:
            raise ValueError('sequential design does not match its declaration')



def require_filter(plan):
    """Refuse a plan whose cells record a channel filter other than the one loaded."""
    loaded = filter_receipt()['coefficient_sha256']
    if any((c['resolved'].get('filter') or {}).get('coefficient_sha256', loaded) != loaded for c in plan['cells']):
        raise ValueError('plan records channel filter coefficients other than the ones loaded; create a new plan')

# A sweep endpoint's delivered application data is refused past this.
DELIVERY_BYTES = 2*1024*1024
# Journal room per endpoint and 10 ms quantum for what adapters print beside the
# checked acknowledgements. The most any recorded kit printed is verityrf's
# status line on every reply, about 1 KiB a quantum.
QUANTUM_JOURNAL_BYTES = 2048


def event_journal_bytes(cell):
    """The journal bound the runner enforces, refusing past it, so also its reservation."""
    if 'workload' in cell['resolved']:
        return cell['resolved']['workload']['journal_bytes']
    r = cell['resolved']
    endpoints, chunk = len(r['endpoints']), r['native_controls']['host_chunk_bytes']
    chunks = sum(-(-n//chunk) for n in r['scenario']['lengths'])*len(r['directions'])
    # Each host chunk is journaled in hex with its reply; delivered data is hex
    # up to the delivery refusal; 1 MiB holds lifecycle commands and the end record.
    return (1024*1024 + chunks*(2*chunk+1024) + endpoints*2*DELIVERY_BYTES
            + endpoints*((r['observation_samples']+479)//480)*QUANTUM_JOURNAL_BYTES)


def audio_bytes(cell):
    # Four unclipped f64 streams: TX A/B and RX A/B.
    if cell['capability']['status'] != 'ready':
        return 0
    return cell['resolved'].get('capture_samples', cell['resolved']['observation_samples'])*32


def reservation(cell):
    # Audio, bounded events/metadata, plus cleanup margin. Space is reserved
    # before a process is launched.
    if cell['capability']['status'] != 'ready':
        return 65536+3*len(canonical(cell))
    return audio_bytes(cell) + 32*1024*1024 + 3*len(canonical(cell)) + event_journal_bytes(cell)


def plan_reservation(cells, retention):
    """Bytes a whole plan needs under its retention policy.

    A pruning policy still holds one cell's audio while that cell runs. Failures
    are unknown in advance; each cell's start checks their kept audio against the
    budget."""
    if retention not in CELL_RETENTION:
        return sum(reservation(c) for c in cells)
    kept = sum(audio_bytes(c) for c in cells if retention == 'failures-and-controls' and c['self_control'])
    return sum(reservation(c)-audio_bytes(c) for c in cells) + kept + max(map(audio_bytes, cells), default=0)


def exclusive_json(path, value):
    path = Path(path)
    durable_mkdir(path.parent)
    # Publish a complete document atomically without replacing an existing one.
    temporary = path.with_name('.'+path.name+'.'+uuid.uuid4().hex)
    try:
        with temporary.open('xb') as f:
            f.write(canonical(value)+b'\n')
            f.flush()
            os.fsync(f.fileno())
        os.link(temporary, path)
        fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def durable_mkdir(path):
    missing = []
    parent = Path(path)
    while not parent.exists():
        missing.append(parent)
        parent = parent.parent
    Path(path).mkdir(parents=True, exist_ok=True)
    for directory in reversed(missing):
        fsync_directory(directory.parent)
    fsync_directory(path)


def fsync_directory(path):
    portable.fsync_directory(path)


@defer_termination()
def read_journal(path):
    """Only newline-terminated records commit an append; discard a torn tail."""
    path = Path(path)
    if not path.exists():
        return []
    raw = path.read_bytes()
    end = raw.rfind(b'\n')+1
    events = [json.loads(line) for line in raw[:end].splitlines()]
    if end != len(raw):
        with path.open('r+b') as stream:
            stream.truncate(end)
            stream.flush()
            os.fsync(stream.fileno())
    return events


def append_journal(path, event):
    path = Path(path)
    read_journal(path)
    with path.open('ab') as f:
        f.write(canonical(event)+b'\n')
        f.flush()
        os.fsync(f.fileno())
    fsync_directory(path.parent)


def selected_observation(attempts):
    return next((i for i, a in enumerate(attempts) if a.get('valid_protocol_observation')), None)


def statistics(plan, rows):
    """Supplementary delivery inference: SNR ladders and any declared sequential test."""
    from interop_metrics import requested_level_eligible
    from verdict_stats import adjust, exceedance, sequential_verdict, threshold
    observed = {r.get('cell_id'): r for r in rows}
    def delivered(cell):
        r = observed.get(cell['cell_id'])
        if not r or not r.get('valid_protocol_observation') or not r.get('connection_attempted'):
            return None
        return (r.get('protocol_outcome') == 'delivery' and r.get('coverage') != 'unexercised'
                and r.get('termination') != 'integrity-failure' and requested_level_eligible(r))
    def key(cell, ladder=False):
        snr = cell['channel'].get('snr_db')
        def channel(value):
            if not value:
                return None
            value = {k: v for k, v in value.items() if k != 'replicate'}
            if ladder and value.get('snr_db') == snr:
                value['snr_db'] = 'ladder'
            return value
        # Realized fault events differ by replicate; the declaration is the condition.
        return digest({k: v for k, v in cell.items() if k not in ('cell_id', 'replicate', 'channel', 'reverse_channel', 'audio_faults')}
                      | dict(channel=channel(cell['channel']), reverse_channel=channel(cell['reverse_channel']))
                      | ({'audio_faults': cell['audio_faults']['declared']} if 'audio_faults' in cell else {}))
    def label(cell, ladder=False):
        channel = cell['channel']
        return dict(a=cell['a'], b=cell['b'], caller=cell['caller'], bandwidth_hz=cell['bandwidth_hz'],
                    scenario=cell['scenario'], model=channel['model'],
                    **({} if ladder else dict(snr_db=channel.get('snr_db') if channel.get('noise_enabled') else None)),
                    **{k: channel[k] for k in ('impulsive', 'interferers') if k in channel},
                    **({'reverse_interferers': cell['reverse_channel']['interferers']}
                       if 'interferers' in (cell['reverse_channel'] or {}) else {}),
                    **({'audio_faults': cell['audio_faults']['declared']} if 'audio_faults' in cell else {}),
                    **({'front_end': cell['front_end']['declared']} if 'front_end' in cell else {}))
    ready = [c for c in plan['cells'] if c['capability']['status'] == 'ready']
    streams, ladders = {}, {}
    for cell in ready:
        streams.setdefault(key(cell), []).append(cell)
        if cell['channel'].get('noise_enabled'):
            ladders.setdefault(key(cell, ladder=True), []).append(cell)
    result = dict(scope='supplementary: no verdict or count above depends on these figures', thresholds=[
        dict(condition=label(cells[0], ladder=True), **threshold(
            (c['channel']['snr_db'], d, c['replicate']) for c in cells if (d := delivered(c)) is not None))
        for cells in ladders.values() if len({c['channel']['snr_db'] for c in cells}) > 1])
    design = plan.get('sequential')
    if design:
        tests, pvalues = {}, {}
        for name, cells in streams.items():
            outcomes = [delivered(c) for c in sorted(cells, key=lambda c: c['replicate'])]
            seen = [o for o in outcomes if o is not None]
            tests[name] = dict(condition=label(cells[0]), **sequential_verdict(design, outcomes),
                               fixed_sample=dict(trials=len(seen), delivered=sum(seen)))
            if seen:
                pvalues[name] = exceedance(sum(seen), len(seen), design['declaration']['fails_at'])
        family = adjust(pvalues, design['declaration']['alpha'])
        for name, adjusted in family.pop('results').items():
            tests[name]['fixed_sample'].update(adjusted)
        result['sequential'] = dict(design=design, streams=tests, multiplicity=family | dict(
            test='exact one-sided binomial test of delivery probability <= fails_at over every valid trial'))
    return result


class EvidenceCache:
    """Reuse file contents only while their filesystem identity remains unchanged."""
    def __init__(self):
        self.files = {}

    def read(self, path, kind, read):
        path = Path(path)
        stat = path.stat()
        signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        key = (kind, path)
        saved = self.files.get(key)
        if saved is None or saved[0] != signature:
            saved = (signature, read(path))
            self.files[key] = saved
        return saved[1]

    def json(self, path):
        return self.read(path, 'json', lambda p: json.loads(p.read_text()))

    def sha256(self, path):
        from interop_kit import sha256
        return self.read(path, 'sha256', sha256)


def artifact_inventory(directory, *, sha256=None):
    if sha256 is None:
        from interop_kit import sha256
    return {p.relative_to(directory).as_posix(): dict(bytes=p.stat().st_size, sha256=sha256(p))
            for p in directory.rglob('*') if p.is_file() and p.relative_to(directory).as_posix() not in ('result.json', 'interrupted.json', 'cleanup.json')}


ATTEMPT_PCM=frozenset(('tx-a.f64le','tx-b.f64le','rx-a.f64le','rx-b.f64le'))


def verify_observation(directory, row, cell, plan, removed=None, *, inventory_reader=artifact_inventory):
    if (row.get('plan_sha256') != plan['plan_sha256'] or row.get('cell_id') != cell['cell_id'] or
            row.get('attempt_id') != directory.name or canonical(row.get('condition', cell)) != canonical(cell)):
        raise ValueError(f'observation binding differs at {directory}; restore the complete original run bundle')
    inventory = row.get('artifacts')
    if not isinstance(inventory, dict):
        raise ValueError(f'artifact inventory missing at {directory}; restore the complete original run bundle')
    for name in inventory:
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or (directory/relative).is_symlink():
            raise ValueError(f'unsafe artifact path: {name}')
    actual=inventory_reader(directory)
    for name,receipt in (removed or {}).items():
        if name not in ATTEMPT_PCM or inventory.get(name)!=receipt:
            raise ValueError('PCM retention differs from original artifact inventory')
        if name not in actual:actual[name]=receipt
    if actual != inventory:
        raise ValueError(f'artifact bytes, size or inventory differ at {directory}; restore the complete original run bundle')
    return row


def verify_abandoned_workers(attempt):
    from interop_ipc import live_group_members
    from sweep_runner import process_identity
    import subprocess
    records = list(attempt.glob('*/process.json'))
    for path in records:
        record = json.loads(path.read_text())
        pgid = record['process_group']
        if type(pgid) is not int or pgid <= 0:
            raise ValueError(f'invalid unfinished worker ownership at {path}')
        if live_group_members(pgid):
            try:
                actual = process_identity(record['pid'])
            except subprocess.CalledProcessError:
                actual = None
            expected = record.get('start_identity')
            if not expected or actual != expected:
                raise ValueError(f'unfinished worker group identity changed at {path}: expected start {expected!r}, detected {actual!r}; ownership cannot be verified; do not signal a stored PID; verify the original workers before resuming')
            raise ValueError(f'unfinished worker group recorded at {path} is still live; stop the original runner or verify and stop its owned workers before resuming; recorded PIDs are never signalled by resume')
    return dict(cleanup_status='ok' if records else 'unknown')


class RunStore:
    def __init__(self, root, plan, *, resume=False):
        verify_plan(plan)
        self.root, self.plan = Path(root), plan
        self.root.mkdir(parents=True, exist_ok=resume)
        if resume:
            if canonical(json.loads((self.root/'plan.json').read_text())) != canonical(plan):
                raise ValueError('resume plan differs')
        else:
            exclusive_json(self.root/'plan.json', plan)
            exclusive_json(self.root/'metadata.json', dict(schema='hfinterop.run/2' if plan['schema']=='hfinterop.expanded-sweep/2' else 'hfinterop.run/1', plan_sha256=plan['plan_sha256'],
                                                          created_ns=time.time_ns(), retention=plan['retention']))
        self.history = self.root/'index.jsonl'
        self._cell_ids = {cell['cell_id'] for cell in plan['cells']}
        self._history_signature = None
        self._history_entries = []
        self._cell_entries = {}
        self._event_entries = {}
        self._prepare_pins = {}
        self._retention_by_cell = {}
        self._retention_indexed = 0
        self._verification = None

    @contextmanager
    def verification(self):
        # A reporting pass can share immutable evidence, but later calls must detect edits.
        if self._verification is not None:
            yield
            return
        self._verification = EvidenceCache()
        try:
            yield
        finally:
            self._verification = None

    def _json(self, path):
        return self._verification.json(path) if self._verification is not None else json.loads(path.read_text())

    def _inventory(self, directory):
        return artifact_inventory(directory, sha256=self._verification.sha256 if self._verification is not None else None)

    @defer_termination()
    def log(self, event):
        self._refresh_history()
        raw = canonical(dict(time_ns=time.time_ns(), **event))+b'\n'
        with self.history.open('ab') as f:
            offset = f.tell()
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        fsync_directory(self.root)
        self._index_event(json.loads(raw), offset, len(raw))
        self._history_signature = self._journal_signature()

    def _journal_signature(self):
        try:
            stat = self.history.stat()
        except FileNotFoundError:
            return ()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns

    def _index_event(self, event, offset, size):
        # Full results are recovery evidence, not resident index data.
        metadata = {k:v for k,v in event.items() if k != 'files'}
        if event['event'] == 'prepare-finalization':
            self._prepare_pins[offset] = (digest({k:v for k,v in event.items() if k != 'time_ns'}),
                                          {k:digest(v) for k,v in event['files'].items()})
        entry = (offset, size, metadata, 'files' in event)
        self._history_entries.append(entry)
        self._cell_entries.setdefault(event.get('cell_id'), []).append(entry)
        self._event_entries.setdefault(event['event'], []).append(entry)

    @defer_termination()
    def _refresh_history(self):
        """Only newline-terminated records commit an append; discard a torn tail."""
        signature = self._journal_signature()
        if signature == self._history_signature:
            return
        # An external rewrite must not leave stale integrity evidence in memory.
        self._history_signature = None
        self._history_entries = []
        self._cell_entries = {}
        self._event_entries = {}
        self._prepare_pins = {}
        self._retention_by_cell = {}
        self._retention_indexed = 0
        if signature:
            with self.history.open('rb') as stream:
                while True:
                    offset = stream.tell()
                    line = stream.readline()
                    if not line:
                        break
                    if not line.endswith(b'\n'):
                        with self.history.open('r+b') as tail:
                            tail.truncate(offset)
                            tail.flush()
                            os.fsync(tail.fileno())
                        break
                    self._index_event(json.loads(line), offset, len(line))
        self._history_signature = self._journal_signature()

    def _read_events(self, entries):
        events = []
        stream = None
        try:
            for offset, size, metadata, has_files in entries:
                if has_files:
                    if stream is None:
                        stream = self.history.open('rb')
                    stream.seek(offset)
                    events.append(json.loads(stream.read(size)))
                else:
                    events.append(copy.deepcopy(metadata))
        finally:
            if stream is not None:
                stream.close()
        return events

    def history_events(self):
        self._refresh_history()
        return self._read_events(self._history_entries)

    def _cell_events(self, cell, *, include_files=True):
        self._refresh_history()
        entries = self._cell_entries.get(cell['cell_id'], ())
        return self._read_events(entries) if include_files else [entry[2] for entry in entries]

    def complete_finalization(self, prepare, events):
        """Publish only bytes authenticated by a previously durable intent."""
        cell_id, attempt_id = prepare['cell_id'], prepare['attempt_id']
        if (cell_id not in self._cell_ids or Path(attempt_id).name != attempt_id or
                prepare.get('plan_sha256') != self.plan['plan_sha256']):
            raise ValueError('finalization binding integrity failure')
        attempt = self.root/'attempts'/cell_id/attempt_id
        files, pins = prepare['files'], prepare['digests']
        kind = prepare['commit_event']
        expected_names = {'result.json'} if kind == 'finished' else {'cleanup.json', 'interrupted.json'}
        if kind not in ('finished', 'interrupted') or set(files) != expected_names or set(pins) != expected_names:
            raise ValueError('finalization inventory integrity failure')
        if not attempt.is_dir() or any(digest(value) != pins[name] for name, value in files.items()):
            raise ValueError('prepared metadata digest integrity failure')
        pin = digest({k:v for k,v in prepare.items() if k != 'time_ns'})
        commits = [e for e in events if e.get('cell_id') == cell_id and
                   e.get('attempt_id') == attempt_id and e['event'] == kind]
        for commit in commits:
            if (commit.get('prepare_sha256') != pin or
                    any(commit.get(name.removesuffix('.json')+'_sha256') != pins[name] for name in files)):
                raise ValueError('finalization commit integrity failure')
        for name, value in files.items():
            path = attempt/name
            if path.exists():
                if path.is_symlink() or digest(json.loads(path.read_text())) != pins[name]:
                    raise ValueError(f'attempt metadata digest integrity failure at {path}')
            elif commits:
                raise ValueError(f'attempt integrity failure: missing {path}')
            else:
                exclusive_json(path, value)
            # A crash can leave the private atomic-publication temporary link.
            # It is never observation evidence; only this prepared name is reserved.
            for temporary in attempt.glob('.'+name+'.*'):
                suffix = temporary.name.removeprefix('.'+name+'.')
                if len(suffix) == 32 and all(c in '0123456789abcdef' for c in suffix):
                    temporary.unlink()
        if not commits:
            self.log(dict(event=kind, cell_id=cell_id, attempt_id=attempt_id, prepare_sha256=pin,
                          **{name.removesuffix('.json')+'_sha256': value for name, value in pins.items()}))

    @defer_termination()
    def finalize(self, cell, attempt, files, kind):
        events = self._cell_events(cell, include_files=False)
        if any(e.get('cell_id') == cell['cell_id'] and e.get('attempt_id') == attempt.name and
               e['event'] in ('prepare-finalization', 'finished', 'interrupted') for e in events):
            raise FileExistsError('attempt already has finalization evidence; resume the run')
        prepare = dict(event='prepare-finalization', cell_id=cell['cell_id'], attempt_id=attempt.name,
                       plan_sha256=self.plan['plan_sha256'], commit_event=kind,
                       files=files, digests={name:digest(value) for name, value in files.items()})
        self.log(prepare)
        self.complete_finalization(prepare, events)

    def recover_finalizations(self, cell, *, repair=True):
        events = self._cell_events(cell, include_files=False)
        seen = set()
        for entry in self._cell_entries.get(cell['cell_id'], ()):
            offset, _, event, _ = entry
            if event['event'] != 'prepare-finalization':
                continue
            attempt_id = event['attempt_id']
            if attempt_id in seen:
                raise ValueError('duplicate finalization intent integrity failure')
            seen.add(attempt_id)
            kind = event['commit_event']
            commits = [e for e in events if e.get('attempt_id') == attempt_id and e['event'] == kind]
            if not commits:
                if not repair:raise ValueError('report-only requires committed finalization evidence')
                self.complete_finalization(self._read_events([entry])[0], events)
                continue
            pin, pins = self._prepare_pins[offset]
            names = {'result.json'} if kind == 'finished' else {'cleanup.json', 'interrupted.json'}
            if (kind not in ('finished', 'interrupted') or Path(attempt_id).name != attempt_id
                    or event.get('plan_sha256') != self.plan['plan_sha256']
                    or set(pins) != names or pins != event['digests']):
                raise ValueError('prepared metadata digest integrity failure')
            for commit in commits:
                if (commit.get('prepare_sha256') != pin or
                        any(commit.get(name.removesuffix('.json')+'_sha256') != value for name,value in pins.items())):
                    raise ValueError('finalization commit integrity failure')
            for name in names:
                path = self.root/'attempts'/cell['cell_id']/attempt_id/name
                if path.is_symlink() or not path.is_file():
                    raise ValueError(f'attempt integrity failure: missing or unsafe {path}')
        return self._cell_events(cell, include_files=False)

    def attempts(self, cell):
        root = self.root/'attempts'/cell['cell_id']
        self._refresh_history()
        for _, _, event, _ in self._cell_entries.get(cell['cell_id'], ()):
            if event.get('cell_id') == cell['cell_id'] and event['event'] == 'started':
                attempt_id = event['attempt_id']
                if Path(attempt_id).name != attempt_id:
                    raise ValueError('attempt start binding integrity failure')
                attempt = root/attempt_id
                if not attempt.is_dir() or not (attempt/'start.json').is_file():
                    raise ValueError(f'attempt integrity failure: journaled start {attempt_id} has missing evidence; '
                                     'cleanup remains unknown; restore the complete original run bundle')
        return sorted(root.glob('*'))

    def verified_attempts(self, cell, *, recover=True):
        """Verify independently retained digests before interpreting attempt fields."""
        records = {}
        if self.history.exists():
            for event in self.recover_finalizations(cell, repair=recover):
                if event.get('cell_id') == cell['cell_id']:
                    if event['event'] == 'finished':
                        records[(event['attempt_id'], 'result.json')] = event['result_sha256']
                    elif event['event'] == 'interrupted':
                        records[(event['attempt_id'], 'cleanup.json')] = event.get('cleanup_sha256')
                        if 'interrupted_sha256' in event:
                            records[(event['attempt_id'], 'interrupted.json')] = event['interrupted_sha256']
        attempts = self.attempts(cell)
        retained = self.pruned_artifacts(cell)
        rows = []
        verified = {}
        for attempt_id, name in records:
            path = self.root/'attempts'/cell['cell_id']/attempt_id/name
            if not path.is_file():
                raise ValueError(f'attempt integrity failure: missing {attempt_id}/{name}')
            if name == 'interrupted.json' and digest(self._json(path)) != records[(attempt_id, name)]:
                raise ValueError(f'attempt metadata digest integrity failure at {path}')
        for attempt in attempts:
            row = {}
            finalized = False
            for name in ('cleanup.json', 'result.json'):
                path = attempt/name
                if not path.exists():
                    continue
                value = self._json(path)
                expected = records.get((attempt.name, name))
                if expected is None or digest(value) != expected:
                    raise ValueError(f'attempt metadata digest integrity failure at {path}; restore the complete original run bundle')
                if name == 'result.json':
                    try:
                        try:
                            self._verify_retained(attempt, value, cell, expected, retained.get(attempt.name))
                        except (ValueError, FileNotFoundError):
                            # A live runner may authorize and delete PCM after this reader's snapshot.
                            late = self.pruned_artifacts(cell).get(attempt.name)
                            if not late or late == retained.get(attempt.name):
                                raise
                            self._verify_retained(attempt, value, cell, expected, late)
                    except (ValueError, FileNotFoundError) as exc:
                        self.log(dict(event='artifact-integrity-failure', cell_id=cell['cell_id'], attempt_id=attempt.name, reason=str(exc)))
                        raise
                    verified[attempt.name] = value
                    finalized = True
                row = value
            rows.append((attempt, row, finalized))
        selection = self.root/'cells'/f"{cell['cell_id']}.json"
        if selection.exists():
            saved = json.loads(selection.read_text())
            chosen = verified.get(saved.get('attempt_id'))
            if (saved.get('cell_id') != cell['cell_id'] or chosen is None or
                    saved.get('result_sha256') != digest(chosen)):
                raise ValueError('selected observation identity integrity failure')
        return rows

    def _verify_retained(self, attempt, row, cell, expected, removal):
        if removal and removal['result_sha256']!=expected:
            raise ValueError('PCM retention result identity differs')
        verify_observation(attempt, row, cell, self.plan, removal['files'] if removal else None, inventory_reader=self._inventory)

    def _retention_manifest(self,event):
        name=event['manifest']
        if Path(name).name!=name:raise ValueError('unsafe PCM retention manifest')
        path=self.root/'retention'/name
        if path.is_symlink() or not path.is_file():raise ValueError('missing PCM retention manifest')
        manifest=self._json(path)
        if (manifest.get('schema')!='hfinterop.pcm-retention/1' or digest(manifest)!=event['sha256']
                or manifest['plan_sha256']!=self.plan['plan_sha256']):
            raise ValueError('PCM retention manifest integrity failure')
        return manifest

    def pruned_artifacts(self,cell):
        retained={}
        self._refresh_history()
        events=self._event_entries.get('pcm-prune-authorized', ())
        # Earlier batches need no repeated manifest scans to establish that a new cell is unpruned.
        for _,_,event,_ in events[self._retention_indexed:]:
            manifest=self._retention_manifest(event)
            for cell_id in {entry['cell_id'] for entry in manifest['attempts']}:
                self._retention_by_cell.setdefault(cell_id,[]).append(event)
            self._retention_indexed+=1
        for event in self._retention_by_cell.get(cell['cell_id'],()):
            manifest=self._retention_manifest(event)
            entries=[entry for entry in manifest['attempts'] if entry['cell_id']==cell['cell_id']]
            if not entries:raise ValueError('PCM retention cell identity differs')
            if 'report' not in manifest:
                if self.plan['retention'] not in CELL_RETENTION or manifest.get('policy')!=self.plan['retention']:
                    raise ValueError('PCM retention policy differs from plan')
            else:
                report=manifest['report']
                if Path(report).name!=report or not report.startswith('report-'):raise ValueError('unsafe retained report')
                directory=self.root.parent/report
                if directory.is_symlink() or self._inventory(directory)!=manifest['report_files']:
                    raise ValueError('retained report integrity failure')
            for entry in entries:
                if entry['attempt_id'] in retained:raise ValueError('duplicate PCM retention attempt')
                if not set(entry['files'])<=ATTEMPT_PCM:raise ValueError('unsafe PCM retention inventory')
                retained[entry['attempt_id']]=entry
        return retained

    def prune_pcm(self,report,attempts,*,locked=False,deadline=None):
        """Remove only explicitly owned attempt PCM after durable report publication."""
        if self.plan['retention']!='batch-pcm-after-report/1':raise ValueError('plan does not authorize PCM pruning')
        if (self.root/'retention').is_symlink():raise ValueError('unsafe PCM retention directory')
        report=Path(report)
        with (nullcontext() if locked else (self.root/'.run.lock').open('a')) as lock:
            if not locked:
                try:portable.try_lock(lock)
                except BlockingIOError:raise ValueError('cannot prune an active run')
            if (report.parent.resolve()!=self.root.parent.resolve() or report.is_symlink()
                    or not report.name.startswith('report-')):
                raise ValueError('retention requires a sibling report generation')
            complete=json.loads((report/'complete.json').read_text())
            if complete.get('schema')!='hfinterop.throughput-batch/1':raise ValueError('report generation is not complete')
            if not all((report/name).is_file() for name in ('throughput.json','throughput.csv','observations.jsonl','summary.txt')):
                raise ValueError('report generation is missing exports')
            entries=[]
            for cell,attempt in attempts:
                if deadline is not None and time.monotonic()>=deadline:raise TimeoutError('reporting allowance exhausted')
                expected=self.root/'attempts'/cell['cell_id']/attempt.name
                if attempt!=expected or any(p.is_symlink() for p in (self.root/'attempts',attempt.parent,attempt)):
                    raise ValueError('unsafe attempt retention path')
                row=next((r for p,r,final in self.verified_attempts(cell) if p==attempt and final),None)
                if row is None or row.get('cleanup_status')!='ok':raise ValueError('PCM retention requires finalized cleanup')
                binding=dict(run=self.root.name,cell_id=cell['cell_id'],attempt_id=attempt.name,result_sha256=digest(row))
                if binding not in complete['attempts']:raise ValueError('attempt is outside this report batch')
                if self.pruned_artifacts(cell).get(attempt.name):raise ValueError('attempt PCM already has retention evidence')
                entries.append(dict(cell_id=cell['cell_id'],attempt_id=attempt.name,result_sha256=digest(row),
                                    files={k:v for k,v in row['artifacts'].items() if k in ATTEMPT_PCM}))
            if not entries:return
            if deadline is not None and time.monotonic()>=deadline:raise TimeoutError('reporting allowance exhausted')
            # A durable authorization explains any deletion prefix left by interruption.
            for path in report.rglob('*'):
                if path.is_symlink():raise ValueError('unsafe report artifact')
                if path.is_file():
                    portable.fsync_file(path)
            fsync_directory(report)
            fsync_directory(report.parent)
            self._prune(report.name+'.json',dict(report=report.name,report_files=artifact_inventory(report)),entries)

    def _prune(self,name,authority,entries):
        manifest=dict(schema='hfinterop.pcm-retention/1',plan_sha256=self.plan['plan_sha256'],**authority,attempts=entries)
        path=self.root/'retention'/name
        try:exclusive_json(path,manifest)
        except FileExistsError:
            # An interrupted authorization left only its manifest; nothing was deleted yet.
            if path.is_symlink() or digest(json.loads(path.read_text()))!=digest(manifest):
                raise ValueError('PCM retention manifest differs') from None
        self.log(dict(event='pcm-prune-authorized',manifest=name,sha256=digest(manifest)))
        self._unlink(name,manifest)

    def _unlink(self,name,manifest):
        for entry in manifest['attempts']:
            attempt=self.root/'attempts'/entry['cell_id']/entry['attempt_id']
            for file in entry['files']:portable.remove(attempt/file)
            fsync_directory(attempt)
        self.log(dict(event='pcm-pruned',manifest=name,sha256=digest(manifest)))

    def retain(self,cell,attempt,row=None):
        """Apply a per-attempt retention policy to a durably finished or interrupted attempt."""
        policy=self.plan['retention']
        if policy not in CELL_RETENTION:return
        if row is None:
            # An interrupted attempt has no inventory; its receipts are taken here.
            from interop_kit import sha256
            pcm={name:dict(bytes=(attempt/name).stat().st_size,sha256=sha256(attempt/name))
                 for name in sorted(ATTEMPT_PCM) if (attempt/name).is_file()}
        else:
            pcm={k:v for k,v in row['artifacts'].items() if k in ATTEMPT_PCM}
        if not pcm:return
        reason=None
        if policy=='failures-and-controls':
            reason=('control' if cell['self_control'] else
                    'failure' if row is None or not (row.get('valid_protocol_observation') and row.get('protocol_outcome')=='delivery'
                                                     and row.get('cleanup_status')=='ok') else None)
        entry=dict(cell_id=cell['cell_id'],attempt_id=attempt.name,result_sha256=None if row is None else digest(row),
                   files={} if reason else pcm,kept=pcm if reason else {},reason=reason)
        self._prune(f'attempt-{attempt.name}.json',dict(policy=policy),[entry])

    def settle_retention(self):
        """Finish retention an interruption left between a durable result and its deletions."""
        if self.plan['retention'] not in CELL_RETENTION:return
        self._refresh_history()
        pruned={e['manifest'] for _,_,e,_ in self._event_entries.get('pcm-pruned',())}
        authorized={e['manifest']:e for _,_,e,_ in self._event_entries.get('pcm-prune-authorized',())}
        cells={c['cell_id']:c for c in self.plan['cells']}
        events=[*self._event_entries.get('finished',()),*self._event_entries.get('interrupted',())]
        for _,_,event,_ in events:
            name=f"attempt-{event['attempt_id']}.json"
            if name in pruned:continue
            if name in authorized:
                self._unlink(name,self._retention_manifest(authorized[name]))
                continue
            cell=cells[event['cell_id']]
            attempt=self.root/'attempts'/cell['cell_id']/event['attempt_id']
            if event['event']=='interrupted':
                self.retain(cell,attempt)
                continue
            row=json.loads((attempt/'result.json').read_text())
            if digest(row)!=event['result_sha256']:raise ValueError(f'attempt metadata digest integrity failure at {attempt}')
            self.retain(cell,attempt,row)

    def selected(self, cell, *, verified=None, publish=True):
        # Recover selection after interruption between finalized receipt and selection.
        for path, result, finalized in (self.verified_attempts(cell) if verified is None else verified):
            if finalized and result.get('valid_protocol_observation'):
                selection = self.root/'cells'/f"{cell['cell_id']}.json"
                if not selection.exists() and not publish:return result
                if not selection.exists():
                    exclusive_json(selection, dict(cell_id=cell['cell_id'], attempt_id=path.name,
                                                    result_sha256=digest(result)))
                    self.log(dict(event='selected', cell_id=cell['cell_id'], attempt_id=path.name))
                saved = json.loads(selection.read_text())
                if saved['attempt_id'] != path.name or saved['result_sha256'] != digest(result):
                    raise ValueError('selected observation identity mismatch')
                return result
        if (self.root/'cells'/f"{cell['cell_id']}.json").exists():
            raise ValueError('selected observation identity has no valid finalized result')
        return None

    def begin(self, cell):
        if self.selected(cell):
            return None
        previous = self.attempts(cell)
        for p in previous:
            if not (p/'result.json').exists() and not (p/'interrupted.json').exists():
                cleanup = verify_abandoned_workers(p)
                self.finalize(cell, p, {'cleanup.json': cleanup,
                    'interrupted.json': dict(infrastructure_status='interrupted', valid_protocol_observation=False)}, 'interrupted')
                self.retain(cell, p)
        need = reservation(cell)
        used = sum(p.stat().st_size for p in self.root.rglob('*') if p.is_file())
        if need+used > self.plan['disk_budget_bytes'] or need > shutil.disk_usage(self.root).free:
            self.log(dict(event='storage-exhausted', cell_id=cell['cell_id'], needed_bytes=need, used_bytes=used))
            raise OSError('disk budget cannot reserve bounded audio and metadata')
        attempt = self.root/'attempts'/cell['cell_id']/f'{len(previous):06d}-{uuid.uuid4().hex}'
        durable_mkdir(attempt)
        exclusive_json(attempt/'start.json', dict(cell=cell, reservation_bytes=need, attempt_id=attempt.name))
        self.log(dict(event='started', cell_id=cell['cell_id'], attempt_id=attempt.name, reservation_bytes=need))
        return attempt

    def finish(self, cell, attempt, result):
        if 'artifacts' not in result:
            result = dict(result, artifacts=artifact_inventory(attempt))
        result = dict(result, cell_id=cell['cell_id'], attempt_id=attempt.name, plan_sha256=self.plan['plan_sha256'])
        self.finalize(cell, attempt, {'result.json': result}, 'finished')
        self.selected(cell)
        for path in attempt.rglob('*'):
            if path.is_file(): path.chmod(0o444)
        self.retain(cell, attempt, result)

    def row(self, cell, *, verified=None, publish_selection=True):
        verified = self.verified_attempts(cell) if verified is None else verified
        selected = self.selected(cell, verified=verified, publish=publish_selection)
        cleanup = [dict(attempt_id=p.name, status=r.get('cleanup_status', 'unknown')) for p,r,_ in verified]
        if selected:
            return dict(selected, attempt_cleanup=cleanup)
        if verified and verified[-1][2]:
            return dict(verified[-1][1], attempt_cleanup=cleanup)
        return self.missing_row(cell, verified[-1][0].name if verified else None, cleanup)

    def missing_row(self, cell, attempt_id=None, cleanup=None):
        from sweep_runner import base_row
        return dict(base_row(cell,None) if cell['channel']['schema']=='hfinterop.channel/2' else {},cell_id=cell['cell_id'], condition=cell,
                    attempt_id=attempt_id, valid_protocol_observation=False, protocol_outcome=None,
                    infrastructure_status='interrupted' if attempt_id else 'not-run',
                    reason='attempt has no finalized result' if attempt_id else 'cell was not launched',
                    cleanup_status='unknown' if attempt_id else 'not-started', attempt_cleanup=cleanup or [])

    def cleanup_history(self, cell):
        return [dict(attempt_id=attempt.name, status=row.get('cleanup_status', 'unknown'))
                for attempt, row, _ in self.verified_attempts(cell)]

    def export(self, *, rows=None):
        if rows is None:
            with self.verification():
                rows = [self.row(cell) for cell in self.plan['cells']]
        report = aggregate(rows, requested=len(self.plan['cells']))
        report['attempts'] = sum(len(r['attempt_cleanup']) for r in rows)
        report['interrupted_attempts'] = sum(not (self.root/'attempts'/r['cell_id']/a['attempt_id']/'result.json').exists()
                                             for r in rows for a in r['attempt_cleanup'])
        # Matrix-wide rates describe accounting only. Inferential summaries are
        # additionally partitioned by every condition, including caller/surface.
        from interop_metrics import comparison_conditions
        grouped = {}
        for row in rows:
            if 'condition' not in row:
                continue
            condition = comparison_conditions(row)
            key = digest(condition)
            grouped.setdefault(key, dict(condition=condition, rows=[]))['rows'].append(row)
        report['condition_groups'] = {key: dict(condition=value['condition'], summary=aggregate(value['rows'], requested=len(value['rows'])))
                                      for key, value in grouped.items()}
        if not any('workload' in c['resolved'] for c in self.plan['cells']):
            try:
                report['statistics'] = statistics(self.plan, rows)
            except Exception as error:
                # Exit status and the accounting are a contract; supplementary figures never break them.
                report['statistics'] = dict(error=f'{type(error).__name__}: {error}')
        self._refresh_history()
        # Journal-pinned manifests suffice for counting; row verification checks report folders.
        deleted = [f for _, _, event, _ in self._event_entries.get('pcm-prune-authorized', ())
                   for entry in self._retention_manifest(event)['attempts'] for f in entry['files'].values()]
        kept = [p.stat().st_size for p in self.root.glob('attempts/*/*/*.f64le') if p.name in ATTEMPT_PCM]
        report['retention'] = dict(policy=self.plan['retention'], deleted_files=len(deleted),
                                   deleted_bytes=sum(f['bytes'] for f in deleted), kept_files=len(kept), kept_bytes=sum(kept))
        generation = len(list(self.root.glob('summary-*.json')))
        exclusive_json(self.root/f'summary-{generation:06d}.json', report)
        fields = ['cell_id', 'attempt_id', 'protocol_outcome', 'infrastructure_status', 'cleanup_status',
                  'connected', 'termination', 'terminal_sample', 'useful_bits', 'observation_samples',
                  'caller', 'a', 'b', 'bandwidth_hz', 'scenario', 'model', 'snr_db', 'replicate', 'transfers_json']
        if self.plan['schema']=='hfinterop.expanded-sweep/2':fields.append('propagation_conditions_json')
        with (self.root/f'rows-{generation:06d}.csv').open('x', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for r in rows:
                condition = r.get('condition', {})
                flat = {k: r.get(k, condition.get(k)) for k in fields}
                flat.update(model=condition.get('channel', {}).get('model'), snr_db=condition.get('channel', {}).get('snr_db'),
                            transfers_json=canonical(r.get('transfers', [])).decode())
                if 'propagation_conditions_json' in fields:
                    flat['propagation_conditions_json']=canonical(r.get('propagation_conditions')).decode()
                writer.writerow(flat)
        return report


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest='command', required=True)
    planning = commands.add_parser('plan')
    planning.add_argument('specification', type=Path)
    planning.add_argument('--out', type=Path, required=True)
    planning.add_argument('--full', action='store_true', help='Explicitly authorize a full expansion.')
    comparison = commands.add_parser('compare')
    comparison.add_argument('runs', nargs='+', type=Path)
    comparison.add_argument('--axis', action='append', required=True)
    comparison.add_argument('--out', type=Path, required=True)
    for operation in ('run', 'resume'):
        q = commands.add_parser(operation)
        q.add_argument('plan', type=Path)
        q.add_argument('--out', type=Path, required=True)
        q.add_argument('--validation', type=Path, required=True)
        q.add_argument('--full', action='store_true', help='Explicitly authorize a non-smoke matrix.')
    args = p.parse_args(sys.argv[2:] if argv is None else argv)
    if args.command == 'compare':
        from interop_metrics import compare_observations
        rows = []
        for root in args.runs:
            plan = json.loads((root/'plan.json').read_text())
            verify_plan(plan)
            store = RunStore(root, plan, resume=True)
            rows.extend(store.row(cell) for cell in plan['cells'])
        result = compare_observations(rows, axes=args.axis)
        exclusive_json(args.out, result)
        print(json.dumps(dict(compatible=result['compatible'], mismatches=result['mismatches'], out=str(args.out))))
        return 0 if result['compatible'] else 1
    if args.command == 'plan':
        spec = tomllib.loads(args.specification.read_text()) if args.specification.suffix == '.toml' else json.loads(args.specification.read_text())
        plan = expand(spec, full=args.full, directory=args.specification.parent)
        exclusive_json(args.out, plan)
        print(json.dumps(dict(cells=len(plan['cells']), maximum_simulated_seconds=plan['maximum_simulated_samples']/RATE,
                              estimated_storage_bytes=plan['estimated_audio_bytes'], dependencies=plan['dependencies'],
                              requires_full_authorization=plan['requires_full_authorization'], plan_sha256=plan['plan_sha256'],
                              sequential=plan.get('sequential', {}).get('operating'))))
        return 0
    plan = json.loads(args.plan.read_text())
    verify_plan(plan)
    if plan['requires_full_authorization'] and not args.full:
        p.error('this is not a smoke plan; --full requires an explicit operator request')
    from channel_validation import require_validation
    from sweep_runner import run
    validation = require_validation(args.validation, any(c['channel']['model'] in PRESETS or (c['reverse_channel'] or {}).get('model') in PRESETS for c in plan['cells']))
    if any(c['channel']['schema']=='hfinterop.channel/2' for c in plan['cells']):
        validation=require_validation(args.validation,True,propagation=True)
    if plan.get('harness_sha256') != harness_identity():
        p.error('harness changed after expansion; create a new plan')
    return run(RunStore(args.out, plan, resume=args.command == 'resume'), validation)
