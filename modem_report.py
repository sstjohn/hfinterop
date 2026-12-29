# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Plan, run and render a report on one named implementation through the bench's own tools.

plan resolves the implementation and each peer the way the tools will, run calls the tools one
section at a time, and render reads only their result files."""
import argparse
import csv
import functools
import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

from emissions import claims_of, passband_argument, width_argument
from interop_kit import INTEROP, git_metadata, load_kit, sha256
import portable

SCHEMA = 'hfinterop.modem-report/1'
PLAN_SCHEMA = 'hfinterop.modem-report-plan/1'
ROOT_SEED = '00000000000000000000000020261223'
MODELS = ('awgn/1', 'watterson-good/1', 'watterson-moderate/1', 'watterson-poor-midlat/1')
LADDER = (0, 5, 10, 15, 20, 25, 30)
REPLICATES = 10
DISK_BUDGET = 200 * 10**9
WINLINK_STANDARD = 'Winlink HF Modem Acceptance Standard (3 December 2026)'
RATE = 48000
CLEAN = 'identity/1'
STATES = ('passed', 'did not pass', 'not testable', 'inconclusive')
NAMED, PEER = 'named implementation calls', 'peer calls'
SENDS, PEER_SENDS = 'named implementation sends', 'peer sends'
SERIAL = ('bateleur', 'willt125')
DECLARED = 'Declared by the implementation'
PHY_TABLE = 'mil-std-188-110-serial'
REALTIME = dict(block_ms=20, cpu_kernel=True)
INTERFERENCE_SNR = 15
SIR = 10
CLASS_A = dict(model='middleton-class-a/1', A=0.1, gamma=0.1, emission_ms=10)
NO_SOURCE = 'no keyed-audio source declared (plan --interferer-source)'
FRONT_ENDS = ('ideal/1', 'data-wide/1', 'ssb-narrow/1')
FADING = dict(model='watterson-moderate/1', snr_db=20)
FAULTS = [dict(kind='dropout', seam='rx-b', ms=20, count=5, window_seconds=[5, 30]),
          dict(kind='slip', seam='rx-b', samples=-1, count=2, window_seconds=[5, 30]),
          dict(kind='underrun', seam='tx-a', ms=10, count=3, window_seconds=[5, 30])]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def seed(section, bits=128):
    return hashlib.sha256(f'{ROOT_SEED}:{section}'.encode()).hexdigest()[:bits // 4]


# Which stations speak which protocol, and whether they can run here, as the tools decide it.

@functools.cache
def families():
    from ardop.contracts import KITS as ARDOP1, BURST_KITS
    from single_impl.contracts import KITS as SINGLE, implementations
    from sweep_backends import VARA, PACTOR
    found = {'vara': tuple(VARA), 'ardop1': tuple(ARDOP1), 'ardop-burst': tuple(BURST_KITS),
             **{spec['protocol']: implementations(spec['protocol']) for spec in SINGLE.values()}}
    for station, protocols in PACTOR.items():
        for protocol in protocols:
            found.setdefault(protocol, ())
            found[protocol] += (station,)
    return found


def endpoint(protocol, station):
    """The station's resolved sweep descriptor, or why it cannot run here."""
    from sweep_backends import resolve
    try:
        descriptor = resolve(protocol, station, 'adapter-default')
    except (RuntimeError, ValueError, OSError) as error:
        return None, str(error)
    return (descriptor, None) if descriptor['status'] == 'ready' else (None, descriptor['reason'])


def screen(protocol, station):
    """The descriptor the Winlink screen accepts, or its refusal."""
    from winlink.plan import resolve_modem
    try:
        return resolve_modem(protocol, station), None
    except (RuntimeError, ValueError, OSError) as error:
        return None, str(error)


def expand_sweep(spec):
    from interop_sweep import expand
    return expand(spec, full=True)


def kit_ready(kit):
    """Why a kit's prepared selection fails its own validation, or None."""
    try:
        load_kit(kit).validate()
    except (RuntimeError, ValueError, OSError) as error:
        return str(error)
    return None


def bandwidth(settings):
    """The widest setting within the Winlink occupied-bandwidth ceiling, else the narrowest."""
    within = [hz for hz in settings if hz <= 2400]
    return max(within) if within else min(settings)


def host_interface(station):
    """The host interface hfinterop fuzz host reaches through the station's kit, or why none."""
    from host_fuzz_run import VARA_KITS, NO_HOST_SERVER
    from ardop.contracts import capabilities
    if station in VARA_KITS:
        return 'vara', None
    if station == 'signum':
        return 'ptc', None
    if station in capabilities():
        return 'ardop', None
    if station in NO_HOST_SERVER:
        return None, 'its kit has no host server'
    from single_impl.contracts import HFMODEM
    if station in HFMODEM:
        return None, 'hfinterop fuzz has no launcher for its VARA-style host interface'
    return None, 'its kit declares no VARA, ARDOP or PTC host interface'


def known():
    return sorted({s for members in families().values() for s in members} | {*SERIAL, 'linuxale'})


# Plan.

def command(*argv, ok=(0,), fresh=None, resume=None, summary=None):
    """summary names a sweep run whose latest summary must show no unrun cell for the command to be done."""
    return dict(argv=list(argv), ok=list(ok), fresh=fresh, resume=list(resume) if resume else None, summary=summary)


def section(id, title, tool, *, applies=True, reason=None, commands=(), estimate_s=0, basis=None, peers=(),
            group=None, group_title=None, **extra):
    return dict(id=id, title=title, tool=tool, applies=applies, reason=reason, commands=list(commands),
                estimate_s=round(estimate_s), estimate_basis=basis, peers=list(peers),
                group=group or id, group_title=group_title or title, **extra)


def sweep_spec(protocol, pairs, hz, replicates):
    scenario = 'pactor-acked-close' if protocol.startswith('pactor') else 'smoke-bidi'
    return dict(schema='hfinterop.sweep/1', protocol=protocol, stations=sorted({s for pair in pairs for s in pair}),
                pairs=pairs, callers=['A', 'B'], bandwidths_hz=[hz],
                bandwidth_policy='max-both' if protocol == 'ardop-burst' else 'forced-both', scenarios=[scenario],
                root_seed_hex=seed(f'sweep-{protocol}'), replicates=replicates, realization_group='modem-report/1',
                disk_budget_bytes=DISK_BUDGET, retention='failures-and-controls',
                channel=dict(conditions=[dict(model=CLEAN)] + [dict(model=m, snr_db=s) for m in MODELS for s in LADDER]))


def contacts_plan(station, peer):
    import tomllib
    plan = tomllib.loads((INTEROP / 'ardop/burst-contacts.toml').read_text())
    plan['kits'] = [station, peer]
    rates = plan['estimate']['wall_per_second']
    for kit in plan['kits']:
        rates.setdefault(kit, 1.0)
    return plan


def toml(plan):
    """The contacts plan's own shape: scalars, lists, inline tables and tables of those."""
    def value(v):
        if isinstance(v, bool):
            return 'true' if v else 'false'
        if isinstance(v, str):
            return json.dumps(v)
        if isinstance(v, (list, tuple)):
            return '[' + ', '.join(value(x) for x in v) + ']'
        if isinstance(v, dict):
            return '{ ' + ', '.join(f'{json.dumps(str(k))} = {value(x)}' for k, x in v.items()) + ' }'
        return repr(v)
    top = [f'{k} = {value(v)}' for k, v in plan.items() if not isinstance(v, dict)]
    tables = [f'\n[{k}]\n' + '\n'.join(f'{json.dumps(str(a))} = {value(b)}' for a, b in v.items())
              for k, v in plan.items() if isinstance(v, dict)]
    return '\n'.join(top) + '\n' + '\n'.join(tables) + '\n'


def contacts_seconds(plan, directory):
    from ardop.contacts import shards
    return {name: sum(item['seconds'] for item in items)
            for name, items in shards(plan, directory).items() if name.startswith('short-')}


def matrix_cells(pairs):
    from interop_matrix import cases
    return sum('unavailable' not in c for c in cases(pairs, [500, 2300, 2750]))


def interop_sections(station, protocol, name, hz, ready, replicates, out):
    """One sweep per peer, holding the cross pair and the peer's self-pair, and one for the named
    implementation's own self-pair; a peer that cannot run here is listed with the tools' reason."""
    group, title = f'interop-{name}', f'Interoperability sweep, {name} at {hz} Hz'
    sections = []
    for peer in [station, *ready]:
        id = f'{group}-{peer}'
        pairs = [[station, station]] if peer == station else [[station, peer], [peer, peer]]
        heading = f'{title}: {station} with itself' if peer == station else f'{title}: {station} with {peer}'
        spec = sweep_spec(protocol, pairs, hz, replicates)
        try:
            swept = expand_sweep(spec)
        except (RuntimeError, ValueError, OSError) as error:
            sections.append(section(id, heading, 'sweep', applies=False, reason=str(error), peers=[peer],
                                    group=group, group_title=title))
            continue
        runnable = [c for c in swept['cells'] if c['capability']['status'] == 'ready']
        if not runnable:
            reasons = sorted({c['capability']['reason'] for c in swept['cells']})
            sections.append(section(id, heading, 'sweep', applies=False, reason='; '.join(reasons), peers=[peer],
                                    group=group, group_title=title))
            continue
        base = f'sections/{id}'
        (out / base).mkdir(parents=True, exist_ok=True)
        (out / base / 'plan.json').write_text(json.dumps(swept, indent=2) + '\n')
        validation = 'sections/channel-validity/validation.json'
        tail = (f'{base}/plan.json', '--out', f'{base}/run', '--validation', validation, '--full')
        seconds = sum(c['resolved']['observation_samples'] for c in runnable) / RATE
        sections.append(section(
            id, heading, 'sweep', peers=[peer], group=group, group_title=title,
            commands=[command('sweep', 'run', *tail, ok=(0, 1), fresh=f'{base}/run', resume=('sweep', 'resume', *tail),
                              summary=f'{base}/run')],
            estimate_s=seconds + 10 * len(runnable),
            basis=f'{len(runnable)} cells: the expanded plan\'s simulated horizons plus 10 s cleanup each, at one '
                  'simulated second per wall second; process launches and cold compiles are not counted'))
    return sections


def passband_section(station, protocol, name, own, out, claims):
    """One short clean-channel self-pair transfer per bandwidth setting; each setting's 99% occupied band, judged only
    against what the operator declares for it."""
    id, title = f'passband-{name}', f'Passband, {name}'
    if protocol == 'gqtor':
        return section(id, title, 'passband', applies=False, reason='GQTor runs in the Winlink screen only')
    settings = [dict(mode=f'{hz} Hz', claim=claims.get(f'{hz} Hz', claims.get(None)), runnable=False)
                for hz in sorted(own['bandwidths_hz'])]
    spec = dict(sweep_spec(protocol, [[station, station]], own['bandwidths_hz'][0], 1),
                bandwidths_hz=sorted(own['bandwidths_hz']), callers=['A'], root_seed_hex=seed(id), retention='all-audio',
                channel=dict(conditions=[dict(model=CLEAN)]))
    try:
        swept = expand_sweep(spec)
    except (RuntimeError, ValueError, OSError) as error:
        return section(id, title, 'passband', applies=False, reason=str(error), settings=settings)
    runnable = [c for c in swept['cells'] if c['capability']['status'] == 'ready']
    if not runnable:
        return section(id, title, 'passband', applies=False, settings=settings,
                       reason='; '.join(sorted({c['capability']['reason'] for c in swept['cells']})))
    ready = {f'{c["bandwidth_hz"]} Hz' for c in runnable}
    for s in settings:
        s['runnable'] = s['mode'] in ready
    base = f'sections/{id}'
    (out / base).mkdir(parents=True, exist_ok=True)
    (out / base / 'plan.json').write_text(json.dumps(swept, indent=2) + '\n')
    tail = (f'{base}/plan.json', '--out', f'{base}/run', '--validation', 'sections/channel-validity/validation.json', '--full')
    declared = []
    for s in settings:
        if s['runnable'] and s['claim']:
            claim = s['claim']
            declared += (['--passband-width', f'{s["mode"]}={claim["width_hz"]:g}'] if 'width_hz' in claim
                         else ['--passband', f'{s["mode"]}={claim["low_hz"]:g}:{claim["high_hz"]:g}'])
    seconds = sum(c['resolved']['observation_samples'] for c in runnable) / RATE
    return section(
        id, title, 'passband', settings=settings,
        commands=[command('sweep', 'run', *tail, ok=(0, 1), fresh=f'{base}/run', resume=('sweep', 'resume', *tail),
                          summary=f'{base}/run'),
                  command('emissions', '--sweep-run', f'{base}/run', *declared, '--out', f'{base}/emissions', ok=(0, 1),
                          fresh=f'{base}/emissions')],
        estimate_s=seconds + 10 * len(runnable) + 60 * len(ready),
        basis=f'{len(runnable)} clean-channel transfers at their simulated horizons plus 10 s cleanup each, and an '
              'assumed minute of measurement per setting')


def planned_sweep(spec, base, out):
    """The sweep command and its runnable cells for a self-pair section, or None and the tool's refusal."""
    try:
        swept = expand_sweep(spec)
    except (RuntimeError, ValueError, OSError) as error:
        return None, str(error)
    runnable = [c for c in swept['cells'] if c['capability']['status'] == 'ready']
    if not runnable:
        return None, '; '.join(sorted({c['capability']['reason'] for c in swept['cells']}))
    (out / base).mkdir(parents=True, exist_ok=True)
    (out / base / 'plan.json').write_text(json.dumps(swept, indent=2) + '\n')
    tail = (f'{base}/plan.json', '--out', f'{base}/run', '--validation', 'sections/channel-validity/validation.json', '--full')
    return (command('sweep', 'run', *tail, ok=(0, 1), fresh=f'{base}/run', resume=('sweep', 'resume', *tail),
                    summary=f'{base}/run'), runnable), None


def realtime_section(station, protocol, name, hz, out):
    """CPU, memory and block service of the implementation with itself on the clean channel, then the same paced
    against the wall clock; the sweep runs one cell at a time."""
    id, title = f'realtime-{name}', f'Real-time behaviour, {name} at {hz} Hz'
    base = dict(sweep_spec(protocol, [[station, station]], hz, 3), callers=['A'], channel=dict(conditions=[dict(model=CLEAN)]))
    commands, seconds, cells = [], 0, 0
    for run, realtime in (('unpaced', REALTIME), ('paced', dict(REALTIME, paced=True))):
        spec = dict(base, root_seed_hex=seed(f'{id}-{run}'), realtime=realtime)
        planned, why = planned_sweep(spec, f'sections/{id}/{run}', out)
        if planned is None:
            return section(id, title, 'realtime', applies=False, reason=why)
        commands.append(planned[0])
        seconds += sum(c['resolved']['observation_samples'] for c in planned[1]) / RATE
        cells += len(planned[1])
    return section(id, title, 'realtime', commands=commands, estimate_s=seconds + 10 * cells,
                   basis=f'{cells} clean-channel sessions with itself, one at a time, at their simulated horizons plus '
                         '10 s cleanup each; paced sessions take their horizon in wall time')


def keyed(source):
    """The co-channel keyed-audio interferer at the CW condition's SIR, from the operator's declared source."""
    return dict(kind='keyed-audio/1', sir_db=SIR, offset_hz=0, period_s=2, duty=.5, source=source['path'],
                source_sha256=source['sha256'])


def interference_section(station, protocol, name, hz, out, source=None):
    """Delivery with itself under co-channel interference, Class A impulsive noise and declared audio faults, each
    beside the same SNR with neither; keyed audio needs a source the operator declares, and the sweep's acceptance."""
    id, title = f'interference-{name}', f'Interference and audio faults, {name} at {hz} Hz'
    snr = dict(model='awgn/1', snr_db=INTERFERENCE_SNR)
    conditions = [snr, dict(snr, interferers=[dict(kind='cw/1', sir_db=SIR, offset_hz=0)]),
                  dict(snr, impulsive=CLASS_A), dict(snr, faults=FAULTS)]
    spec = dict(sweep_spec(protocol, [[station, station]], hz, 5), callers=['A'], root_seed_hex=seed(id),
                channel=dict(conditions=conditions))
    item = dict(label='co-channel keyed audio', runnable=False, reason=NO_SOURCE)
    if source:
        item['interferer'] = keyed(source)
        try:
            expand_sweep(dict(spec, channel=dict(conditions=[dict(snr, interferers=[keyed(source)])])))
        except (RuntimeError, ValueError, OSError) as error:
            item['reason'] = str(error)
        else:
            spec['channel']['conditions'].append(dict(snr, interferers=[keyed(source)]))
            item.update(runnable=True, reason=None)
    items = [item]
    planned, why = planned_sweep(spec, f'sections/{id}', out)
    if planned is None:
        return section(id, title, 'interference', applies=False, reason=why)
    seconds = sum(c['resolved']['observation_samples'] for c in planned[1]) / RATE
    return section(id, title, 'interference', commands=[planned[0]], items=items, snr_db=INTERFERENCE_SNR,
                   estimate_s=seconds + 10 * len(planned[1]),
                   basis=f'{len(planned[1])} sessions with itself at their simulated horizons plus 10 s cleanup each')


def access_section(station, protocol, name, out, source=None):
    """Calls and transmissions on an occupied channel, the station with itself, as channel-access plans them; the
    operator's keyed-audio source is its capture, and a capture the tool refuses leaves the rest planned."""
    import channel_access
    from interop_channel import read_source
    from interop_sweep import warm_seconds
    id, title, base = f'channel-access-{name}', f'Channel access, {name}', f'sections/channel-access-{name}'
    item, capture = dict(label='captured transmission', runnable=False, reason=NO_SOURCE), None
    if source:
        try:
            read_source(source['path'], source['sha256'])
            channel_access.measure_source(source['path'])
            capture = source['path']
        except ValueError as error:
            item['reason'] = str(error)
    shutil.rmtree(out / base, ignore_errors=True)
    try:
        access = channel_access.build([(protocol, station)], seed=seed(id), directory=(out / base / 'run').resolve(),
                                      capture=capture)
    except (RuntimeError, ValueError, OSError) as error:
        shutil.rmtree(out / base, ignore_errors=True)
        return section(id, title, 'channel-access', applies=False, reason=str(error))
    [entry] = access['stations']
    if not entry['applicable']:
        shutil.rmtree(out / base, ignore_errors=True)
        return section(id, title, 'channel-access', applies=False, reason=entry['reason'])
    if 'capture' in access['sources']:
        item.update(runnable=True, reason=None)
    # run calls the tool from the report directory; relative paths keep the plan hash free of where it lives.
    noise = access['sources']['noise-bursts']
    noise['path'] = Path(noise['path']).relative_to(out.resolve()).as_posix()
    access['source_receipt'] = Path(access['source_receipt']).relative_to(out.resolve()).as_posix()
    access['plan_sha256'] = channel_access.digest({k: v for k, v in access.items() if k != 'plan_sha256'})
    (out / base / 'run' / 'plan.json').write_text(json.dumps(access, indent=2) + '\n')
    t = access['timing']
    longest = {'before-call': t['lead_s'] + t['hold_s'] + t['clear_s'],
               'mid-session': t['link_s'] + t['gap_wait_s'] + t['data_after_s'] + t['hold_s']}
    cases = entry['scenarios']
    return section(id, title, 'channel-access', items=[item], host_status=entry['host_status'],
                   commands=[command('channel-access', 'run', f'{base}/run', ok=(0, 1))],
                   estimate_s=sum(warm_seconds(protocol) + longest[c['placement']] + 10 for c in cases),
                   basis=f'{len(cases)} scenarios at their longest simulated time plus 10 s cleanup each, at one '
                         'simulated second per wall second')


def contact_steps_section(station, protocol, name, out):
    """A contact of the station with itself, with a keying lost or the speed changed, as contact-steps plans it."""
    import contact_steps
    from interop_sweep import warm_seconds
    id, title, base = f'contact-steps-{name}', f'Contact steps, {name}', f'sections/contact-steps-{name}'
    try:
        steps = contact_steps.build([(protocol, [station, station])], seed=seed(id))
    except (RuntimeError, ValueError, OSError) as error:
        return section(id, title, 'contact-steps', applies=False, reason=str(error))
    [entry] = steps['pairs']
    if not entry['applicable']:
        return section(id, title, 'contact-steps', applies=False, reason=entry['reason'])
    (out / base / 'run').mkdir(parents=True, exist_ok=True)
    (out / base / 'run' / 'plan.json').write_text(json.dumps(steps, indent=2) + '\n')
    t, cases = steps['timing'], [c for c in entry['scenarios'] if c['applicable']]
    longest = t['link_s'] + 2 * t['transfer_s'] + t['idle_cap_s'] + t['close_s'] + t['after_close_s']
    return section(id, title, 'contact-steps', commands=[command('contact-steps', 'run', f'{base}/run', ok=(0, 1))],
                   estimate_s=len(cases) * (warm_seconds(protocol) + longest + 10),
                   basis=f'{len(cases)} contacts at their longest simulated time plus 10 s cleanup each, at one '
                         'simulated second per wall second')


def front_end_section(station, protocol, name, hz, out):
    """Delivery with itself through each named rig front end on both stations, on the clean channel and one fading
    preset."""
    id, title = f'front-end-{name}', f'Rig front ends, {name} at {hz} Hz'
    conditions = [dict(channel, front_end=dict(A=profile, B=profile)) for channel in (dict(model=CLEAN), FADING)
                  for profile in FRONT_ENDS]
    spec = dict(sweep_spec(protocol, [[station, station]], hz, 3), callers=['A'], root_seed_hex=seed(id),
                channel=dict(conditions=conditions))
    planned, why = planned_sweep(spec, f'sections/{id}', out)
    if planned is None:
        return section(id, title, 'front-end', applies=False, reason=why)
    seconds = sum(c['resolved']['observation_samples'] for c in planned[1]) / RATE
    return section(id, title, 'front-end', commands=[planned[0]], estimate_s=seconds + 10 * len(planned[1]),
                   basis=f'{len(planned[1])} sessions with itself at their simulated horizons plus 10 s cleanup each')


def phy_section(station):
    """Pattern BER against each serial-tone table row with a bench channel; rows without one are listed with why."""
    title = 'Physical-layer bit error rate, MIL-STD-188-110 serial tone'
    if station not in SERIAL:
        return section('phy-ber', title, 'phy-ber', applies=False, reason='MIL-STD-188-110 serial-tone stations only')
    why = kit_ready('willt125')
    if why:
        return section('phy-ber', title, 'phy-ber', applies=False, reason=why)
    import phy_ber
    from phy_requirements import requirements
    from willt125.pair import Link
    link, rows, commands, seconds = Link(), [], [], 0
    for r in requirements(PHY_TABLE):
        entry = dict(id=r['id'], runnable=False, reason=r['difference'])
        if r['model'] is not None:
            try:
                bits = phy_ber.make_plan(link, row=r)['bits']
            except ValueError as error:
                entry['reason'] = str(error)
            else:
                entry.update(runnable=True, reason=None, bits=bits)
                seconds += bits / r['rate'] * len(link.stations) ** 2
                out = f'sections/phy-ber/{r["id"]}'
                commands.append(command('--kit', 'willt125', 'ber', '--out', out, '--requirement', r['id'],
                                        '--first-seed', str(int(seed(out, 24), 16)), ok=(0, 1), fresh=out))
        rows.append(entry)
    return section('phy-ber', title, 'phy-ber', peers=[s for s in SERIAL if s != station], commands=commands, rows=rows, kit='willt125',
                   estimate_s=seconds, basis=f'each row\'s planned bits at its bit rate for {len(link.stations) ** 2} '
                                         'sender and receiver pairs, at one air second per wall second')


def plan_sections(station, replicates, out, claims=None, source=None):
    """Every section the bench has for this implementation, applicable or not, in run order."""
    speaks = [p for p, members in families().items() if station in members]
    sections = []
    for protocol in speaks:
        name = protocol.split('/')[0]
        access = access_section(station, protocol, name, out, source)
        steps = contact_steps_section(station, protocol, name, out)
        own, why = endpoint(protocol, station)
        if own is None:
            for id, title, tool in ((f'winlink-{name}', f'Winlink acceptance screen, {name}', 'winlink'),
                                    (f'emissions-{name}', f'Transmit emissions, {name}', 'emissions'),
                                    (f'passband-{name}', f'Passband, {name}', 'passband'),
                                    (f'interop-{name}', f'Interoperability sweep, {name}', 'sweep'),
                                    (f'realtime-{name}', f'Real-time behaviour, {name}', 'realtime'),
                                    (f'interference-{name}', f'Interference and audio faults, {name}', 'interference'),
                                    (f'front-end-{name}', f'Rig front ends, {name}', 'front-end')):
                sections.append(section(id, title, tool, applies=False, reason=why))
            sections += [access, steps]
            continue
        hz = bandwidth(own['bandwidths_hz'])
        accepted, refusal = screen(protocol, station)
        for path, hours in (('speed', 7.5), ('weak', 10.0)):
            id = f'winlink-{name}-{path}'
            run = f'sections/{id}/run'
            title = f'Winlink acceptance screen, {path} path, {name} at {hz} Hz'
            if accepted is None:
                sections.append(section(id, title, 'winlink', applies=False, reason=refusal))
                continue
            sections.append(section(
                id, title, 'winlink',
                commands=[command('winlink', 'plan', '--modem', f'{protocol}:{station}', '--bandwidth', str(hz),
                                  '--path', path, '--seed', seed(id), '--out', run, fresh=run),
                          command('winlink', 'run', run, ok=(0, 1, 3)),
                          command('winlink', 'integration', run, ok=(0, 1)),
                          command('winlink', 'report', run, ok=(0, 1, 3))],
                estimate_s=hours * 3600, basis=f'the screen\'s longest simulated time, {hours:g} h, at one simulated '
                                                 'second per wall second on one worker; integration checks are not counted'))
        title = f'Transmit emissions, {name} at {hz} Hz'
        if accepted is None:
            sections.append(section(f'emissions-{name}', title, 'emissions', applies=False,
                                    reason='reads the Winlink speed screen, which does not apply'))
        else:
            sections.append(section(
                f'emissions-{name}', title, 'emissions',
                commands=[command('emissions', '--winlink-run', f'sections/winlink-{name}-speed/run',
                                  '--mask', 'sm1541-amateur-hf', '--mask', 'winlink-acceptance', '--channel-hz', '3000',
                                  '--out', f'sections/emissions-{name}', ok=(0, 1))],
                estimate_s=300, basis='assumed for the speed screen\'s clean transfers; the tool states no duration'))
        sections.append(passband_section(station, protocol, name, own, out, claims or {}))
        if protocol == 'gqtor':
            for id, title, tool in ((f'interop-{name}', f'Interoperability sweep, {name}', 'sweep'),
                                    (f'realtime-{name}', f'Real-time behaviour, {name}', 'realtime'),
                                    (f'interference-{name}', f'Interference and audio faults, {name}', 'interference'),
                                    (f'front-end-{name}', f'Rig front ends, {name}', 'front-end')):
                sections.append(section(id, title, tool, applies=False, reason='GQTor runs in the Winlink screen only'))
            sections += [access, steps]
            continue
        interop = interop_sections(station, protocol, name, hz,
                                   [p for p in families()[protocol] if p != station], replicates, out)
        sections += interop
        sections += [realtime_section(station, protocol, name, hz, out),
                     interference_section(station, protocol, name, hz, out, source),
                     front_end_section(station, protocol, name, hz, out), access, steps]
        ready = [s['peers'][0] for s in interop if s['applies'] and s['peers'][0] != station]
        if protocol == 'vara':
            sections.append(tables_section(station, ready))
        if protocol == 'ardop-burst':
            sections.append(contacts_section(station, ready, out))
    if 'vara' not in speaks:
        sections.append(section('tables-vara', 'Table-level session matrix, VARA', 'matrix-v02', applies=False,
                                reason='VARA table checks only'))
    if not speaks:
        sections += [section('realtime', 'Real-time behaviour', 'realtime', applies=False, reason='the sweep runs no protocol it speaks'),
                     section('interference', 'Interference and audio faults', 'interference', applies=False,
                             reason='the sweep runs no protocol it speaks'),
                     section('front-end', 'Rig front ends', 'front-end', applies=False, reason='the sweep runs no protocol it speaks'),
                     section('channel-access', 'Channel access', 'channel-access', applies=False,
                             reason='channel-access runs no protocol it speaks'),
                     section('contact-steps', 'Contact steps', 'contact-steps', applies=False,
                             reason='contact-steps runs no protocol it speaks')]
    if 'ardop-burst' not in speaks:
        sections.append(section('contacts', 'Burst contacts beside self-pairs', 'contacts', applies=False,
                                reason='ARDOP Burst only'))
    sections += serial_sections(station) + [phy_section(station)] + ale_sections(station) + fuzz_sections(station, speaks)
    sweeps = any(s['applies'] and s['tool'] in ('sweep', 'passband', 'realtime', 'interference', 'front-end') for s in sections)
    reason = None if sweeps else 'no sweep here runs on the bench channel'
    receipts = [
        section('channel-validity', 'Channel validity receipt', 'channel-validate', applies=sweeps, reason=reason,
                commands=[command('channel-validate', '--extended', '--out', 'sections/channel-validity/validation.json',
                                  fresh='sections/channel-validity/validation.json')],
                estimate_s=900, basis='assumed; the tool states no duration and runs no modem'),
        section('channel-sounding', 'Channel sounding receipt', 'channel-sound', applies=sweeps, reason=reason,
                commands=[command('channel-sound', '--out', 'sections/channel-sounding/sounding.json',
                                  fresh='sections/channel-sounding/sounding.json')],
                estimate_s=1800, basis='assumed from one record per preset of 60/spread simulated seconds; no modem'),
    ]
    return receipts + sections


def tables_section(station, ready):
    from interop_matrix import STATIONS
    title = 'Table-level session matrix, VARA'
    if station not in STATIONS:
        return section('tables-vara', title, 'matrix-v02', applies=False, reason='the station has no matrix-v02 fixture')
    ordered = list(STATIONS)
    pairs = [tuple(sorted((station, p), key=ordered.index)) for p in [station, *ready] if p in STATIONS]
    cells = matrix_cells(pairs)
    return section('tables-vara', title, 'matrix-v02', peers=[p for p in ready if p in STATIONS],
                   commands=[command('matrix-v02', '--out', f'sections/tables-vara/{a}--{b}', '--pair', f'{a},{b}',
                                     ok=(0, 1), fresh=f'sections/tables-vara/{a}--{b}') for a, b in pairs],
                   estimate_s=cells * 120, basis=f'{cells} runnable cells at the 120 s worker timeout')


def contacts_section(station, ready, out):
    title = 'Burst contacts beside self-pairs'
    if not ready:
        return section('contacts', title, 'contacts', applies=False, reason='no Burst peer can run here')
    commands, seconds = [], 0
    for peer in ready:
        base = f'sections/contacts/{peer}'
        (out / base).mkdir(parents=True, exist_ok=True)
        plan = contacts_plan(station, peer)
        (out / base / 'plan.toml').write_text(toml(plan))
        shutil.copyfile(INTEROP / 'ardop' / plan['scenarios'], out / base / plan['scenarios'])
        shards = contacts_seconds(plan, out / base)
        seconds += sum(shards.values())
        commands += [command('--kit', 'ardop', 'contacts', f'{base}/plan.toml', '--out', f'{base}/out',
                             '--shard', name, ok=(0, 1), fresh=f'{base}/out/{name}') for name in sorted(shards)]
        commands.append(command('--kit', 'ardop', 'contacts-table', f'{base}/out'))
    return section('contacts', title, 'contacts', peers=ready, commands=commands, estimate_s=seconds,
                   basis="the contacts plan's own estimate for the short set, shards one at a time")


def serial_sections(station):
    """MIL-STD-188-110 messages one way, each station sending to the other and to itself."""
    title = 'MIL-STD-188-110 messages'
    if station not in SERIAL:
        return [section('serial', title, 'willt125', applies=False, reason='MIL-STD-188-110 stations only')]
    from willt125.pair import MODES
    why = kit_ready('willt125')
    if why:
        return [section('serial', title, 'willt125', applies=False, reason=why)]
    peer = next(s for s in SERIAL if s != station)
    trials = 4 * len(MODES)
    return [section('serial', title, 'willt125', peers=[peer],
                    commands=[command('--kit', 'willt125', 'matrix', '--out', 'sections/serial/run', '--controls', ok=(0, 1),
                                      fresh='sections/serial/run')],
                    estimate_s=trials * 60, basis=f'{trials} trials, assumed 60 s each; the kit states no duration')]


def ale_sections(station):
    title = '2G ALE decoding'
    if station != 'linuxale':
        return [section('ale', title, 'linuxale', applies=False, reason='LinuxALE only')]
    why = kit_ready('linuxale')
    if why:
        return [section('ale', title, 'linuxale', applies=False, reason=why)]
    return [section('ale', title, 'linuxale', peers=['hfmodem'],
                    commands=[command('--kit', 'linuxale', 'run', '--out', 'sections/ale/run', ok=(0, 1),
                                      fresh='sections/ale/run')],
                    estimate_s=3600, basis='assumed; the kit states no duration')]


def fuzz_sections(station, speaks):
    interface, why = host_interface(station)
    protocols = [p for p in ('pactor1', 'pactor2', 'pactor3') if p in speaks] if interface == 'ptc' else [None]
    sections = []
    for protocol in protocols:
        id = f'fuzz-{protocol}' if protocol else 'fuzz'
        if interface is None:
            sections.append(section(id, 'Host interface robustness', 'fuzz', applies=False, reason=why))
            continue
        extra = ('--protocol', protocol) if protocol else ()
        count = {'vara': 26, 'ardop': 26, 'ptc': 28}[interface]
        sections.append(section(
            id, f'Host interface robustness, {interface.upper()}' + (f' ({protocol})' if protocol else ''), 'fuzz',
            commands=[command('fuzz', 'host', '--kit', station, *extra, '--seed', str(int(seed(id, 60), 16)),
                              '--out', f'sections/{id}/run', ok=(0, 1, 3), fresh=f'sections/{id}/run')],
            estimate_s=count * 12, basis=f'{count} cases at three 2 s bounds and a launch each'))
    return sections


def harness():
    try:
        version = importlib.metadata.version('hfinterop')
    except importlib.metadata.PackageNotFoundError:
        version = None
    files = {name: sha256(INTEROP / name) for name in ('modem_report.py', 'modem_report_html.py')}
    return dict(hfinterop=version, git=git_metadata(INTEROP), files=files)


def make_plan(station, out, replicates=REPLICATES, claims=None, interferer_source=None):
    """claims maps a setting label such as '500 Hz', or None for every setting, to the passband the operator declares;
    interferer_source is the operator's keyed-audio file for the interference section."""
    claims = claims or {}
    source = None
    if interferer_source is not None:
        path = Path(interferer_source).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f'interferer source {interferer_source} is not a file')
        source = dict(path=str(path), sha256=sha256(path))
    if station not in known():
        raise ValueError(f'unknown implementation {station}; known: {", ".join(known())}')
    named = {f'{hz} Hz' for protocol, members in families().items() if station in members and protocol != 'gqtor'
             for hz in (endpoint(protocol, station)[0] or {}).get('bandwidths_hz', ())}
    if set(claims) - {None} - named:
        raise ValueError(f'a declared passband names no bandwidth setting here: {", ".join(sorted(set(claims) - {None} - named))}'
                         f'; settings: {", ".join(sorted(named, key=lambda m: float(m.split()[0]))) or "none"}')
    out = Path(out)
    if (out / 'plan.json').exists():
        raise ValueError(f'{out}/plan.json exists; plan into a new directory')
    out.mkdir(parents=True, exist_ok=True)
    sections = plan_sections(station, replicates, out, claims, source)
    inputs = {p.relative_to(out).as_posix(): sha256(p) for p in sorted(out.rglob('*')) if p.is_file()}
    protocols = [p for p, members in families().items() if station in members]
    interface, _ = host_interface(station)
    plan = dict(schema=PLAN_SCHEMA, implementation=dict(name=station, protocols=protocols, host_interface=interface),
                root_seed=ROOT_SEED, replicates=replicates, declared=[dict(label=k, **v) for k, v in claims.items()],
                interferer_source=source, harness=harness(), inputs=inputs, sections=sections,
                estimate_s=sum(s['estimate_s'] for s in sections if s['applies']))
    plan['plan_sha256'] = digest(plan)
    (out / 'plan.json').write_text(json.dumps(plan, indent=2) + '\n')
    return plan


# Run.

def load_plan(directory):
    plan = json.loads((Path(directory) / 'plan.json').read_text())
    if plan.get('schema') != PLAN_SCHEMA:
        raise ValueError('not a modem-report plan')
    claimed = plan.pop('plan_sha256', None)
    if digest(plan) != claimed:
        raise ValueError('plan.json changed since it was written; plan again into a new directory')
    plan['plan_sha256'] = claimed
    for name, expected in plan['inputs'].items():
        path = Path(directory) / name
        if not path.is_file() or sha256(path) != expected:
            raise ValueError(f'plan input {name} changed since planning')
    source = plan.get('interferer_source')
    if source and (not Path(source['path']).is_file() or sha256(source['path']) != source['sha256']):
        raise ValueError(f'interferer source {source["path"]} changed since planning')
    return plan


def state_path(directory, s):
    return Path(directory) / 'sections' / s['id'] / 'state.json'


def read_state(directory, s):
    path = state_path(directory, s)
    return json.loads(path.read_text()) if path.exists() else None


def entry(argv):
    """The script and arguments hfinterop [--kit KIT] COMMAND would run."""
    if argv[0] == '--kit':
        return [str(INTEROP / argv[1] / 'cli.py'), *argv[2:]]
    return [str(INTEROP / 'cli.py'), *argv]


def unrun(run):
    """Cells a sweep run has not finished, by its latest summary; None when it wrote none."""
    found = latest(run, 'summary-*.json')
    return load(found)['not_run'] if found else None


def call(argv, directory, log):
    """Run one tool; a signal for this process goes to the tool, which cleans up before this returns."""
    received = []
    with log.open('w') as stream:
        # Its own session, so a terminal's Ctrl-C reaches it once, through here.
        process = portable.spawn([sys.executable, *entry(argv)], cwd=directory, stdout=stream, stderr=subprocess.STDOUT)

        def forward(number, frame):
            received.append(number)
            portable.forward(process, number)
        previous = {number: signal.signal(number, forward) for number in (signal.SIGINT, *portable.TERMINATION)}
        try:
            code = portable.wait(process)
        finally:
            for number, handler in previous.items():
                signal.signal(number, handler)
    return code, bool(received)


def run(directory):
    directory = Path(directory)
    plan = load_plan(directory)
    stamp = directory / 'run.json'
    if stamp.exists() and json.loads(stamp.read_text())['plan_sha256'] != plan['plan_sha256']:
        raise ValueError('this directory was run under another plan')
    stamp.write_text(json.dumps(dict(plan_sha256=plan['plan_sha256']), indent=2) + '\n')
    unfinished = []
    for s in plan['sections']:
        if not s['applies']:
            continue
        state = read_state(directory, s) or dict(plan_sha256=plan['plan_sha256'], commands={})
        if state['plan_sha256'] != plan['plan_sha256']:
            raise ValueError(f'section {s["id"]} was run under another plan')
        state_path(directory, s).parent.mkdir(parents=True, exist_ok=True)
        for index, c in enumerate(s['commands']):
            done = state['commands'].get(str(index))
            if done and done['exit'] in c['ok'] and not done.get('unrun'):
                continue
            argv = c['argv']
            if c['fresh'] and (directory / c['fresh']).exists():
                if c['resume']:
                    argv = c['resume']
                elif (directory / c['fresh']).is_dir():
                    shutil.rmtree(directory / c['fresh'])
                else:
                    (directory / c['fresh']).unlink()
            print(f'{s["id"]}: hfinterop {" ".join(argv)}', file=sys.stderr, flush=True)
            started = time.monotonic()
            code, interrupted = call(argv, directory, state_path(directory, s).parent / f'command-{index}.log')
            record = dict(argv=argv, exit=code, seconds=round(time.monotonic() - started, 1))
            if c.get('summary') and code in c['ok']:
                record['unrun'] = unrun(directory / c['summary'])
            state['commands'][str(index)] = record
            temporary = state_path(directory, s).with_suffix('.tmp')
            temporary.write_text(json.dumps(state, indent=2) + '\n')
            temporary.replace(state_path(directory, s))
            if interrupted or code == 130:
                raise KeyboardInterrupt
            if code not in c['ok'] or record.get('unrun'):
                unfinished.append(s['id'])
                break
    if unfinished:
        print(f'sections that did not finish: {", ".join(unfinished)}', file=sys.stderr)
    return 1 if unfinished else 0


# Render: one reader per result schema. Each returns a part of the report.
# differences and selfpairs are interoperability cells: {peer or station, col, value, note}.

def part(**fields):
    return dict(dict(conformance=[], differences=[], selfpairs=[], clean=[], charts=[], tables=[], receipts={},
                     notes=[], facts=[], unmeasured=[]), **fields)


def latest(directory, pattern):
    found = sorted(Path(directory).glob(pattern))
    return found[-1] if found else None


def load(path):
    return json.loads(Path(path).read_text())


def state_of(passed, untestable=False):
    if passed is True:
        return 'passed'
    if passed is False:
        return 'did not pass'
    return 'not testable' if untestable else 'inconclusive'


def pin(receipt):
    """The identifying fields of a source receipt, as the kit recorded them."""
    if not isinstance(receipt, dict):
        return {}
    keys = ('label', 'selection', 'version', 'tag', 'commit', 'verified_commit', 'resolved_commit', 'source_pin', 'archive_sha256',
            'inventory_sha256', 'url')
    found = {k: receipt[k] for k in keys if isinstance(receipt.get(k), (str, int))}
    for value in receipt.values():
        if isinstance(value, dict):
            found.update({k: value[k] for k in keys if k not in found and isinstance(value.get(k), (str, int))})
    found['receipt_sha256'] = digest(receipt)
    return found


def read_channel_validity(directory, plan):
    result = load(Path(directory) / 'validation.json')
    rows = [[name, {'status': state_of(check.get('passed'))}] for name, check in result['checks'].items()]
    return part(tables=[('Checks', ['check', 'state'], rows)],
                facts=[('schema', result['schema']), ('passed', result['passed']), ('root seed', result['root_seed_hex'])])


def read_channel_sounding(directory, plan):
    result = load(Path(directory) / 'sounding.json')
    rows = []
    for name, simulator in result['simulators'].items():
        if 'skipped' in simulator:
            rows.append([name, '-', {'status': 'not testable'}, simulator['skipped']])
            continue
        for model, preset in simulator['presets'].items():
            rows.append([name, model, {'status': state_of(preset['within_tolerance'])}, preset.get('reference')])
    common = result.get('common_channel', {})
    return part(tables=[('Presets against their reference', ['simulator', 'preset', 'state', 'reference'], rows)],
                facts=[('common channel conforms', common.get('conforms')), ('passed', result.get('passed'))])


def clauses():
    from winlink.requirements import ROWS
    return {row[0]: row[1] for row in ROWS}


def read_winlink(directory, plan):
    run = Path(directory) / 'run'
    record_path = latest(run, 'report-*/record.json')
    if record_path is None:
        return part(notes=['No screening record was written.'])
    record = load(record_path)
    clause = clauses()
    path = record['path']
    states = {'pass': 'passed', 'fail': 'did not pass', 'incomplete': 'inconclusive'}
    rows = [dict(standard=WINLINK_STANDARD, clause=clause[f'{path}-screen'], requirement=f'{path.capitalize()} screen',
                 state=states[record['verdict']], detail=record.get('bench_problem'))]
    for profile, verdict in record['score']['path']['profiles'].items():
        rows.append(dict(standard=WINLINK_STANDARD, clause=clause[f'{path}-screen'],
                         requirement=f'{path.capitalize()} screen, {profile}', state=states[verdict['verdict']],
                         detail=f'{verdict["qualifying_points"]} points qualify, {verdict["required"]} required'))
    occupied = record.get('occupied_bandwidth') or {}
    if occupied:
        passed = {'within-ceiling': True, 'above-ceiling': False}.get(occupied['verdict'])
        rows.append(dict(standard=WINLINK_STANDARD, clause=clause['bandwidth'], requirement='99% occupied bandwidth',
                         state=state_of(passed),
                         detail=f'{occupied["verdict"]}, ceiling {occupied["ceiling_hz"]} Hz'))
    for check in (record.get('integration') or {}).get('checks', []):
        state = {'pass': 'passed', 'fail': 'did not pass', 'not-shown': 'not testable'}[check['verdict']]
        rows.append(dict(standard=WINLINK_STANDARD, clause=clause.get(check['requirement'], '-'),
                         requirement=f'{check["requirement"]} ({check["scenario"]})', state=state,
                         detail=check.get('detail')))
    supplementary = record.get('supplementary') or {}
    bounds = {(p['profile'], p['snr_db']): p for p in supplementary.get('points', [])}
    confidence = supplementary.get('confidence')
    points = sorted((*record['score']['points'], *record['score']['recorded']), key=lambda p: (p['profile'], p['snr_db']))
    table = [[p['profile'], p['snr_db'], p['verdict'], f'{p["deliveries"]} of {p["trials"]}', p['goodput_bytes_per_minute'],
              p.get('target_bytes_per_minute'), bounds.get((p['profile'], p['snr_db']), {}).get('lower_bound')]
             for p in points]
    profiles = sorted({p['profile'] for p in points})
    series = [dict(name=profile, slot=i, points=[dict(x=p['snr_db'], y=p['goodput_bytes_per_minute']) for p in points
                                                 if p['profile'] == profile and p['goodput_bytes_per_minute'] is not None])
              for i, profile in enumerate(profiles)]
    targets = sorted({(p['snr_db'], p['target_bytes_per_minute']) for p in points if p.get('target_bytes_per_minute')})
    charts = [dict(kind='lines', title=f'Winlink goodput against SNR, {path} path',
                   x=dict(label='SNR (dB in 3 kHz)'), y=dict(label='goodput (bytes/min)', min=0), series=series,
                   limits=[dict(name='target', points=[dict(x=x, y=y) for x, y in targets])] if targets else [])
              ] if any(s['points'] for s in series) else []
    head = ['profile', 'SNR dB', 'point verdict', 'deliveries', 'goodput B/min', 'target B/min',
            f'delivery lower bound ({confidence})' if confidence else 'delivery lower bound']
    receipts = {e.get('kit', plan['implementation']['name']): pin(e.get('source_receipt'))
                for e in load(run / 'plan.json').get('endpoints', [])} if (run / 'plan.json').exists() else {}
    return part(conformance=rows, charts=charts, tables=[('Points', head, table)], receipts=receipts,
                facts=[('plan sha256', record['plan_sha256']), ('scoring sha256', record.get('scoring_sha256')),
                       ('record', record_path.relative_to(directory).as_posix())])


def citation(text):
    """A citation as its standard's full title and the clause after it."""
    from channel_access import STANDARD
    from emissions import SM1539, SM1541
    for cited, title in ((SM1541, SM1541), (SM1539, SM1539), (WINLINK_STANDARD, WINLINK_STANDARD),
                         (STANDARD, WINLINK_STANDARD)):
        if text.startswith(cited):
            return title, text[len(cited):].lstrip(', ') or '-'
    return text, '-'


def steps(points):
    """A step mask drawn as steps: each new level starts where its first point lies."""
    out = []
    for x, y in points:
        if out and y != out[-1][1]:
            out.append((x, out[-1][1]))
        out.append((x, y))
    return out


def read_emissions(directory, plan):
    result = load(Path(directory) / 'emissions.json')
    rows, charts, table = [], [], []
    for imp in result['implementations']:
        for v in imp['verdicts']:
            if v.get('status') == 'declared, not judged':
                continue
            standard, clause = citation(v['citation'])
            if v['limit'] == 'winlink-acceptance':
                clause = clauses()['bandwidth']
                detail = f'widest {v.get("widest_hz")} Hz against {v.get("ceiling")} Hz'
            elif v['passed'] is None:
                detail = f'{v["untestable"]} of {v["bursts"]} bursts not testable within the audio bandwidth'
            else:
                detail = f'{v["failed"]} of {v["bursts"]} bursts outside'
            rows.append(dict(standard=standard, clause=clause, requirement=v['measure'],
                             state=state_of(v['passed'], v.get('status') == 'not testable within the audio bandwidth'),
                             detail=f'{imp["label"]}: {detail}'))
        w = imp['worst']
        table.append([imp['label'], imp['bursts'], imp['bursts_cut'], w.get('occupied_hz'), w.get('x_db_26_hz'),
                      w.get('peak_db'), w.get('rise_ms'), w.get('fall_ms')])
        for name, profile in (w.get('mask_profile') or {}).items():
            pep = profile['reference'] == 'pep'
            series = [dict(name=f'{side} side', slot=i, points=[dict(x=x, y=level) for x, level, _ in profile[side]])
                      for i, side in enumerate(('lower', 'upper')) if profile.get(side)]
            limit = sorted({(x, need) for side in ('lower', 'upper') for x, _, need in profile.get(side, ())})
            charts.append(dict(kind='lines', title=f'{imp["label"]}: spectrum against {name}',
                               caption=f'Least-margin burst: {profile["source"]} at {profile["start_s"]:.2f} s, '
                                       f'margin {profile["margin_db"]} dB',
                               x=dict(label='offset from centre (Hz)'),
                               y=dict(label='level (dB relative to PEP)' if pep else 'level (dBsd)'), series=series,
                               limits=[dict(name='mask', points=[dict(x=x, y=y) for x, y in (steps(limit) if pep else limit)])]))
    head = ['implementation', 'bursts measured', 'bursts cut', '99% bandwidth Hz', '-26 dB bandwidth Hz',
            'peak dB', 'rise ms', 'fall ms']
    return part(conformance=rows, charts=charts, tables=[('Worst case per implementation', head, table)])


def read_passband(directory, plan):
    [planned] = [s for s in plan['sections'] if s['id'] == directory.name]
    found = {imp['label']: imp for imp in load(Path(directory) / 'emissions' / 'emissions.json')['implementations']}
    rows, charts, table = [], [], []
    for setting in planned['settings']:
        mode, claim, imp = setting['mode'], setting['claim'], found.get(setting['mode'])
        band = imp['worst'].get('passband') if imp and imp.get('bands') else None
        if claim is None:
            declared, judged, requirement = '-', '-', None
        elif 'width_hz' in claim:
            declared, judged = f'{claim["width_hz"]:g} Hz wide', 'declared width about the measured centroid'
            requirement = f'{mode}: 99% occupied width at most {claim["width_hz"]:g} Hz'
        else:
            declared, judged = f'{claim["low_hz"]:g}-{claim["high_hz"]:g} Hz', 'declared passband'
            requirement = f'{mode}: 99% occupied band within {declared}'
        source = 'declared by the operator' if claim else '-'
        if not band:
            why = 'no measurable burst' if setting['runnable'] else 'the sweep cannot run this setting'
            if claim:
                rows.append(dict(standard=DECLARED, clause=source, requirement=requirement, state='not testable', detail=why))
            table.append([mode, declared, source, judged, *[None] * 8, 0, {'status': 'not testable'} if claim else why])
            continue
        shorts = sum(b['short'] for b in imp['bands'])
        bursts = f'{len(imp["bands"])}' + (f', {shorts} short' if shorts else '')
        verdict = next((v for v in imp['verdicts'] if v['limit'] in ('declared-width', 'declared-passband')), None)
        state = state_of(verdict['passed'], True) if claim and verdict else None
        if state:
            if 'width_hz' in claim:
                detail = 'within' if band['within'] else f'over by {band["excess_hz"]:g} Hz'
            else:
                beyond = {side: hz for side, hz in band['beyond_hz'].items() if hz}
                detail = 'within' if not beyond else 'outside by ' + ' and '.join(f'{hz:g} Hz on the {side} edge'
                                                                                   for side, hz in beyond.items())
            detail += f'; {verdict["failed"]} of {verdict["bursts"]} bursts not within'
            rows.append(dict(standard=DECLARED, clause=source, requirement=requirement, state=state, detail=detail))
        share = (lambda key: round(100 * band[key], 3)) if state else (lambda key: None)
        table.append([mode, declared, source, judged, band['occupied_lower_hz'], band['occupied_upper_hz'],
                      band['occupied_width_hz'], band['x_db_26_lower_hz'], band['x_db_26_upper_hz'], band['centroid_hz'],
                      share('below_fraction'), share('above_fraction'), bursts,
                      {'status': state} if state else 'measured, nothing declared'])
        charts.append(dict(kind='lines', small=True, row='Spectrum of the worst burst per setting', title=mode,
                           caption=f'Worst burst: attempt {Path(band["source"]).parent.name} at {band["start_s"]:.2f} s',
                           x=dict(label='audio frequency (Hz)'), y=dict(label='level (dB relative to peak)', min=-100, max=0),
                           series=[dict(name='level', slot=0, points=[dict(x=x, y=y) for x, y in band['profile']])],
                           regions=[dict(name=judged, lo=band['low_hz'], hi=band['high_hz'])] if state else [],
                           marks=[dict(name='99% lower', x=band['occupied_lower_hz']),
                                  dict(name='99% upper', x=band['occupied_upper_hz'])]))
    head = ['setting', 'declared', 'source', 'band judged', '99% lower Hz', '99% upper Hz', '99% width Hz',
            '-26 dB lower Hz', '-26 dB upper Hz', 'centroid Hz', '% power below the band judged',
            '% power above the band judged', 'bursts', 'verdict']
    return part(conformance=rows, charts=charts, tables=[('Worst burst per setting', head, table)])


FUZZ_OUTCOMES = ('accepted', 'refused', 'ignored', 'closed', 'wrong-state', 'hung', 'crashed', 'not-run', 'harness-error')


def read_fuzz(directory, plan):
    run = Path(directory) / 'run'
    result = load(run / 'result.json')
    if not result['cases']:
        return part(notes=['The run recorded no cases.'], facts=[('root seed', result['root_seed'])])
    counts = result['counts']
    bars = [dict(label=o, value=counts.get(o, 0)) for o in FUZZ_OUTCOMES]
    rows = []
    for case in result['cases']:
        if case.get('conforms') is None:
            continue
        detail = load(run / 'cases' / case['id'] / 'case.json')
        requirement = detail.get('requirement') or {}
        standard, _, clause = (requirement.get('source') or '-').partition(', ')
        rows.append(dict(standard=standard, clause=clause or '-', requirement=f'{case["id"]}: {requirement.get("text", case["note"])}',
                         state=state_of(case['conforms']), detail=case['outcome']))
    cases = [[c['id'], c['family'], c['outcome'], {True: 'meets', False: 'differs'}.get(c.get('conforms'), '-'), c['note']]
             for c in result['cases']]
    target = result['target']
    peers = {target['kit']: pin(target.get('provenance') or target.get('receipt'))} if target.get('kit') else {}
    return part(conformance=rows, receipts=peers,
                charts=[dict(kind='bars', title=f'Host interface cases by outcome ({result["interface"]})',
                             caption=f'Seam: {result["seam"]["name"]}. {result["seam"]["meaning"]}',
                             category='outcome', x=dict(label='cases'), bars=bars)],
                tables=[('Cases', ['case', 'family', 'outcome', 'written description', 'note'], cases)],
                facts=[('root seed', result['root_seed']), ('crashed', result['faults']['crashed']),
                       ('hung', result['faults']['hung']),
                       ('harness', ', '.join(f'{k} {v[:12]}' for k, v in result['harness']['sha256'].items()))])


def side(station, a, b, caller):
    """Which side places the call in a pair holding the named implementation."""
    return NAMED if (a if caller == 'A' else b) == station else PEER


def quantile(values, q):
    if not values:
        return None
    position = (len(values) - 1) * q
    low = int(position)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (position - low)


def read_sweep(directory, plan):
    from channel_rng import canonical as channel_canonical
    station = plan['implementation']['name']
    run = Path(directory) / 'run'
    sweep = load(run / 'plan.json')
    summary_path = latest(run, 'summary-*.json')
    if summary_path is None:
        return part(notes=['The sweep wrote no summary.'])
    summary = load(summary_path)
    identities = {}
    for cell in sweep['cells']:
        for name, endpoint in zip((cell['a'], cell['b']), cell['resolved']['endpoints']):
            key = hashlib.sha256(channel_canonical(endpoint['source_receipt'])).hexdigest()
            if identities.setdefault(key, name) != name:
                raise ValueError(f'{identities[key]} and {name} report the same source identity')
    groups, unexercised = {}, {}
    for group in summary['condition_groups'].values():
        c = group['condition']
        model = c['channel']['model']
        key = (identities[c['endpoint_a']], identities[c['endpoint_b']], c['caller'], model,
               None if model == CLEAN else c['channel'].get('snr_db'))
        target = groups if c.get('coverage', 'exercised') == 'exercised' else unexercised
        if key in target:
            raise ValueError(f'two summary groups for {key}')
        target[key] = group['summary']
    sessions = {}
    rows_path = latest(run, 'rows-*.csv')
    if rows_path:
        with rows_path.open() as stream:
            for row in csv.DictReader(stream):
                model = row['model']
                key = (row['a'], row['b'], row['caller'], model, None if model == CLEAN else float(row['snr_db']))
                sessions.setdefault(key, []).append(row)
    clean = []
    for (a, b, caller, model, _), s in groups.items():
        if model == CLEAN:
            gone = unexercised.get((a, b, caller, model, None), {}).get('requested', 0)
            clean.append(dict(a=a, b=b, caller=caller, failed=s['failed'], valid=s['valid'], unexercised=gone,
                              categories=s['categories'], diagnoses=s.get('delivery_diagnoses', {})))
    pairs = sorted({k[:2] for k in groups}, key=lambda p: (p[0] != p[1], p))
    models = [m for m in MODELS if any(k[3] == m for k in groups)]
    slot = {m: i for i, m in enumerate(MODELS)}
    charts, timing = [], []
    for a, b in pairs:
        if a != b and station not in (a, b):
            continue
        row = f'{a} with itself' if a == b else f'{a} with {b}'
        mine = []
        for caller in ('A', 'B'):
            who = f'caller {caller}' if a == b else side(station, a, b, caller)
            completion, goodput = [], []
            for model in models:
                keys = sorted((k for k in groups if k[:4] == (a, b, caller, model)), key=lambda k: k[4])
                completion.append(dict(name=model, slot=slot[model], points=[
                    dict(x=k[4], y=groups[k]['delivery']['probability'], lo=groups[k]['delivery']['interval95'][0],
                         hi=groups[k]['delivery']['interval95'][1]) for k in keys if groups[k]['delivery']['denominator']]))
                points = []
                for k in keys:
                    value = groups[k]['aggregate_budget_goodput_bps']
                    if value is None:
                        continue
                    rates = sorted(int(r['useful_bits']) * RATE / int(r['observation_samples'])
                                   for r in sessions.get((a, b, caller, model, float(k[4])), [])
                                   if r['infrastructure_status'] == 'ok' and r['observation_samples'] not in ('', '0')
                                   and r['useful_bits'] not in ('', 'None'))
                    band = dict(lo=quantile(rates, .1), hi=quantile(rates, .9)) if len(rates) > 1 else {}
                    points.append(dict(x=k[4], y=value, **band))
                goodput.append(dict(name=model, slot=slot[model], points=points))
            only = f' ({models[0]})' if len(models) == 1 else ''
            if any(s['points'] for s in completion):
                mine.append(dict(kind='lines', small=True, row=row, title=f'Completion, {who}{only}',
                                 caption='Band: Wilson 95% interval', band=('Wilson 95% low', 'Wilson 95% high'),
                                 x=dict(label='SNR (dB)'), y=dict(label='delivery probability', min=0, max=1),
                                 series=completion))
            if any(s['points'] for s in goodput):
                mine.append(dict(kind='lines', small=True, row=row, title=f'Throughput, {who}{only}',
                                 caption='Band: 10th to 90th percentile of sessions',
                                 band=('10th percentile of sessions', '90th percentile of sessions'),
                                 x=dict(label='SNR (dB)'), y=dict(label='goodput (bit/s)', min=0, unit=' bit/s'),
                                 series=goodput))
            delays = [t['time_to_deliver_samples'] / RATE for r in sessions.get((a, b, caller, CLEAN, None), [])
                      for t in json.loads(r['transfers_json'] or '[]')
                      if t.get('success') and t.get('time_to_deliver_samples') is not None]
            if delays:
                timing.append(dict(label=f'{row}, {who}', values=delays))
        charts += sorted(mine, key=lambda c: c['title'].startswith('Throughput'))
    if timing:
        charts.append(dict(kind='spread', title='Time to deliver on the clean channel',
                           x=dict(label='seconds from offer to delivery'), groups=timing))
    thresholds = []
    for t in (summary.get('statistics') or {}).get('thresholds', []):
        c = t['condition']
        who = f'caller {c["caller"]}' if c['a'] == c['b'] else side(station, c['a'], c['b'], c['caller'])
        for e in t.get('estimates', []):
            thresholds.append([f'{c["a"]} with {c["b"]}', who, c['model'], e['probability'], e['snr_db'],
                               e['interval_db'][0], e['interval_db'][1], t['status']])
    tables = [('SNR at which delivery reaches a probability (supplementary)',
               ['pair', 'calling side', 'model', 'probability', 'SNR dB', 'interval low', 'interval high', 'fit'], thresholds)]
    receipts = {name: pin(d.get('source_receipt')) for name, d in sweep.get('dependencies', {}).items()}
    return part(clean=clean, charts=charts, tables=tables, receipts=receipts,
                facts=[('sweep plan sha256', sweep['plan_sha256']), ('summary', summary_path.name),
                       ('complete matrix', summary.get('complete_matrix')),
                       ('requested sessions', summary.get('requested')), ('valid sessions', summary.get('valid'))])


def clean_differences(clean, station):
    """Cross-pair sessions that did not deliver on the clean channel, counted only where both self-pairs
    delivered every session with the same caller; self-pair failures are each implementation's own."""
    groups = {(c['a'], c['b'], c['caller']): c for c in clean}
    differences, selfpairs = [], []
    for (a, b, caller), c in sorted(groups.items()):
        extra = f'; {c["unexercised"]} unexercised' if c['unexercised'] else ''
        categories = ', '.join(f'{k} {v}' for k, v in c['categories'].items())
        short = ', '.join(f'{k} {v}' for k, v in c.get('diagnoses', {}).items() if k != 'complete')
        categories += f'; transfers {short}' if short else ''
        if a == b:
            selfpairs.append(dict(station=a, col=f'caller {caller}', value=c['failed'] if c['valid'] else None,
                                  text=None if c['valid'] else 'not run',
                                  note=f'{c["failed"]} of {c["valid"]} valid sessions did not deliver; {categories}{extra}'))
            continue
        peer = b if a == station else a
        cell = dict(peer=peer, col=side(station, a, b, caller), value=None, note=f'{categories}{extra}')
        selves = [groups.get((s, s, caller)) for s in (a, b)]
        if not c['valid']:
            cell['text'] = 'not run'
        elif any(s is None or not s['valid'] for s in selves):
            cell['text'] = 'no self-pair'
        elif any(s['failed'] for s in selves):
            cell['text'] = 'self-pair failed'
        else:
            cell['value'] = c['failed']
            cell['note'] = f'{c["failed"]} of {c["valid"]} valid sessions did not deliver; {categories}{extra}'
        differences.append(cell)
    return differences, selfpairs


def read_tables_vara(directory, plan):
    station = plan['implementation']['name']
    differences, selfpairs, facts = [], [], []
    for run in sorted(p for p in Path(directory).iterdir() if (p / 'result.json').exists()):
        result = load(run / 'result.json')
        for caller in ('a', 'b'):
            cells = [c for c in result['cells'] if c['caller'] == caller]
            if not cells:
                continue
            a, b = cells[0]['a'], cells[0]['b']
            counts = {}
            for c in cells:
                counts[c['status']] = counts.get(c['status'], 0) + 1
            judged = counts.get('pass', 0) + counts.get('fail', 0)
            entry = dict(value=counts.get('fail', 0) if judged else None, text=None if judged else 'not run',
                         note=', '.join(f'{k} {v}' for k, v in sorted(counts.items())))
            if a == b:
                selfpairs.append(dict(entry, station=a, col=f'caller {caller.upper()}'))
            else:
                differences.append(dict(entry, peer=b if a == station else a, col=side(station, a, b, caller.upper())))
        facts.append((run.name, f'complete matrix pass: {result.get("complete_matrix_pass")}'))
    return part(differences=differences, selfpairs=selfpairs, facts=facts)


def read_contacts(directory, plan):
    station = plan['implementation']['name']
    differences, turnaround = [], []
    for run in sorted(Path(directory).iterdir()):
        merged = run / 'out' / 'merged.json'
        if not merged.exists():
            continue
        table = load(merged)
        for who in (NAMED, PEER):
            # The contacts table names a pair caller>called.
            compared = [c for c in table['comparisons'] if c['kind'] == 'contact' and
                        (NAMED if c['pair'].split('>')[0] == station else PEER) == who]
            differs = sum(any(a.get('verdict') == 'differs' for a in c['against'].values()) for c in compared)
            differences.append(dict(peer=run.name, col=who, value=differs if compared else None,
                                    text=None if compared else 'not run',
                                    note=f'{differs} of {len(compared)} cross contacts differ from a self-pair'))
        silences = [k['silence_s'] for e in table['entries'] if e.get('kind') == 'contact'
                    for ends in (e.get('air') or {}).values() for k in ends if k.get('silence_s') is not None]
        if silences:
            turnaround.append(dict(label=run.name, values=silences))
    charts = [dict(kind='spread', title='Turnaround: silence before each keying',
                   x=dict(label='seconds'), groups=turnaround)] if turnaround else []
    return part(differences=differences, charts=charts)


def read_serial(directory, plan):
    station = plan['implementation']['name']
    result = load(Path(directory) / 'run' / 'result.json')
    trials = result['trials']
    alone = {(t['sender'], t['mode'], t['size'], t.get('seed')): t['delivered'] for t in trials if t['sender'] == t['receiver']}
    differences, selfpairs = [], []
    for sender in SERIAL:
        mine = [t for t in trials if t['sender'] == sender and t['receiver'] == sender]
        selfpairs.append(dict(station=sender, col='sends to itself', value=sum(not t['delivered'] for t in mine) if mine else None,
                              text=None if mine else 'not run', note=f'{len(mine)} trials'))
    for sender, receiver in ((station, s) for s in SERIAL if s != station):
        for a, b in ((sender, receiver), (receiver, sender)):
            cross = [t for t in trials if (t['sender'], t['receiver']) == (a, b)]
            judged = [t for t in cross if all(alone.get((s, t['mode'], t['size'], t.get('seed'))) for s in (a, b))]
            differences.append(dict(peer=receiver, col=SENDS if a == station else PEER_SENDS,
                                    value=sum(not t['delivered'] for t in judged) if judged else None,
                                    text=None if judged else ('not run' if not cross else 'self-pair failed'),
                                    note=f'{len(judged)} of {len(cross)} trials have both self controls delivered'))
    rows = [[t['sender'], t['receiver'], t['mode'], t['size'], t['delivered'], ', '.join(t['findings'])] for t in trials]
    receipts = {'willt125': pin(result.get('provenance'))}
    return part(differences=differences, selfpairs=selfpairs, receipts=receipts,
                tables=[('Trials', ['sender', 'receiver', 'mode', 'bytes', 'delivered', 'findings'], rows)])


def read_ale(directory, plan):
    result = load(Path(directory) / 'run' / 'result.json')
    cases = result['cases']
    failed = sum(c['status'] != 'pass' for c in cases)
    return part(differences=[dict(peer='hfmodem', col='decoding cases', value=failed if cases else None,
                                  text=None if cases else 'not run', note=f'{failed} of {len(cases)} cases did not pass')],
                receipts={'linuxale': pin(result.get('linuxale'))},
                facts=[('tables agree', (result.get('tables') or {}).get('agree')), ('status', result['status'])],
                tables=[('Cases', ['case', 'status', 'error'], [[c['case'], c['status'], c.get('error')] for c in cases])])


def sweep_cells(run):
    """Each planned cell with its selected result, else its latest finished attempt, else None."""
    out = []
    for cell in load(run / 'plan.json')['cells']:
        selection = run / 'cells' / f'{cell["cell_id"]}.json'
        if selection.exists():
            found = run / 'attempts' / cell['cell_id'] / load(selection)['attempt_id'] / 'result.json'
        else:
            found = latest(run / 'attempts' / cell['cell_id'], '*/result.json')
        out.append((cell, load(found) if found and found.exists() else None))
    return out


def unmeasured(cell, result):
    """Why a planned cell has no valid observation."""
    if cell['capability']['status'] != 'ready':
        return cell['capability']['reason']
    if result is None:
        return 'not run'
    return result.get('reason') or result.get('infrastructure_status') or 'no valid observation'


def phy_channel(row):
    return '1 fixed path' if row['paths'] == '1 fixed' else \
        f'2 fading paths {row["multipath_ms"]:g} ms apart, {row["fading_bw_hz"]:g} Hz fading bandwidth'


def read_phy(directory, plan):
    from phy_requirements import requirement
    station = plan['implementation']['name']
    [planned] = [s for s in plan['sections'] if s['id'] == directory.name]
    states = {'meets': 'passed', 'does-not-meet': 'did not pass', 'inconclusive': 'inconclusive', None: 'not testable'}
    rows, table, missing, modes, receipts = [], [], [], {}, {}
    for entry in planned['rows']:
        r = requirement(PHY_TABLE, entry['id'])
        conformance = dict(standard=r['standard'], clause=r['clause'],
                           requirement=f'{entry["id"]}: {r["rate"]} bit/s, {phy_channel(r)}, SNR {r["snr_db"]:g} dB in '
                                       f'3 kHz; coded BER at most {r["ber"]:.0e}')
        path = directory / entry['id'] / 'result.json'
        if not entry['runnable'] or not path.exists():
            why = entry['reason'] or 'the run wrote no result'
            if entry['runnable']:
                missing.append(f'{entry["id"]}: no result')
            rows.append(dict(conformance, state='not testable', detail=why))
            table.append([entry['id'], '-', '-', r['model'] or '-', r['snr_db'], r['ber'], *[None] * 8, {'status': 'not testable'}, why])
            continue
        result = load(path)
        receipts[planned['kit']] = pin(result.get('provenance'))
        run = result['plan']
        mine = next((p for p in result['pairs'] if p['sender'] == p['receiver'] == station), None)
        if mine is None:
            missing.append(f'{entry["id"]}: no self-pair')
            rows.append(dict(conformance, state='not testable', detail='the run holds no self-pair'))
        else:
            e, v = mine['estimate'], mine['verdict']
            detail = (f'{e["errors"]:,} errors in {e["bits"]:,} bits, BER {e["ber"]:.3g}; clustered one-sided '
                      f'{e["confidence"]:.0%} bounds {e["clustered"]["lower"]:.3g} to {e["clustered"]["upper"]:.3g}' if e['bits']
                      else 'no trial acquired the pattern')
            rows.append(dict(conformance, state=states[v['verdict']], detail=detail + (f'; {v["reason"]}' if v['reason'] else '')))
        measured = dict(id=entry['id'], snr=run['snr_db'], model=run['model'], ber=r['ber'], points={})
        modes.setdefault(run['mode'], []).append(measured)
        for p in result['pairs']:
            e, v = p['estimate'], p['verdict']
            label = f'{p["sender"]} with itself' if p['sender'] == p['receiver'] else f'{p["sender"]} to {p["receiver"]}'
            bounds = e['clustered'] or {}
            table.append([entry['id'], label, run['mode'], run['model'], run['snr_db'], r['ber'], e['bits'], e['errors'], e['ber'],
                          bounds.get('lower'), bounds.get('upper'), run['trials'] - p['unacquired'] - p['missing'],
                          p['unacquired'], p['missing'], {'status': states[v['verdict']]}, v['reason']])
            if e['ber'] is not None:
                # The same one-sided bounds the verdict compares with the requirement.
                measured['points'][label] = dict(y=e['ber'], lo=bounds['lower'], hi=bounds['upper'])
    charts = []
    # Each pair keeps one colour across the modes.
    slots = {label: i for i, label in enumerate(sorted({label for found in modes.values() for m in found for label in m['points']},
                                                       key=lambda label: (not label.startswith(f'{station} with'), label)))}
    for mode, found in modes.items():
        # One column per table row, in order of SNR: two rows can share an SNR on different channels.
        found.sort(key=lambda m: (m['snr'], m['id']))
        labels = sorted({label for m in found for label in m['points']}, key=slots.get)
        charts.append(dict(kind='lines', small=True, row='Bit error rate per table row, per mode', title=mode,
                           caption='Bars: clustered one-sided 95% bounds, as the verdict uses them',
                           band=('clustered one-sided 95% lower', 'clustered one-sided 95% upper'), join=False,
                           x=dict(label='table row, in order of SNR', ticks=[
                               dict(x=i, label=f'{m["id"].split("-", 1)[1]}\n{m["snr"]:g} dB',
                                    text=f'{m["id"]}, {m["snr"]:g} dB, {m["model"]}') for i, m in enumerate(found)]),
                           y=dict(label='bit error rate', log=True),
                           series=[dict(name=label, slot=slots[label], points=[dict(m['points'][label], x=j)
                                                                               for j, m in enumerate(found) if label in m['points']])
                                   for label in labels],
                           limits=[dict(name='required', points=[dict(x=j, y=m['ber']) for j, m in enumerate(found)])]))
    head = ['row', 'pair', 'mode', 'bench channel', 'SNR dB', 'required BER', 'bits', 'errors', 'BER',
            'clustered one-sided 95% lower', 'clustered one-sided 95% upper', 'trials counted', 'not acquired',
            'trial errors', 'verdict', 'reason']
    return part(conformance=rows, charts=charts, tables=[('Pairs per row', head, table)], receipts=receipts,
                unmeasured=missing)


def read_realtime(directory, plan):
    sides = {'A': 'endpoint A (calls)', 'B': 'endpoint B (answers)'}
    usage, timing, missing, notes, facts = [], [], [], [], []
    rtf, service, misses, bench = {}, {}, {}, 0
    for run in ('unpaced', 'paced'):
        path = directory / run / 'run'
        if not (path / 'plan.json').exists():
            missing.append(f'{run}: the sweep wrote no results')
            continue
        cells = sweep_cells(path)
        config = (cells[0][0]['resolved'].get('realtime') or {}) if cells else {}
        if config.get('paced'):
            notes.append(f'Paced sessions run against the wall clock: late TX becomes silence and a backlogged capture is '
                         f'lost ({config["underrun_policy"]}, {config["overrun_policy"]}). They depend on host timing and '
                         'are not repeatable.')
        for cell, result in cells:
            record = (result or {}).get('realtime') if (result or {}).get('valid_protocol_observation') else None
            if record is None:
                why = unmeasured(cell, result)
                missing.append(f'{run} replicate {cell["replicate"]}: {why}')
                usage.append([run, cell['replicate'], '-', *[None] * 8, why])
                continue
            if not facts:
                facts = [('block', f'{record["block_ms"]} ms'), ('CPU sampling', (record.get('sampling') or {}).get('cpu')),
                         ('host CPU kernel seconds', (record.get('cpu_kernel') or {}).get('seconds'))]
            for side, e in record['endpoints'].items():
                who, cpu, svc = sides[side], e['cpu_per_block'] or {}, e['service_per_block'] or {}
                if e['rtf'] is not None:
                    rtf.setdefault(f'{run}, {who}', []).append(e['rtf'])
                for q in ('p50', 'p99'):
                    if svc.get(q) is not None:
                        service.setdefault(f'{run}, {who}, {q}', []).append(svc[q])
                memory = e['sampled_peak_memory_bytes']
                usage.append([run, cell['replicate'], who, e['rtf'], e.get('kernel_units_per_audio_second'), cpu.get('p50'),
                              cpu.get('p95'), cpu.get('p99'), cpu.get('max'), memory / 2**20 if memory is not None else None,
                              e['rtf_reason'] or e['sampling_reason'] or ('measured' if not e['tree_shrank'] else
                                                                          f'{e["tree_shrank"]} blocks with no CPU figure')])
                d = e.get('deadlines')
                timing.append([run, cell['replicate'], who, svc.get('p50'), svc.get('p95'), svc.get('p99'), svc.get('max'),
                               *((d['missed_blocks'], (d['lateness_ms'] or {}).get('p99'), d['overruns'],
                                  d['lost_capture_samples'], d['max_backlog_blocks']) if d else [None] * 5)])
                if d:
                    count = misses.setdefault(who, [0, 0])
                    count[0] += d['missed_blocks']
                    count[1] += d['overruns']
            if record.get('bench'):
                bench += record['bench']['late_blocks']
    charts = []
    if rtf:
        charts.append(dict(kind='spread', title='CPU seconds per audio second', x=dict(label='CPU seconds per audio second'),
                           caption='Endpoint process tree from launch to reap, over the session\'s audio',
                           groups=[dict(label=k, values=v) for k, v in rtf.items()]))
    if service:
        charts.append(dict(kind='spread', title='Block service time over block duration',
                           caption='Each session\'s median and 99th percentile; above 1 a block took longer than it lasts',
                           x=dict(label='service time / block duration'), groups=[dict(label=k, values=v) for k, v in service.items()]))
    if misses:
        bars = [dict(label=f'{who}: {name}', value=value) for who, counts in misses.items()
                for name, value in zip(('missed deadlines', 'capture overruns'), counts)]
        charts.append(dict(kind='bars', title='Paced sessions: missed deadlines and capture overruns', category='count',
                           caption='Wall clock; not repeatable', x=dict(label='blocks'),
                           bars=bars + [dict(label='bench fell behind', value=bench)]))
    return part(charts=charts, notes=notes, facts=facts, unmeasured=missing, tables=[
        ('CPU and memory per session', ['run', 'replicate', 'endpoint', 'CPU s per audio s', 'kernel units per audio s',
                                        'CPU per block p50', 'p95', 'p99', 'max', 'peak memory MiB', 'note'], usage),
        ('Block service and paced deadlines', ['run', 'replicate', 'endpoint', 'service per block p50', 'p95', 'p99', 'max',
                                               'missed blocks', 'lateness p99 ms', 'overruns', 'lost capture samples',
                                               'largest backlog blocks'], timing)])


def interference_label(cell):
    channel = cell['channel']
    if 'audio_faults' in cell:
        return 'declared audio faults'
    if channel.get('interferers'):
        i = channel['interferers'][0]
        kind = {'cw/1': 'CW', 'sweep/1': 'swept carrier', 'keyed-audio/1': 'keyed audio'}.get(i['kind'], i['kind'])
        return f'co-channel {kind} at SIR {i["sir_db"]:g} dB'
    if channel.get('impulsive'):
        p = channel['impulsive']
        return f'Class A noise, A {p["A"]:g}, gamma {p["gamma"]:g}, {p["emission_ms"]:g} ms'
    return 'noise only'


def deliveries(cells, label):
    """Sessions planned, valid and delivered, times to deliver, and why the rest have no valid observation, per label."""
    groups = {}
    for cell, result in cells:
        g = groups.setdefault(label(cell), dict(planned=0, valid=0, delivered=0, times=[], why={}))
        g['planned'] += 1
        if not (result or {}).get('valid_protocol_observation'):
            why = unmeasured(cell, result)
            g['why'][why] = g['why'].get(why, 0) + 1
            continue
        g['valid'] += 1
        g['delivered'] += result.get('protocol_outcome') == 'delivery'
        g['times'] += [t['time_to_deliver_samples'] / RATE for t in result.get('transfers', [])
                       if t.get('success') and t.get('time_to_deliver_samples') is not None]
    return groups


def delivery_row(g):
    """Planned, valid and delivered sessions, the delivered share with its 95% interval, the median time to deliver,
    the state and why sessions are missing."""
    from verdict_stats import clopper_pearson
    low, high = clopper_pearson(g['delivered'], g['valid'], .95) if g['valid'] else (None, None)
    why = '; '.join(f'{n} {reason}' for reason, n in g['why'].items())
    return [g['planned'], g['valid'], g['delivered'], g['delivered'] / g['valid'] if g['valid'] else None, low, high,
            quantile(sorted(g['times']), .5), 'measured' if g['valid'] else {'status': 'not testable'}, why or None]


def read_interference(directory, plan):
    [planned] = [s for s in plan['sections'] if s['id'] == directory.name]
    cells = sweep_cells(directory / 'run')
    groups, missing, applied = deliveries(cells, interference_label), [], {}
    for _, result in cells:
        for seam, receipt in (((result or {}).get('audio_faults') or {}).get('seams') or {}).items():
            count = applied.setdefault(seam, [0, 0])
            count[0] += receipt['applied_events']
            count[1] += receipt['pending_events']
    order = ('noise only', 'co-channel CW', 'co-channel', 'Class A', 'declared')
    groups = dict(sorted(groups.items(), key=lambda item: next(i for i, p in enumerate(order) if item[0].startswith(p))))
    rows = []
    for label, g in groups.items():
        row = delivery_row(g)
        if row[-1]:
            missing.append(f'{label}: {row[-1]}')
        rows.append([label, planned['snr_db'], *row])
    for item in planned['items']:
        if not item['runnable']:
            rows.append([item['label'], planned['snr_db'], 0, 0, None, None, None, None, None, {'status': 'not testable'},
                         item['reason']])
    snr = f'{planned["snr_db"]:g} dB SNR'
    charts = []
    if any(g['valid'] for g in groups.values()):
        charts.append(dict(kind='bars', title=f'Sessions delivered at {snr}', category='condition', x=dict(label='sessions'),
                           caption='Measured; no written requirement applies',
                           bars=[dict(label=label, value=g['delivered'], note=f'{g["delivered"]} of {g["valid"]} valid sessions')
                                 for label, g in groups.items() if g['valid']]))
    if any(g['times'] for g in groups.values()):
        charts.append(dict(kind='spread', title=f'Time to deliver at {snr}', x=dict(label='seconds from offer to delivery'),
                           groups=[dict(label=label, values=g['times']) for label, g in groups.items() if g['times']]))
    faults = []
    for cell, _ in cells:
        if 'audio_faults' in cell and not faults:
            for f in cell['audio_faults']['declared']:
                size = f'{f["samples"]:+d} samples' if f['kind'] == 'slip' else f'{f["ms"]:g} ms'
                when = f'{f["count"]} in {f["window_seconds"][0]:g}-{f["window_seconds"][1]:g} s' if 'count' in f \
                    else f'at {f["at_seconds"]:g} s'
                events = [e for e in cell['audio_faults']['events'] if e['seam'] == f['seam'] and e['kind'] == f['kind']]
                faults.append([f['kind'], f['seam'], size, when, f.get('repeat', 1), len(events)])
    head = ['condition', 'SNR dB', 'sessions planned', 'valid', 'delivered', 'delivery share', '95% low', '95% high',
            'median seconds to deliver', 'state', 'note']
    return part(charts=charts, unmeasured=missing, tables=[
        ('Delivery by condition', head, rows),
        ('Declared audio faults, as realized in the first session', ['kind', 'seam', 'size', 'when', 'repeat', 'events'], faults)],
        facts=[(f'faults applied at {seam}', f'{a} of {a + p} events') for seam, (a, p) in sorted(applied.items())])


def front_end_label(cell):
    declared = (cell.get('front_end') or {}).get('declared') or {}
    a, b = (declared.get(side, 'ideal/1') for side in 'AB')
    name = lambda e: e if isinstance(e, str) else e['profile'] + ''.join(f', {k} {v:g}' for k, v in e.items() if k != 'profile')
    return f'{name(a)} on both stations' if a == b else f'A {name(a)}, B {name(b)}'


def channel_label(cell):
    channel = cell['channel']
    return 'clean channel' if channel['model'] == CLEAN else f'{channel["model"]} at {channel["snr_db"]:g} dB SNR'


def read_front_end(directory, plan):
    groups = deliveries(sweep_cells(directory / 'run'), lambda cell: (channel_label(cell), front_end_label(cell)))
    order = lambda key: (key[0] != 'clean channel', key[0],
                         next((i for i, p in enumerate(FRONT_ENDS) if key[1].startswith(p)), len(FRONT_ENDS)), key[1])
    groups = dict(sorted(groups.items(), key=lambda item: order(item[0])))
    rows, missing = [], []
    for (channel, front), g in groups.items():
        row = delivery_row(g)
        if row[-1]:
            missing.append(f'{channel}, {front}: {row[-1]}')
        rows.append([channel, front, *row])
    fronts = list(dict.fromkeys(k[1] for k in groups))
    channels = list(dict.fromkeys(k[0] for k in groups))
    series = [dict(name=channel, slot=i, points=[dict(x=j, y=row[5], lo=row[6], hi=row[7])
                                                 for j, front in enumerate(fronts)
                                                 for row in rows if row[:2] == [channel, front] and row[3]])
              for i, channel in enumerate(channels)]
    charts = []
    if any(s['points'] for s in series):
        charts.append(dict(kind='lines', title='Delivered share by front end', join=False,
                           caption='Measured; bars: Clopper-Pearson 95% interval', band=('95% low', '95% high'),
                           x=dict(label='front end', ticks=[dict(x=j, label=front.split(' on ')[0], text=front)
                                                            for j, front in enumerate(fronts)]),
                           y=dict(label='delivered share', min=0, max=1), series=series))
    if any(g['times'] for g in groups.values()):
        charts.append(dict(kind='spread', title='Time to deliver by front end', x=dict(label='seconds from offer to delivery'),
                           groups=[dict(label=f'{channel}, {front.split(" on ")[0]}', values=g['times'])
                                   for (channel, front), g in groups.items() if g['times']]))
    head = ['channel', 'front end', 'sessions planned', 'valid', 'delivered', 'delivery share', '95% low', '95% high',
            'median seconds to deliver', 'state', 'note']
    return part(charts=charts, unmeasured=missing, tables=[('Delivery by channel and front end', head, rows)])


ACCESS_STATES = {'meets': 'passed', 'differs': 'did not pass', 'not-shown': 'not testable'}
# Rows the bench did not carry out, and faults it cannot tell apart from its own harness's.
NOT_MEASURED = ('not-run', 'adapter-error', 'source-mismatch', 'station-fault')
UNATTRIBUTED = 'fault during the scenario; the bench cannot attribute it'
STEP_FAULTS = ('adapter-error', 'station-fault')


def occupant(case):
    i = case['interferer']
    if i is None:
        return 'clear channel'
    names = {'noise-bursts': 'noise bursts', 'capture': 'captured transmission'}
    kind = 'CW' if i['kind'] == 'cw/1' else names[i['source']]
    return f'{kind} at SIR {i["sir_db"]:g} dB'


def busy_spans(lines, end):
    """Intervals from each busy-on line to the next busy-off, the last open one ending at `end`."""
    spans, start = [], None
    for e in lines:
        if e['kind'] == 'busy-on' and start is None:
            start = e['t_s']
        elif e['kind'] == 'busy-off' and start is not None:
            spans.append([start, e['t_s']])
            start = None
    return spans + ([[start, end]] if start is not None else [])


def access_timeline(row, what):
    """Times in the row count from the anchor, else the call, else the session start, as the tool measured them."""
    if row.get('anchor_sample') is not None:
        origin, named = row['anchor_sample'], 'interferer start' if row['interferer'] else 'nominal interferer start'
    elif row.get('call_sample') is not None:
        origin, named = row['call_sample'], 'call'
    else:
        origin, named = 0, 'session start'
    end = round(row['simulated_s'] - origin / RATE, 4)
    lanes = [dict(name='interferer occupied', slot=1, spans=row['occupied_s'])]
    lanes += [dict(name=f'{side} keyed', slot=0 if side == 'A' else 2, spans=row['keyings_s'][side]) for side in 'AB']
    if row['host_status'] is None:
        for side in 'AB':
            lines = [e for e in row['status'] if e['endpoint'] == side and e['kind'] in ('busy-on', 'busy-off')]
            if lines:
                lanes.append(dict(name=f'{side} reports busy', slot=3, spans=busy_spans(lines, end),
                                  events=[dict(x=e['t_s'], name=e['line']) for e in lines]))
    return dict(kind='timeline', title=row['id'], caption=f'{what}; seconds from the {named}',
                x=dict(label='seconds'), lanes=lanes,
                marks=[dict(name=f'{c["command"]} to {c["endpoint"]}', x=c['t_s']) for c in row['commands']])


def read_channel_access(directory, plan):
    [planned] = [s for s in plan['sections'] if s['id'] == directory.name]
    access = load(directory / 'run' / 'plan.json')
    found = latest(directory / 'run', 'result-*.json')
    if found is None:
        return part(notes=['The run wrote no result.'], unmeasured=['the run wrote no result'])
    result = load(found)
    measured = load(directory / 'run' / 'sources' / 'sources.json')
    [station], [entry] = result['stations'], access['stations']
    cases = {c['id']: c for c in entry['scenarios']}
    requirement = access['requirement']
    standard, clause = citation(requirement['source'])
    rows, charts, table, missing = [], [], [], []
    for r in station['scenarios']:
        case, faulted = cases[r['id']], r['outcome'] == 'station-fault'
        what = occupant(case)
        if case['placement'] == 'before-call' and case['interferer']:
            rows.append(dict(standard=standard, clause=clause, requirement=f'{r["id"]}: {requirement["text"]}',
                             state='not testable' if faulted else ACCESS_STATES[r['verdict']],
                             detail=UNATTRIBUTED if faulted else r['reason']))
        if r['outcome'] in NOT_MEASURED:
            missing.append(f'{r["id"]}: {r.get("detail") or r["reason"]}')
            state = f'not measured: {r["outcome"]}'
        else:
            state = {'status': ACCESS_STATES[r['verdict']]} if r['verdict'] != 'measured' else 'measured'
        note = UNATTRIBUTED + f' ({r["detail"]})' if faulted else r.get('reason') or r.get('detail')
        if r['outcome'] == 'not-run':
            table.append([r['id'], what, 'not run', *[None] * 5, state, note])
            continue
        busy = 'no host status' if r['host_status'] else r['busy_at_first_keyup']
        table.append([r['id'], what, r['outcome'], r['first_keyup_s']['A'], r['first_keyup_after_call_s'],
                      r['overlap_s']['A'], r['overlap_s']['B'], busy, state, note])
        # Without stations there are no keyings or status lines to draw.
        if r['linked_s'] is not None:
            charts.append(access_timeline(r, what))
    for item in planned['items']:
        if not item['runnable']:
            # The operator's choice, or the tool's refusal of what was declared; neither holds the section incomplete.
            why = (f'{NO_SOURCE}; no capture was supplied, so this does not hold the section incomplete'
                   if item['reason'] == NO_SOURCE else item['reason'])
            rows.append(dict(standard=standard, clause=clause, requirement=f'{item["label"]} before a call: {requirement["text"]}',
                             state='not testable', detail=why))
            table.append([f'{item["label"]} scenarios', item['label'], 'not planned', *[None] * 5,
                          {'status': 'not testable'}, why])
    head = ['scenario', 'interferer', 'outcome', 'A first key-up s', 'A first key-up after the call s',
            'A keyed while occupied s', 'B keyed while occupied s', 'A busy at key-up', 'verdict', 'reason']
    counts = ', '.join(f'{k} {v}' for k, v in sorted(result['counts'].items()))
    return part(conformance=rows, charts=charts, unmeasured=missing, tables=[('Scenarios', head, table)],
                facts=[('plan sha256', result['plan_sha256']), ('root seed', access['root_seed']),
                       ('host status', entry['host_status'] or f'{entry["host_interface"]} host interface'), ('verdicts', counts),
                       *[(f'{k} source sha256', measured[k]['sha256']) for k in access['sources']],
                       ('result', found.relative_to(directory).as_posix())])


def step_label(step):
    if step['kind'] == 'lose':
        x = step['lose']
        return f'lose {x["side"]} keying {x["ordinal"]}' + ('' if x['phase'] == 'any' else f' of {x["phase"]}')
    if step['kind'] == 'host':
        return f'{step["command"] or "speed command"} to {step["sides"][0]}'
    if step['kind'] == 'snr':
        return f'SNR {step["from_db"]:g} to {step["to_db"]:g} dB'
    return 'none'


def steps_timeline(row):
    lanes = [dict(name=f'{side} keyed', slot=0 if side == 'A' else 2, spans=row['keyings_s'][side]) for side in 'AB']
    s = row['step']
    if s.get('outcome') == 'lost':
        lanes.append(dict(name=f'{s["lose"]["side"]} keying lost', slot=1, spans=[[s['keying']['start_s'], s['keying']['end_s']]]))
    for side in 'AB':
        if row['speed_reports'][side]:
            lanes.append(dict(name=f'{side} speed reports', slot=3, spans=[],
                              events=[dict(x=e['t_s'], name=e['line']) for e in row['speed_reports'][side]]))
    marks = [dict(name=f'{c["command"]} to {c["endpoint"]}', x=c['t_s']) for c in row['commands']
             if not c['command'].startswith('SEND')]
    if s.get('at_s') is not None and s['kind'] == 'snr':
        marks.append(dict(name=step_label(s), x=s['at_s']))
    return dict(kind='timeline', title=row['id'], caption=f'{step_label(s)}; seconds from the call', x=dict(label='seconds'),
                lanes=lanes, marks=marks)


def read_contact_steps(directory, plan):
    found = latest(directory / 'run', 'result-*.json')
    if found is None:
        return part(notes=['The run wrote no result.'], unmeasured=['the run wrote no result'])
    result = load(found)
    [pair] = result['pairs']
    rows, charts, missing = [], [], []
    seconds = lambda r, d: next((t['seconds'] for t in r.get('transfers', ()) if t['direction'] == d), None)
    for r in pair['scenarios']:
        s = r['step']
        if r['outcome'] in ('not-run', 'not-applicable'):
            if r['outcome'] == 'not-run':
                missing.append(f'{r["id"]}: {r["reason"]}')
            rows.append([r['id'], step_label(s), r['outcome'], None, *[None] * 7, r['reason']])
            continue
        if r['outcome'] in STEP_FAULTS:
            missing.append(f'{r["id"]}: {r["detail"]}')
        k = s.get('keying') or {}
        rows.append([r['id'], step_label(s), r['outcome'], s['outcome'], s.get('phase') or s.get('at_s'), k.get('seconds'),
                     s.get('resumed_by'), s.get('silence_s'), s.get('repeats_before_reply'),
                     seconds(r, 'A->B'), seconds(r, 'B->A'),
                     s.get('reason') or r.get('detail') or (f'{s["bit_rate_before"]} to {s["bit_rate_after"]} bit/s'
                                                             if s.get('bit_rate_before') is not None else None)])
        if r.get('linked_s') is not None:
            charts.append(steps_timeline(r))
    head = ['scenario', 'step', 'contact outcome', 'step outcome', 'lost phase or step time s', 'lost keying s',
            'next keyed by', 'silence after s', 'repeats before a reply', 'A->B s', 'B->A s', 'note']
    counts = ', '.join(f'{k} {v}' for k, v in sorted(result['counts'].items()))
    return part(charts=charts, unmeasured=missing, tables=[('Contacts', head, rows)],
                facts=[('plan sha256', result['plan_sha256']), ('outcomes', counts),
                       ('result', found.relative_to(directory).as_posix())])



# A new result schema is one reader here and its section in plan_sections.
READERS = {'channel-validate': read_channel_validity, 'channel-sound': read_channel_sounding,
           'winlink': read_winlink, 'emissions': read_emissions, 'fuzz': read_fuzz, 'sweep': read_sweep,
           'matrix-v02': read_tables_vara, 'passband': read_passband, 'contacts': read_contacts, 'willt125': read_serial, 'linuxale': read_ale,
           'phy-ber': read_phy, 'realtime': read_realtime, 'interference': read_interference,
           'front-end': read_front_end, 'channel-access': read_channel_access, 'contact-steps': read_contact_steps}


def status(directory, plan, s):
    if not s['applies']:
        return 'inapplicable', s['reason']
    state = read_state(directory, s)
    if state is None:
        return 'not run', None
    if state['plan_sha256'] != plan['plan_sha256']:
        return 'failed', 'run under another plan'
    for index, c in enumerate(s['commands']):
        done = state['commands'].get(str(index))
        if done is None:
            return 'incomplete', f'stopped before hfinterop {" ".join(c["argv"])}'
        if done['exit'] not in c['ok']:
            log = Path(directory) / 'sections' / s['id'] / f'command-{index}.log'
            tail = log.read_text(errors='replace').strip().splitlines()[-3:] if log.exists() else []
            return 'failed', f'hfinterop {" ".join(done["argv"])} exited {done["exit"]}' + (
                ': ' + ' / '.join(tail) if tail else '')
        if done.get('unrun'):
            return 'incomplete', f'{done["unrun"]} cells not yet run; run again to resume'
    return 'complete', None


def render(directory):
    directory = Path(directory)
    plan = load_plan(directory)
    station = plan['implementation']['name']
    sections = []
    for s in plan['sections']:
        state, reason = status(directory, plan, s)
        entry = dict(id=s['id'], title=s['title'], tool=s['tool'], group=s['group'], status=state, reason=reason,
                     estimate_s=s['estimate_s'], peers=s['peers'], **part())
        if state in ('complete', 'failed', 'incomplete'):
            reader = READERS[s['tool']]
            try:
                entry.update(reader(directory / 'sections' / s['id'], plan))
            except FileNotFoundError as error:
                entry['notes'] = [f'No result file: {Path(error.filename).name}' if error.filename else str(error)]
            except KeyError as error:
                entry['status'], entry['reason'] = 'unreadable', f'a result file has no {error.args[0]} field'
            except Exception as error:
                entry['status'], entry['reason'] = 'unreadable', str(error) or f'the reader stopped ({type(error).__name__})'
            if entry['status'] == 'complete' and entry['unmeasured']:
                entry['status'], entry['reason'] = 'incomplete', 'not measured: ' + '; '.join(entry['unmeasured'])
        sections.append(entry)
    interop = {}
    for plan_section, s in zip(plan['sections'], sections):
        if not (s['differences'] or s['selfpairs'] or s['clean']):
            continue
        group = interop.setdefault(s['group'], dict(group=s['group'], title=plan_section['group_title'],
                                                    differences=[], selfpairs=[], clean=[]))
        for key in ('differences', 'selfpairs', 'clean'):
            group[key] += s[key]
    for group in interop.values():
        differences, selfpairs = clean_differences(group.pop('clean'), station)
        group['differences'] += differences
        group['selfpairs'] += selfpairs
    peers = {}
    for s in sections:
        for name in s['peers'] if s['status'] != 'inapplicable' else ():
            peers.setdefault(name, {})
        for name, receipt in s['receipts'].items():
            if receipt:
                peers[name] = receipt
    peers.setdefault(station, {})
    conformance = [r for s in sections for r in s['conformance']]
    report = dict(schema=SCHEMA, implementation=plan['implementation'], plan_sha256=plan['plan_sha256'],
                  plan_harness=plan['harness'], render_harness=harness(), root_seed=plan['root_seed'],
                  counts=dict(conformance={state: sum(r['state'] == state for r in conformance) for state in STATES},
                              differences=sum(d['value'] or 0 for g in interop.values() for d in g['differences']),
                              peers=len([p for p in peers if p != station]),
                              sections={state: sum(s['status'] == state for s in sections) for state in
                                        ('complete', 'failed', 'incomplete', 'not run', 'unreadable', 'inapplicable')}),
                  peers=peers, sections=sections, interop=list(interop.values()))
    from modem_report_html import write
    (directory / 'report.json').write_text(json.dumps(report, indent=2, default=str) + '\n')
    (directory / 'report.html').write_text(write(report))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog='hfinterop modem-report',
                                     description='Run one named implementation through every applicable bench test and report.')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('plan', help='work out which tests apply and write plan.json')
    p.add_argument('implementation', metavar='IMPL', help='a station name, as kits name it')
    p.add_argument('--out', type=Path, required=True, help='a new report directory')
    p.add_argument('--replicates', type=int, default=REPLICATES, help=f'sweep replicates per cell; default {REPLICATES}')
    p.add_argument('--passband', type=passband_argument, action='append', default=[], metavar='[LABEL=]LOW:HIGH',
                   help='a passband the implementation declares, in audio Hz, for every setting or the setting LABEL '
                        '(such as "500 Hz"); repeatable')
    p.add_argument('--passband-width', type=width_argument, action='append', default=[], metavar='[LABEL=]HZ',
                   help='a width the implementation declares, judged about the measured centroid; repeatable')
    p.add_argument('--interferer-source', type=Path, metavar='PATH',
                   help='48 kHz mono float64 PCM for the co-channel keyed-audio interferer; without it that '
                        'condition is not testable')
    r = sub.add_parser('run', help='run the plan, resuming where it stopped')
    r.add_argument('directory', type=Path)
    d = sub.add_parser('render', help='write report.html and report.json from result files only')
    d.add_argument('directory', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'plan':
            plan = make_plan(args.implementation, args.out, args.replicates,
                             claims_of(args.passband, args.passband_width), args.interferer_source)
            for s in plan['sections']:
                print(f'{s["id"]:<32} {s["estimate_s"] / 3600:8.1f} h' if s['applies']
                      else f'{s["id"]:<32}     n/a   {s["reason"]}')
            print(f'{"total":<32} {plan["estimate_s"] / 3600:8.1f} h   plan {plan["plan_sha256"][:16]}')
            return 0
        if args.command == 'run':
            return run(args.directory)
        report = render(args.directory)
        print(f'{args.directory / "report.html"}: {sum(report["counts"]["conformance"].values())} verdicts, '
              f'{report["counts"]["differences"]} differences against {report["counts"]["peers"]} peers')
        return 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
