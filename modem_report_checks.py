# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Peer-free checks of hfinterop modem-report on synthetic result directories."""
import csv
import functools
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from audio_faults import lines
import channel_access as ca
from channel_access_checks import SEED as ACCESS_SEED, SHORT, hooks, ready
from channel_rng import canonical
import contact_steps as cs
from contact_steps_checks import SEED as STEPS_SEED, SHORT as STEPS_SHORT, hooks as steps_hooks, ready as steps_ready
from emissions import SM1541
import modem_report as mr
import phy_ber
from phy_checks import Fake, FakeLink
from phy_requirements import requirement, requirements
import realtime_checks
from sweep_checks import plan as fixture_sweep
from interop_sweep import expand

NAME = 'example'
PEERS = ('example', 'peer-a', 'peer-b')
RECEIPTS = {'example': dict(tag='v1.0.0', commit='a' * 40), 'peer-a': dict(commit='b' * 40),
            'peer-b': dict(version='2.0.0', commit='c' * 40)}
CONDITIONS = [(mr.CLEAN, None)] + [(m, s) for m in ('awgn/1', 'watterson-good/1') for s in (0, 5, 10, 15, 20)]
UNREADY = {'speedbird': 'not set up here', 'mercury': 'not set up here'}
# A fictional station whose adapter runs off the staged sample clock.
OFF_CLOCK = ('offclock', 'peer-offclock')
STAGED = 'adapter lacks staged sample barriers; paced STEP is excluded from deterministic sweeps'
NOT_SET_UP = 'peer-c is not set up here'


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2))


def ran(root, s, plan, exits, unrun=0):
    dump(root / 'sections' / s['id'] / 'state.json', dict(plan_sha256=plan['plan_sha256'], commands={
        str(i): dict(argv=c['argv'], exit=code, seconds=1.0, **({'unrun': unrun} if c['summary'] else {}))
        for i, (c, code) in enumerate(zip(s['commands'], exits))}))


def identity(receipt):
    return hashlib.sha256(canonical(receipt)).hexdigest()


def bench(monkeypatch):
    """Stand-ins for kit resolution, which needs prepared kits; sweeps and channel-access share one clock rule."""
    def resolve(protocol, kit, surface):
        if kit in UNREADY:
            return dict(status='not-applicable', reason=UNREADY[kit])
        worker = {} if kit == OFF_CLOCK[1] else dict(clock_contract='staged-sample/1')
        return dict(status='ready', reason=None, bandwidths_hz=[500], worker=worker)

    def endpoint(protocol, station):
        if station in UNREADY:
            return None, UNREADY[station]
        return dict(bandwidths_hz=[500, 2300, 2750] if protocol == 'vara' else [500]), None

    def expand(spec):
        for station in spec['stations']:
            if station in UNREADY:
                raise ValueError(UNREADY[station])
        if any(i['kind'] == 'keyed-audio/1' and 'source' not in i
               for c in spec['channel']['conditions'] for i in c.get('interferers', ())):
            raise ValueError('a sweep keyed-audio interferer names its source file by path')
        # The 2750 Hz setting stands in for one the sweep cannot run.
        def capability(hz, pair):
            if any(resolve(spec['protocol'], s, None)['worker'].get('clock_contract') != 'staged-sample/1' for s in pair):
                return dict(status='not-applicable', reason=STAGED)
            return dict(status='ready' if hz != 2750 else 'not-applicable', reason='stand-in refusal')
        cells = [dict(capability=capability(hz, pair), bandwidth_hz=hz, resolved=dict(observation_samples=48000 * 90))
                 for hz in spec['bandwidths_hz'] for pair in spec['pairs'] for _ in spec['callers']
                 for _ in spec['channel']['conditions'] for _ in range(spec['replicates'])]
        return dict(schema='hfinterop.expanded-sweep/1', specification=spec, cells=cells, plan_sha256=mr.digest(spec))
    families = dict(mr.families(), **{OFF_CLOCK[0]: (OFF_CLOCK[1],)})
    monkeypatch.setattr(mr, 'families', lambda: families)
    import sweep_backends
    monkeypatch.setattr(sweep_backends, 'resolve', resolve)
    monkeypatch.setattr(mr, 'endpoint', endpoint)
    monkeypatch.setattr(mr, 'screen', lambda protocol, station: ({}, None))
    monkeypatch.setattr(mr, 'expand_sweep', expand)
    monkeypatch.setattr(mr, 'kit_ready', lambda kit: None)


def sweep_result(directory, pairs, failed=None, receipts=RECEIPTS, unexercised=None, unrun=()):
    """failed and unexercised count clean-channel sessions by (a, b, caller); unrun pairs have no valid session."""
    failed, unexercised = failed or {}, unexercised or {}
    run = directory / 'run'
    cells, groups, rows = [], {}, []
    for a, b in pairs:
        for caller in ('A', 'B'):
            ends = dict(endpoint_a=identity(receipts[a]), endpoint_b=identity(receipts[b]), caller=caller)
            cells.append(dict(a=a, b=b, caller=caller, resolved=dict(endpoints=[dict(source_receipt=receipts[a]),
                                                                                dict(source_receipt=receipts[b])])))
            valid = 0 if (a, b, caller) in unrun else 10
            for model, snr in CONDITIONS:
                fails = failed.get((a, b, caller), 0) if snr is None else 0
                delivered = valid - fails if snr is None else min(valid, snr // 2 + (4 if model == 'awgn/1' else 0) + 1)
                share = delivered / valid if valid else None
                channel = dict(model=model, **({'snr_db': snr} if snr is not None else {}))
                groups[f'{a}{b}{caller}{model}{snr}'] = dict(
                    condition=dict(ends, channel=channel, coverage='exercised'),
                    summary=dict(delivery=dict(denominator=valid, probability=share,
                                               interval95=[max(0, share - .2), min(1, share + .2)] if valid else [None, None]),
                                 aggregate_budget_goodput_bps=40.0 * delivered if valid else None, failed=fails,
                                 valid=valid, requested=10,
                                 categories={'delivery': delivered, **({'arq-timeout': fails} if fails else {})}))
                for r in range(valid):
                    transfers = [dict(success=r >= fails, time_to_deliver_samples=48000 * (8 + r))]
                    rows.append(dict(a=a, b=b, caller=caller, model=model, snr_db='' if snr is None else snr,
                                     infrastructure_status='ok' if r else 'harness-error',
                                     useful_bits=400 * delivered + 10 * r, observation_samples=480000,
                                     transfers_json=json.dumps(transfers)))
            if (a, b, caller) in unexercised:
                n = unexercised[(a, b, caller)]
                groups[f'{a}{b}{caller}-unexercised'] = dict(
                    condition=dict(ends, channel=dict(model=mr.CLEAN), coverage='unexercised'),
                    summary=dict(delivery=dict(denominator=n, probability=0, interval95=[0, .3]),
                                 aggregate_budget_goodput_bps=None, failed=n, valid=n, requested=n, categories={}))
    dump(run / 'plan.json', dict(plan_sha256='d' * 64, cells=cells,
                                 dependencies={s: dict(source_receipt=receipts[s]) for pair in pairs for s in pair}))
    thresholds = [dict(condition=dict(a=a, b=b, caller='A', model='awgn/1'), status='fitted',
                       estimates=[dict(probability=.5, snr_db=7.5, interval_db=[5.1, 9.8])]) for a, b in pairs[:1]]
    dump(run / 'summary-000000.json', dict(condition_groups=groups, statistics=dict(thresholds=thresholds),
                                           complete_matrix=False, requested=len(rows), valid=len(rows)))
    with (run / 'rows-000000.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=['a', 'b', 'caller', 'model', 'snr_db', 'infrastructure_status',
                                                    'useful_bits', 'observation_samples', 'transfers_json'])
        writer.writeheader()
        writer.writerows(rows)


def winlink_result(directory):
    run = directory / 'run'
    points = [dict(profile=p, snr_db=s, verdict='qualifies' if s > 20 or p == 'WGN' else 'below-target', deliveries=5,
                   trials=5, goodput_bytes_per_minute=9000 + 300 * s - (2000 if p == 'MPP' else 0),
                   target_bytes_per_minute=12000 + 200 * s, role='scored')
              for p in ('WGN', 'MPG', 'MPP') for s in (20, 25, 30)]
    profiles = {p: dict(qualifying_points=3 if p == 'WGN' else 1, required=2,
                        verdict='pass' if p == 'WGN' else 'fail') for p in ('WGN', 'MPG', 'MPP')}
    dump(run / 'plan.json', dict(endpoints=[dict(kit=NAME, source_receipt=RECEIPTS[NAME])] * 2))
    dump(run / 'report-001' / 'record.json', dict(
        path='speed', verdict='fail', plan_sha256='e' * 64, scoring_sha256='f' * 64, bench_problem=None,
        score=dict(points=points, recorded=[], path=dict(verdict='fail', profiles=profiles)),
        supplementary=dict(confidence=.95, points=[dict(profile=p['profile'], snr_db=p['snr_db'], lower_bound=.55)
                                                   for p in points]),
        occupied_bandwidth=dict(verdict='within-ceiling', ceiling_hz=2400),
        integration=dict(checks=[dict(scenario='mail', requirement='mail-exchange', verdict='pass', detail='3 messages'),
                                 dict(scenario='busy', requirement='busy', verdict='not-shown', detail='no busy detector')])))


def emissions_result(directory):
    lower = [[float(x), -40.0 - x / 100, -10.0 if x < 2880 else -31.0] for x in range(1200, 5000, 200)]
    upper = [[float(x), -38.0 - x / 100, -10.0 if x < 2880 else -31.0] for x in range(1200, 9000, 200)]
    citation = f'{SM1541}, Annex 9 Figure 41'
    dump(directory / 'emissions.json', dict(schema='hfinterop.emissions/1', implementations=[dict(
        label=NAME, bursts=12, bursts_cut=12,
        worst=dict(occupied_hz=2210.0, x_db_26_hz=2400.0, peak_db=6.1, rise_ms=2.0, fall_ms=1.5,
                   mask_profile={'sm1541-amateur-hf': dict(source='tx-a.f64le', start_s=1.25, reference='pep',
                                                           margin_db=4.2, lower=lower, upper=upper)}),
        verdicts=[dict(limit='sm1541-amateur-hf', measure='out-of-band mask margin (dB)', citation=citation,
                       bursts=12, failed=0, untestable=0, passed=True, status='pass'),
                  dict(limit='sm1541-fixed-hf-up-to-50w', measure='out-of-band mask margin (dB)',
                       citation=f'{SM1541}, Annex 12 Table 38', bursts=12, failed=0,
                       untestable=12, passed=None, status='not testable within the audio bandwidth'),
                  dict(limit='winlink-acceptance', measure='99% occupied bandwidth (Hz)',
                       citation=f'{mr.WINLINK_STANDARD}, 99% occupied bandwidth', ceiling=2400, widest_hz=2210.0,
                       bursts=12, failed=0, status='within-ceiling', passed=True)])]))


PASSBAND = (dict(mode='500 Hz', claim=dict(width_hz=500), runnable=True),
            dict(mode='2300 Hz', claim=None, runnable=True),
            dict(mode='2750 Hz', claim=dict(low_hz=125, high_hz=2875), runnable=True),
            dict(mode='3000 Hz', claim=dict(width_hz=3000), runnable=False))


def passband_result(directory):
    """A declared width met, an undeclared setting, and declared edges the band runs past; 3000 Hz never ran."""
    implementations = []
    for setting, (lower, upper) in zip(PASSBAND[:3], ((1710., 2150.), (400., 2790.), (110., 2860.))):
        claim, centroid = setting['claim'], (lower + upper) / 2
        band = dict(occupied_lower_hz=lower, occupied_upper_hz=upper, occupied_width_hz=upper - lower,
                    x_db_26_lower_hz=lower - 40, x_db_26_upper_hz=upper + 40, centroid_hz=centroid)
        verdicts = []
        if claim:
            if 'width_hz' in claim:
                low, high = centroid - claim['width_hz'] / 2, centroid + claim['width_hz'] / 2
                beyond, excess, limit = None, max(0., upper - lower - claim['width_hz']), 'declared-width'
            else:
                low, high = claim['low_hz'], claim['high_hz']
                beyond = dict(lower=max(0., low - lower), upper=max(0., upper - high))
                excess, limit = max(beyond.values()), 'declared-passband'
            band.update(claim=claim, low_hz=low, high_hz=high, below_fraction=.002 if excess else 0.,
                        above_fraction=.004 if excess else 0., beyond_hz=beyond, excess_hz=excess, within=not excess)
            verdicts = [dict(limit=limit, measure='99% occupied band', citation='declared', bursts=6,
                             failed=2 if excess else 0, untestable=0, passed=not excess, status='fail' if excess else 'pass')]
        source = f'run/attempts/cell{setting["mode"][:-3]}/0001/tx-a.f64le'
        profile = [[f, 0. if lower <= f <= upper else -60. - abs(f - centroid) / 100] for f in range(0, 4000, 25)]
        bands = [dict(band, source=source, start_s=.5 * i, duration_s=1., short=i == 5) for i in range(6)]
        implementations.append(dict(label=setting['mode'], bursts=5, bursts_cut=6, bands=bands, verdicts=verdicts,
                                    worst=dict(passband=dict(bands[0], profile=profile))))
    dump(directory / 'emissions' / 'emissions.json', dict(schema='hfinterop.emissions/1', implementations=implementations))


def fuzz_result(directory, cases):
    run = directory / 'run'
    for case in cases:
        dump(run / 'cases' / case['id'] / 'case.json', dict(id=case['id'], requirement=dict(
            text='Commands end with a carriage return',
            source='Host Interface Spec for WL2K supported Protocols/TNCs (2017-11-09), section 4.1')))
    counts = {}
    for case in cases:
        counts[case['outcome']] = counts.get(case['outcome'], 0) + 1
    dump(run / 'result.json', dict(schema='hfinterop.host-fuzz/2', interface='vara', root_seed=7,
                                   target=dict(kind='kit', kit=NAME, provenance=RECEIPTS[NAME]),
                                   seam=dict(name='in-process-dispatch', meaning='Commands reach the dispatcher directly.'),
                                   counts=counts, faults=dict(crashed=counts.get('crashed', 0), hung=0),
                                   cases=cases, harness=dict(sha256={'host_fuzz.py': '1' * 64})))


SERIAL_PEER = 'peer-b'
SERIAL_STATIONS = (NAME, SERIAL_PEER)
# Receivers per station for each row the fixture's BER runs cover, and bits where the run is short of the design;
# 600-2ms-1hz has no run.
PHY_RUNS = {'4800-fixed': (dict(example=Fake(), **{SERIAL_PEER: Fake(flips=2e-3)}), None),
            '4800-2ms-0.5hz': (dict(example=Fake(flips=5e-4), **{SERIAL_PEER: Fake(flips=2e-3)}), 24000),
            '2400-fixed': (dict(example=Fake(flips=1e-5), **{SERIAL_PEER: Fake()}), 24000),
            '2400-2ms-1hz': (dict(example=Fake(garbage_after=0), **{SERIAL_PEER: Fake()}), 24000),
            '2400-2ms-5hz': (dict(example=Fake(flips=3e-4), **{SERIAL_PEER: Fake(flips=1e-3)}), 24000),
            '2400-5ms-1hz': (dict(example=Fake(), **{SERIAL_PEER: Fake(flips=1e-4)}), 24000),
            '1200-2ms-1hz': (dict(example=Fake(flips=1e-4), **{SERIAL_PEER: Fake()}), None),
            '300-5ms-5hz': (dict(example=Fake(), **{SERIAL_PEER: Fake()}), 24000),
            '150-5ms-5hz': (dict(example=Fake(flips=2e-4), **{SERIAL_PEER: Fake()}), 24000),
            '75-5ms-5hz': (dict(example=Fake(), **{SERIAL_PEER: Fake(flips=5e-4)}), 24000)}
# A run of the cross pairs only, which holds no self-pair for the named implementation.
PHY_PAIRS = {'300-5ms-5hz': [(SERIAL_PEER, NAME), (NAME, SERIAL_PEER)]}


class SerialLink(FakeLink):
    """The fake modem under the serial-tone mode names and interleaver spans, with the peer's receipt."""
    def timing(self, mode):
        return int(mode[:-1]), 4.8 if mode.endswith('L') else None

    def provenance(self):
        return RECEIPTS[SERIAL_PEER]


def serial_link(receivers):
    return SerialLink(receivers=receivers, stations=SERIAL_STATIONS,
                      modes={4800: '4800N', **{rate: f'{rate}L' for rate in (2400, 1200, 600, 300, 150, 75)}})


@functools.cache
def tool_output():
    """Results the real phy_ber and realtime code writes, made once: BER per row, and realtime receipts."""
    root = Path(tempfile.mkdtemp(prefix='modem-report-tools-'))
    for row_id, (receivers, bits) in PHY_RUNS.items():
        row = requirement(mr.PHY_TABLE, row_id)
        link = serial_link(receivers)
        plan = phy_ber.make_plan(link, row=row, bits=bits, pairs=PHY_PAIRS.get(row_id))
        phy_ber.run(root / 'phy' / row_id, link, plan, row, workers=1, report=lambda _: None)
    receipts = {}
    for run, realtime, modes in (('unpaced', mr.REALTIME, [('burn', .2), ('alloc', 32)]),
                                 ('paced', dict(mr.REALTIME, paced=True), [('stall', .08), ('burn', .05)])):
        cell = realtime_checks.cell(realtime=realtime)
        made = []
        for i in range(2):
            (root / f'{run}-{i}').mkdir()
            made.append(realtime_checks.session(root / f'{run}-{i}', cell, modes, 100)[1])
        receipts[run] = (cell, made)
    return root, receipts


def sweep_run(run, cells, results):
    """A sweep run as the sweep writes it: the expanded plan, a selection per observed cell and its attempt."""
    dump(run / 'plan.json', dict(schema='hfinterop.expanded-sweep/1', plan_sha256='d' * 64, cells=cells))
    for cell, result in zip(cells, results):
        if result is None:
            continue
        attempt = f'000000-{cell["cell_id"][:8]}'
        dump(run / 'attempts' / cell['cell_id'] / attempt / 'result.json',
             dict(result, cell_id=cell['cell_id'], attempt_id=attempt, condition=cell))
        if result.get('valid_protocol_observation'):
            dump(run / 'cells' / f'{cell["cell_id"]}.json', dict(cell_id=cell['cell_id'], attempt_id=attempt))


def phy_result(directory, rows):
    made, _ = tool_output()
    for row in rows:
        if (made / 'phy' / row['id']).exists():
            shutil.copytree(made / 'phy' / row['id'], directory / row['id'])


def realtime_result(directory):
    _, receipts = tool_output()
    for run, (cell, made) in receipts.items():
        cells = [dict(cell, replicate=i, cell_id=f'{run}-{i}'.ljust(64, '0')) for i in range(len(made))]
        sweep_run(directory / run / 'run', cells, [dict(r, valid_protocol_observation=True, protocol_outcome='delivery')
                                                   for r in made])


@functools.cache
def keyed_source():
    """A short synthetic keyed source: 1 kHz bursts, 0.3 s on in each 0.5 s, as 48 kHz mono float64."""
    t = np.arange(2 * 48000) / 48000
    path = Path(tempfile.mkdtemp(prefix='modem-report-keyed-')) / 'keyed.f64le'
    path.write_bytes((.1 * np.sin(2 * np.pi * 1000 * t) * (t % .5 < .3)).astype('<f8').tobytes())
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


@functools.cache
def interference_plan():
    snr = dict(model='awgn/1', snr_db=mr.INTERFERENCE_SNR)
    conditions = [snr, dict(snr, interferers=[dict(kind='cw/1', sir_db=mr.SIR, offset_hz=0)]),
                  dict(snr, impulsive=mr.CLASS_A), dict(snr, faults=mr.FAULTS),
                  dict(snr, interferers=[mr.keyed(keyed_source())])]
    return expand(fixture_sweep(channel=dict(conditions=conditions), replicates=5), full=True)['cells']


def interference_result(directory):
    """Every session delivers with noise alone; CW and Class A cost some; one Class A session never ran."""
    cells = interference_plan()
    results, rng = [], np.random.default_rng(3)
    for cell in cells:
        label = mr.interference_label(cell)
        if label.startswith('Class A') and cell['replicate'] == 4:
            results.append(None)
            continue
        lost = cell['replicate'] < next((n for prefix, n in (('co-channel', 2), ('Class A', 1)) if label.startswith(prefix)), 0)
        result = dict(valid_protocol_observation=True, protocol_outcome='arq-timeout' if lost else 'delivery',
                      transfers=[dict(success=not lost, time_to_deliver_samples=None if lost else int(48000 * rng.uniform(9, 16)))])
        if 'audio_faults' in cell:
            seams = {}
            for seam, line in lines(cell['audio_faults']).items():
                for _ in range(40):
                    line.process(np.zeros(48000))
                seams[seam] = line.receipt()
            result['audio_faults'] = dict(cell['audio_faults'], seams=seams)
        results.append(result)
    sweep_run(directory / 'run', cells, results)


@functools.cache
def front_end_plan():
    conditions = [dict(channel, front_end=dict(A=profile, B=profile)) for channel in (dict(model=mr.CLEAN), mr.FADING)
                  for profile in mr.FRONT_ENDS]
    return expand(fixture_sweep(channel=dict(conditions=conditions), replicates=3), full=True)['cells']


def front_end_result(directory, unrun=False):
    """Every clean session delivers; on the fading preset ideal rigs lose none, data-wide one and ssb-narrow two of
    three. unrun leaves the last ssb-narrow fading session without a result."""
    cells = front_end_plan()
    results, rng = [], np.random.default_rng(5)
    for cell in cells:
        profile = (cell.get('front_end') or {}).get('declared', {}).get('A', 'ideal/1')
        fading = cell['channel']['model'] != mr.CLEAN
        if unrun and fading and profile == 'ssb-narrow/1' and cell['replicate'] == 2:
            results.append(None)
            continue
        lost = fading and cell['replicate'] < mr.FRONT_ENDS.index(profile)
        results.append(dict(valid_protocol_observation=True, protocol_outcome='arq-timeout' if lost else 'delivery',
                            transfers=[dict(success=not lost, time_to_deliver_samples=None if lost else
                                            int(48000 * rng.uniform(8, 12) * (1.5 if fading else 1)))]))
    sweep_run(directory / 'run', cells, results)


ACCESS = 'vara:example'
def unstartable(cell, descriptor):
    raise RuntimeError('the adapter would not start')


# The tone-detector stations of channel_access_checks: one that holds its call, one that keys regardless, one that
# reports busy and keys anyway, and an adapter that never starts. The mid-session capture scenario is left unrun.
ACCESS_RUNS = ((dict(detector=True), ['before-call-clear', 'before-call-cw-+10dB', 'mid-session-clear', 'mid-session-cw-+10dB']),
               (dict(), ['before-call-noise-bursts-+10dB']),
               (dict(detector=True, obeys=False), ['before-call-capture-+10dB']),
               (dict(make_endpoint=unstartable), ['mid-session-noise-bursts-+10dB']))


@functools.cache
def access_output():
    """A channel-access run as the real tool writes it, against fixture stations."""
    run = Path(tempfile.mkdtemp(prefix='modem-report-access-')) / 'run'
    body = ca.build([tuple(ACCESS.split(':'))], seed=ACCESS_SEED, directory=run, sirs=(10.,), timing=SHORT,
                    capture=keyed_source()['path'], resolver=lambda protocol, kit: ready())
    dump(run / 'plan.json', body)
    for options, only in ACCESS_RUNS:
        broken = {k: options.pop(k) for k in ('make_endpoint',) if k in options}
        ca.run(run, only=only, report=lambda _: None, **(hooks(**options) | broken))
    return run


def access_result(directory):
    shutil.copytree(access_output(), directory / 'run')


@functools.cache
def steps_output():
    """A contact-steps run as the real tool writes it, against fixture stations, with one loss left unrun."""
    run = Path(tempfile.mkdtemp(prefix='modem-report-steps-')) / 'run'
    body = cs.build([('vara', [NAME, NAME])], seed=STEPS_SEED, timing=STEPS_SHORT, data_bytes=256,
                    resolver=lambda protocol, kits: steps_ready())
    dump(run / 'plan.json', body)
    ids = [c['id'] for c in body['pairs'][0]['scenarios'] if c['id'] != 'lose-any-B3']
    cs.run(run, only=ids, report=lambda _: None, **steps_hooks(per_frame=8))
    return run


def fixture(root):
    """A plan with one section of every kind: complete, empty, failed, incomplete, unreadable, unrun and inapplicable."""
    S, c = mr.section, mr.command
    group = dict(group='interop-vara', group_title='Interoperability sweep, vara at 2300 Hz')

    def sweep(peer):
        return S(f'interop-vara-{peer}', f'Interoperability sweep: {NAME} with {peer}', 'sweep', peers=[peer],
                 commands=[c('sweep', 'run', ok=(0, 1), summary=f'sections/interop-vara-{peer}/run')], **group)
    sections = [
        S('channel-validity', 'Channel validity receipt', 'channel-validate', commands=[c('channel-validate')]),
        S('channel-sounding', 'Channel sounding receipt', 'channel-sound', commands=[c('channel-sound')]),
        S('winlink-vara-speed', 'Winlink, speed', 'winlink', commands=[c('winlink', 'plan'), c('winlink', 'run', ok=(0, 1, 3))]),
        S('winlink-vara-weak', 'Winlink, weak', 'winlink', commands=[c('winlink', 'plan'), c('winlink', 'run', ok=(0, 1, 3))]),
        S('emissions-vara', 'Transmit emissions', 'emissions', commands=[c('emissions', ok=(0, 1))]),
        S('passband-vara', 'Passband, vara', 'passband', commands=[c('sweep', 'run', ok=(0, 1)), c('emissions', ok=(0, 1))],
          settings=list(PASSBAND)),
        *[sweep(peer) for peer in PEERS],
        S('interop-vara-peer-c', 'Interoperability sweep: example with peer-c', 'sweep', applies=False,
          reason=NOT_SET_UP, peers=['peer-c'], **group),
        S('tables-vara', 'Table-level session matrix', 'matrix-v02', peers=PEERS, commands=[c('matrix-v02', ok=(0, 1))]),
        S('contacts', 'Burst contacts', 'contacts', applies=False, reason='ARDOP Burst only'),
        S('fuzz', 'Host interface robustness', 'fuzz', commands=[c('fuzz', 'host', ok=(0, 1, 3))]),
        S('fuzz-empty', 'Host interface robustness, no cases', 'fuzz', commands=[c('fuzz', 'host', ok=(0, 1, 3))]),
        S('interop-collide', 'A sweep whose stations share a source', 'sweep', commands=[c('sweep', 'run', ok=(0, 1))]),
        S('interop-unrun', 'A sweep not yet run', 'sweep', commands=[c('sweep', 'run')]),
        S('realtime-vara', 'Real-time behaviour, vara at 2300 Hz', 'realtime',
          commands=[c('sweep', 'run', ok=(0, 1)), c('sweep', 'run', ok=(0, 1))]),
        S('interference-vara', 'Interference and audio faults, vara at 2300 Hz', 'interference',
          commands=[c('sweep', 'run', ok=(0, 1))], items=[dict(label='co-channel keyed audio', runnable=True, reason=None,
                                                                interferer=mr.keyed(keyed_source()))],
          snr_db=mr.INTERFERENCE_SNR),
        S('front-end-vara', 'Rig front ends, vara at 2300 Hz', 'front-end', commands=[c('sweep', 'run', ok=(0, 1))]),
        S('channel-access-vara', 'Channel access, vara', 'channel-access', commands=[c('channel-access', 'run', ok=(0, 1))],
          items=[dict(label='captured transmission', runnable=True, reason=None)], host_status=None),
        S('channel-access-pactor1', 'Channel access, pactor1', 'channel-access', applies=False,
          reason='its adapter does not run on the staged sample clock'),
        S('contact-steps-vara', 'Contact steps, vara', 'contact-steps', commands=[c('contact-steps', 'run', ok=(0, 1))]),
        S('phy-ber', 'Physical-layer bit error rate, MIL-STD-188-110 serial tone', 'phy-ber', peers=[SERIAL_PEER],
          kit=SERIAL_PEER, commands=[c('--kit', SERIAL_PEER, 'ber', ok=(0, 1)) for _ in requirements(mr.PHY_TABLE)],
          rows=[dict(id=r['id'], runnable=True, reason=None) for r in requirements(mr.PHY_TABLE)]),
    ]
    for s in sections:
        s['estimate_s'] = 5400 * len(s['commands'])
    plan = dict(schema=mr.PLAN_SCHEMA, implementation=dict(name=NAME, protocols=['vara'], host_interface='vara'),
                root_seed=mr.ROOT_SEED, replicates=2, harness=mr.harness(), inputs={}, sections=sections,
                estimate_s=sum(s['estimate_s'] for s in sections))
    plan['plan_sha256'] = mr.digest(plan)
    dump(root / 'plan.json', plan)
    by = {s['id']: s for s in sections}
    d = root / 'sections'
    dump(d / 'channel-validity' / 'validation.json', dict(schema='hfinterop.channel-validation/2', passed=True,
                                                         root_seed_hex='0' * 32, checks=dict(awgn=dict(passed=True), fading=dict(passed=True))))
    ran(root, by['channel-validity'], plan, [0])
    dump(d / 'channel-sounding' / 'sounding.json', dict(passed=True, common_channel=dict(conforms=True), simulators={
        'hfinterop-channel/1': dict(presets={'watterson-good/1': dict(within_tolerance=True, reference='F.1487 3.1')}),
        'ionos-port': dict(skipped='not prepared')}))
    ran(root, by['channel-sounding'], plan, [0])
    winlink_result(d / 'winlink-vara-speed')
    ran(root, by['winlink-vara-speed'], plan, [0, 1])
    (d / 'winlink-vara-weak').mkdir(parents=True)
    (d / 'winlink-vara-weak' / 'command-0.log').write_text('example: setup receipt absent\n')
    ran(root, by['winlink-vara-weak'], plan, [2])
    emissions_result(d / 'emissions-vara')
    ran(root, by['emissions-vara'], plan, [0])
    passband_result(d / 'passband-vara')
    ran(root, by['passband-vara'], plan, [0, 1])
    sweep_result(d / 'interop-vara-example', [(NAME, NAME)])
    ran(root, by['interop-vara-example'], plan, [0])
    sweep_result(d / 'interop-vara-peer-a', [(NAME, 'peer-a'), ('peer-a', 'peer-a')],
                 failed={(NAME, 'peer-a', 'A'): 2, ('peer-a', 'peer-a', 'B'): 1})
    ran(root, by['interop-vara-peer-a'], plan, [1])
    sweep_result(d / 'interop-vara-peer-b', [(NAME, 'peer-b'), ('peer-b', 'peer-b')], unexercised={(NAME, 'peer-b', 'A'): 3},
                 unrun=[(NAME, 'peer-b', 'B')])
    ran(root, by['interop-vara-peer-b'], plan, [1], unrun=4)
    sweep_result(d / 'interop-collide', [(NAME, 'peer-a')], receipts={**RECEIPTS, 'peer-a': RECEIPTS[NAME]})
    ran(root, by['interop-collide'], plan, [0])
    for peer in PEERS:
        a, b = sorted((NAME, peer))
        dump(d / 'tables-vara' / f'{a}--{b}' / 'result.json', dict(complete_matrix_pass=peer == NAME, cells=[
            dict(a=a, b=b, caller=caller, status='fail' if peer == 'peer-b' and i == 0 else 'pass')
            for caller in ('a', 'b') for i in range(3)]))
    ran(root, by['tables-vara'], plan, [1])
    fuzz_result(d / 'fuzz', [dict(id=f'vara-{i:04d}-oversize-line', family='oversize-line', note='4096 bytes',
                                  outcome=('accepted', 'refused', 'closed')[i % 3], conforms=(None, True, False)[i % 3])
                             for i in range(9)])
    ran(root, by['fuzz'], plan, [1])
    fuzz_result(d / 'fuzz-empty', [])
    ran(root, by['fuzz-empty'], plan, [0])
    realtime_result(d / 'realtime-vara')
    ran(root, by['realtime-vara'], plan, [0, 0])
    interference_result(d / 'interference-vara')
    ran(root, by['interference-vara'], plan, [1])
    front_end_result(d / 'front-end-vara')
    ran(root, by['front-end-vara'], plan, [0])
    access_result(d / 'channel-access-vara')
    ran(root, by['channel-access-vara'], plan, [1])
    shutil.copytree(steps_output(), d / 'contact-steps-vara' / 'run')
    ran(root, by['contact-steps-vara'], plan, [0])
    phy_result(d / 'phy-ber', by['phy-ber']['rows'])
    ran(root, by['phy-ber'], plan, [0] + [1] * 10)
    return root


def test_peer_free_plan_applicability(tmp_path, monkeypatch):
    bench(monkeypatch)

    def applies(station):
        plan = mr.make_plan(station, tmp_path / station, replicates=1)
        return {s['id']: s['applies'] for s in plan['sections']}, {s['id']: s for s in plan['sections']}
    vara, sections = applies('kestrel')
    assert all(vara[k] for k in ('channel-validity', 'winlink-vara-speed', 'winlink-vara-weak', 'emissions-vara',
                                 'interop-vara-kestrel', 'interop-vara-opennms', 'tables-vara', 'fuzz'))
    assert vara['contacts'] is False and vara['serial'] is False and vara['ale'] is False
    settings = sections['passband-vara']['settings']
    assert vara['passband-vara'] and [(c['mode'], c['claim'], c['runnable']) for c in settings] == [
        ('500 Hz', None, True), ('2300 Hz', None, True), ('2750 Hz', None, False)]
    assert not any(a.startswith('--passband') for a in sections['passband-vara']['commands'][1]['argv'])
    realtime, interference = sections['realtime-vara'], sections['interference-vara']
    assert 'workers' not in realtime and len(realtime['commands']) == 2 and realtime['estimate_s'] == 6 * (90 + 10)
    paced = json.loads((tmp_path / 'kestrel/sections/realtime-vara/paced/plan.json').read_text())['specification']
    assert paced['realtime'] == dict(mr.REALTIME, paced=True) and paced['pairs'] == [['kestrel', 'kestrel']]
    assert paced['root_seed_hex'] != json.loads(
        (tmp_path / 'kestrel/sections/realtime-vara/unpaced/plan.json').read_text())['specification']['root_seed_hex']
    swept = json.loads((tmp_path / 'kestrel/sections/interference-vara/plan.json').read_text())['specification']
    assert [sorted(c) for c in swept['channel']['conditions']] == [
        ['model', 'snr_db'], ['interferers', 'model', 'snr_db'], ['impulsive', 'model', 'snr_db'], ['faults', 'model', 'snr_db']]
    # No source declared: the keyed condition is not planned and reads not testable.
    assert interference['items'] == [dict(label='co-channel keyed audio', runnable=False, reason=mr.NO_SOURCE)]
    assert json.loads((tmp_path / 'kestrel/plan.json').read_text())['interferer_source'] is None
    assert interference['estimate_s'] == 20 * (90 + 10) and 'MIL-STD-188-110' in sections['phy-ber']['reason']
    assert sections['passband-vara']['estimate_s'] == 2 * (90 + 10 + 60)
    access = sections['channel-access-vara']
    assert access['commands'][0]['argv'] == ['channel-access', 'run', 'sections/channel-access-vara/run']
    assert access['items'] == [dict(label='captured transmission', runnable=False, reason=mr.NO_SOURCE)]
    planned = json.loads((tmp_path / 'kestrel/sections/channel-access-vara/run/plan.json').read_text())
    assert ca.check(planned)['root_seed'] == mr.seed('channel-access-vara') and planned['kinds'] == ['cw', 'noise-bursts']
    noise = planned['sources']['noise-bursts']
    assert noise['path'] == 'sections/channel-access-vara/run/sources/noise-bursts.f64le'
    assert planned['source_receipt'] == 'sections/channel-access-vara/run/sources/sources.json'
    monkeypatch.chdir(tmp_path / 'kestrel')
    value, [pcm] = ca.load_source(planned, dict(kind='keyed-audio/1', source='noise-bursts'))
    assert ca.source_sha256(pcm) == value['source_sha256'] == ca.source_receipt(planned)['noise-bursts']['sha256']
    [entry] = planned['stations']
    assert entry['station'] == 'vara:kestrel' and entry['host_status'] is None and len(entry['scenarios']) == 14
    # Seven scenarios of each placement at its longest simulated time, a second of warm-up and 10 s cleanup.
    assert access['estimate_s'] == 7 * (1 + 95 + 10) + 7 * (1 + 212 + 10)
    inputs = json.loads((tmp_path / 'kestrel/plan.json').read_text())['inputs']
    assert {'sections/channel-access-vara/run/plan.json', 'sections/channel-access-vara/run/sources/noise-bursts.f64le'} <= set(inputs)
    front = sections['front-end-vara']
    swept = json.loads((tmp_path / 'kestrel/sections/front-end-vara/plan.json').read_text())['specification']
    assert [(c['model'], c.get('snr_db'), c['front_end']) for c in swept['channel']['conditions']] == [
        (model, snr, dict(A=p, B=p)) for model, snr in ((mr.CLEAN, None), ('watterson-moderate/1', 20)) for p in mr.FRONT_ENDS]
    assert swept['replicates'] == 3 and swept['callers'] == ['A'] and front['estimate_s'] == 18 * (90 + 10)
    swept = json.loads((tmp_path / 'kestrel/sections/interop-vara-opennms/plan.json').read_text())
    assert swept['specification']['pairs'] == [['kestrel', 'opennms'], ['opennms', 'opennms']]
    assert sections['interop-vara-opennms']['group'] == sections['interop-vara-kestrel']['group'] == 'interop-vara'
    assert sections['interop-vara-opennms']['commands'][0]['summary'] == 'sections/interop-vara-opennms/run'
    steps = sections['contact-steps-vara']
    assert steps['commands'][0]['argv'] == ['contact-steps', 'run', 'sections/contact-steps-vara/run']
    planned = cs.check(json.loads((tmp_path / 'kestrel/sections/contact-steps-vara/run/plan.json').read_text()))
    [entry] = planned['pairs']
    assert planned['root_seed'] == mr.seed('contact-steps-vara') and entry['pair'] == 'vara:kestrel/kestrel'
    [host] = [c for c in entry['scenarios'] if c['id'] == 'speed-host-B']
    assert host['reason'] == 'kestrel: its adapter takes only CONNECT, SEND, DISCONNECT and ABORT'
    t = planned['timing']
    assert steps['estimate_s'] == 9 * (1 + t['link_s'] + 2 * t['transfer_s'] + t['idle_cap_s'] + t['close_s']
                                       + t['after_close_s'] + 10)
    assert 'sections/contact-steps-vara/run/plan.json' in inputs
    xara, sections = applies('xara')
    assert xara['fuzz'] is False and 'host server' in sections['fuzz']['reason']
    burst, sections = applies('besra-burst')
    assert burst['contacts'] and burst['tables-vara'] is False and burst['fuzz']
    assert burst['channel-access-ardop-burst'] and burst['front-end-ardop-burst']
    assert set(sections['contacts']['peers']) == set(mr.families()['ardop-burst']) - {'besra-burst'}
    off, sections = applies(OFF_CLOCK[1])
    assert sections['channel-access-offclock']['reason'] == 'its adapter does not run on the staged sample clock'
    assert not (tmp_path / OFF_CLOCK[1] / 'sections/channel-access-offclock').exists()
    assert sections['front-end-offclock']['reason'] == sections['realtime-offclock']['reason'] == STAGED
    signum, sections = applies('signum')
    assert signum['fuzz-pactor1'] and signum['fuzz-pactor3'] and signum['winlink-gqtor-speed']
    assert signum['interop-gqtor'] is False and signum['interop-pactor1-shrike']
    assert signum['realtime-gqtor'] is False and signum['realtime-pactor1'] and signum['interference-pactor3']
    assert signum['channel-access-pactor1'] and sections['channel-access-pactor1']['host_status'] is None
    assert signum['front-end-gqtor'] is False and signum['front-end-pactor2']
    single, sections = applies('mercury')
    assert not any(single.values()) and sections['winlink-mercury']['reason'] == UNREADY['mercury']
    assert sections['realtime-mercury']['reason'] == sections['interference-mercury']['reason'] == UNREADY['mercury']
    assert sections['passband-mercury']['reason'] == UNREADY['mercury']
    assert sections['front-end-mercury']['reason'] == sections['channel-access-mercury']['reason'] == UNREADY['mercury']
    assert sections['contact-steps-mercury']['reason'] == f'mercury: {UNREADY["mercury"]}'
    serial, sections = applies('willt125')
    assert serial['serial'] and sections['serial']['peers'] == ['bateleur'] and sections['serial']['estimate_s'] > 0
    phy = sections['phy-ber']
    assert serial['phy-ber'] and phy['kit'] == 'willt125' and len(phy['commands']) == 11
    assert all(r['runnable'] and r['reason'] is None for r in phy['rows'])
    argv = phy['commands'][0]['argv']
    assert argv[:7] == ['--kit', 'willt125', 'ber', '--out', 'sections/phy-ber/4800-fixed', '--requirement', '4800-fixed']
    assert argv[7] == '--first-seed' and argv[8] == str(int(mr.seed('sections/phy-ber/4800-fixed', 24), 16))
    # Each row's planned bits at its bit rate, over four pairs.
    planned = (2995 / 4800 + 960000 / 4800 + 4 * 1152000 / 2400 + 576000 / 1200
               + sum(299572 / rate for rate in (600, 300, 150, 75)))
    assert phy['estimate_s'] == round(4 * planned)
    assert serial['realtime'] is False and serial['interference'] is False and vara['phy-ber'] is False
    assert serial['front-end'] is False and serial['channel-access'] is False and serial['contact-steps'] is False
    assert applies('linuxale')[0]['ale']
    declared = mr.make_plan('kestrel', tmp_path / 'declared', replicates=1,
                            claims={None: dict(width_hz=2400.), '500 Hz': dict(low_hz=1250., high_hz=1750.)})
    [passband] = [s for s in declared['sections'] if s['id'] == 'passband-vara']
    argv = passband['commands'][1]['argv']
    # Declarations go only to settings the sweep can run; 2750 Hz keeps its claim and reads not testable.
    assert argv[3:7] == ['--passband', '500 Hz=1250:1750', '--passband-width', '2300 Hz=2400'] and argv[7] == '--out'
    assert passband['settings'][2]['claim'] == dict(width_hz=2400.) and not passband['settings'][2]['runnable']
    assert declared['declared'] == [dict(label=None, width_hz=2400.), dict(label='500 Hz', low_hz=1250., high_hz=1750.)]
    with pytest.raises(ValueError, match='names no bandwidth setting'):
        mr.make_plan('kestrel', tmp_path / 'typo', claims={'2400 Hz': dict(width_hz=2400.)})
    assert not (tmp_path / 'typo').exists()
    for name in ('nonesuch', 'vara-by-ear'):
        with pytest.raises(ValueError, match='unknown implementation'):
            mr.make_plan(name, tmp_path / name)


def test_peer_free_plan_keyed_source_is_the_operators(tmp_path, monkeypatch):
    bench(monkeypatch)
    source = tmp_path / 'keyed.f64le'
    source.write_bytes(Path(keyed_source()['path']).read_bytes())
    plan = mr.make_plan('kestrel', tmp_path / 'r', replicates=1, interferer_source=source)
    declared = dict(path=str(source.resolve()), sha256=keyed_source()['sha256'])
    assert plan['interferer_source'] == declared
    [section] = [s for s in plan['sections'] if s['id'] == 'interference-vara']
    assert section['items'] == [dict(label='co-channel keyed audio', runnable=True, reason=None, interferer=mr.keyed(declared))]
    swept = json.loads((tmp_path / 'r/sections/interference-vara/plan.json').read_text())['specification']
    cw, keyed = (c['interferers'][0] for c in swept['channel']['conditions'] if 'interferers' in c)
    assert keyed['source'] == declared['path'] and keyed['source_sha256'] == declared['sha256']
    assert keyed['sir_db'] == cw['sir_db'] == mr.SIR and keyed['offset_hz'] == cw['offset_hz']
    assert section['estimate_s'] == 25 * (90 + 10)
    # The same file is channel-access's capture.
    [access] = [s for s in plan['sections'] if s['id'] == 'channel-access-vara']
    assert access['items'] == [dict(label='captured transmission', runnable=True, reason=None)]
    planned = json.loads((tmp_path / 'r/sections/channel-access-vara/run/plan.json').read_text())
    assert planned['sources']['capture']['path'] == declared['path'] and len(planned['stations'][0]['scenarios']) == 20
    assert planned['sources']['capture']['file_sha256'] == declared['sha256']
    mr.load_plan(tmp_path / 'r')
    source.write_bytes(source.read_bytes()[:-8])
    with pytest.raises(ValueError, match='interferer source .* changed since planning'):
        mr.load_plan(tmp_path / 'r')
    with pytest.raises(ValueError, match='is not a file'):
        mr.make_plan('kestrel', tmp_path / 'gone', interferer_source=tmp_path / 'nonesuch.f64le')


def test_peer_free_plan_keeps_channel_access_when_the_tool_refuses_the_capture(tmp_path, monkeypatch):
    bench(monkeypatch)
    source = tmp_path / 'high.f64le'
    source.write_bytes((.1 * np.sin(2 * np.pi * 20000 * np.arange(48000) / 48000)).astype('<f8').tobytes())
    plan = mr.make_plan('kestrel', tmp_path / 'r', replicates=1, interferer_source=source)
    [access] = [s for s in plan['sections'] if s['id'] == 'channel-access-vara']
    [item] = access['items']
    assert access['applies'] and not item['runnable'] and 'passband' in item['reason']
    planned = json.loads((tmp_path / 'r/sections/channel-access-vara/run/plan.json').read_text())
    assert 'capture' not in planned['sources'] and len(planned['stations'][0]['scenarios']) == 14


def test_peer_free_plan_lets_errors_other_than_the_capture_refusal_through(tmp_path, monkeypatch):
    bench(monkeypatch)
    source = tmp_path / 'keyed.f64le'
    source.write_bytes(Path(keyed_source()['path']).read_bytes())
    build = ca.build

    def failing(stations, *, capture=None, **kw):
        if capture is not None:
            raise ValueError('the plan could not be written')
        return build(stations, capture=capture, **kw)
    monkeypatch.setattr(ca, 'build', failing)
    plan = mr.make_plan('kestrel', tmp_path / 'r', replicates=1, interferer_source=source)
    [access] = [s for s in plan['sections'] if s['id'] == 'channel-access-vara']
    assert not access['applies'] and access['reason'] == 'the plan could not be written' and 'items' not in access


def test_peer_free_plan_hash_and_resume_refusal(tmp_path, monkeypatch):
    bench(monkeypatch)
    plan = mr.make_plan('xara', tmp_path / 'r', replicates=1)
    again = mr.make_plan('xara', tmp_path / 'r2', replicates=1)
    assert plan['plan_sha256'] == again['plan_sha256']
    calls = []

    def call(argv, directory, log):
        assert Path(mr.entry(argv)[0]).name == 'cli.py' and Path(mr.entry(argv)[0]).is_file()
        calls.append(argv)
        if argv[0] == 'sweep':
            out = directory / argv[argv.index('--out') + 1]
            out.mkdir(parents=True, exist_ok=True)
            n = len(list(out.glob('summary-*.json')))
            dump(out / f'summary-{n:06d}.json', dict(not_run=0 if n else 5))
            return 1, False
        return (2 if argv[:2] == ['winlink', 'run'] else 0), False
    monkeypatch.setattr(mr, 'call', call)
    assert mr.run(tmp_path / 'r') == 1
    first = len(calls)
    assert ['winlink', 'integration'] not in [c[:2] for c in calls]
    sweep = next(s for s in plan['sections'] if s['id'] == 'interop-vara-xara')
    assert mr.status(tmp_path / 'r', plan, sweep) == ('incomplete', '5 cells not yet run; run again to resume')
    calls.clear()
    assert mr.run(tmp_path / 'r') == 1
    # Finished commands are not repeated; a failed one runs again and an unfinished sweep resumes, then its
    # section goes on: the passband to its measurement, real-time behaviour to its paced sweep.
    assert {tuple(c[:2]) for c in calls} == {('winlink', 'run'), ('sweep', 'resume'), ('emissions', '--sweep-run'),
                                             ('sweep', 'run')}
    assert len(calls) < first
    assert mr.status(tmp_path / 'r', plan, sweep)[0] == 'complete'
    calls.clear()
    mr.run(tmp_path / 'r')
    # The paced sweep left cells on its first run and resumes once more.
    assert {tuple(c[:2]) for c in calls} == {('winlink', 'run'), ('sweep', 'resume')}
    calls.clear()
    mr.run(tmp_path / 'r')
    assert all(c[:2] == ['winlink', 'run'] for c in calls)
    assert Path(mr.entry(['--kit', 'ardop', 'contacts-table', 'x'])[0]).as_posix().endswith('ardop/cli.py')
    text = (tmp_path / 'r/plan.json').read_text()
    (tmp_path / 'r/plan.json').write_text(text.replace('"replicates": 1', '"replicates": 2'))
    with pytest.raises(ValueError, match='plan.json changed'):
        mr.run(tmp_path / 'r')
    (tmp_path / 'r2/run.json').write_text(json.dumps(dict(plan_sha256='0' * 64)))
    with pytest.raises(ValueError, match='another plan'):
        mr.run(tmp_path / 'r2')
    swept = tmp_path / 'r2/sections/interop-vara-xara/plan.json'
    swept.write_text(swept.read_text() + ' ')
    with pytest.raises(ValueError, match='changed since planning'):
        mr.load_plan(tmp_path / 'r2')
    with pytest.raises(ValueError, match='exists'):
        mr.make_plan('xara', tmp_path / 'r2')


def test_peer_free_render_every_section(tmp_path):
    report = mr.render(fixture(tmp_path))
    sections = {s['id']: s for s in report['sections']}
    assert {k: s['status'] for k, s in sections.items()} == {
        'channel-validity': 'complete', 'channel-sounding': 'complete', 'winlink-vara-speed': 'complete',
        'winlink-vara-weak': 'failed', 'emissions-vara': 'complete', 'passband-vara': 'complete', 'interop-vara-example': 'complete',
        'interop-vara-peer-a': 'complete', 'interop-vara-peer-b': 'incomplete', 'interop-vara-peer-c': 'inapplicable',
        'tables-vara': 'complete', 'contacts': 'inapplicable', 'fuzz': 'complete', 'fuzz-empty': 'complete',
        'interop-collide': 'unreadable', 'interop-unrun': 'not run', 'realtime-vara': 'complete',
        'interference-vara': 'incomplete', 'front-end-vara': 'complete', 'channel-access-vara': 'incomplete',
        'channel-access-pactor1': 'inapplicable', 'contact-steps-vara': 'incomplete', 'phy-ber': 'incomplete'}
    assert 'setup receipt absent' in sections['winlink-vara-weak']['reason']
    assert sections['interop-collide']['reason'] == 'example and peer-a report the same source identity'
    assert sections['interop-vara-peer-b']['reason'] == '4 cells not yet run; run again to resume'
    winlink = sections['winlink-vara-speed']['conformance']
    assert [r['state'] for r in winlink[:4]] == ['did not pass', 'passed', 'did not pass', 'did not pass']
    assert {r['clause'] for r in winlink} >= {'A3', '4'}
    assert any(r['state'] == 'not testable' and r['requirement'].startswith('busy') for r in winlink)
    emissions = sections['emissions-vara']['conformance']
    assert [r['state'] for r in emissions] == ['passed', 'not testable', 'passed']
    assert emissions[0]['standard'] == SM1541 and emissions[0]['clause'] == 'Annex 9 Figure 41'
    assert emissions[1]['clause'] == 'Annex 12 Table 38' and 'not testable' in emissions[1]['detail']
    [mask] = sections['emissions-vara']['charts']
    steps = [p['x'] for p in mask['limits'][0]['points']]
    assert mask['y']['label'] == 'level (dB relative to PEP)' and len(steps) > len(set(steps))
    fuzz = sections['fuzz']['conformance']
    assert [r['state'] for r in fuzz] == ['passed', 'did not pass'] * 3 and fuzz[0]['clause'] == 'section 4.1'
    assert sections['fuzz-empty']['conformance'] == [] == sections['fuzz-empty']['charts']
    assert sections['fuzz-empty']['notes'] == ['The run recorded no cases.']
    interop = {g['group']: g for g in report['interop']}
    cells = {(d['peer'], d['col']): (d['value'], d.get('text')) for d in interop['interop-vara']['differences']}
    assert cells == {('peer-a', mr.NAMED): (2, None), ('peer-a', mr.PEER): (None, 'self-pair failed'),
                     ('peer-b', mr.NAMED): (0, None), ('peer-b', mr.PEER): (None, 'not run')}
    assert any('3 unexercised' in d['note'] for d in interop['interop-vara']['differences'])
    selves = {(d['station'], d['col']): d['value'] for d in interop['interop-vara']['selfpairs']}
    assert selves == {(s, f'caller {c}'): int(s == 'peer-a' and c == 'B') for s in PEERS for c in 'AB'}
    tables = {(d['peer'], d['col']): d['value'] for d in interop['tables-vara']['differences']}
    assert tables == {('peer-a', mr.NAMED): 0, ('peer-a', mr.PEER): 0, ('peer-b', mr.NAMED): 1, ('peer-b', mr.PEER): 1}
    assert {d['col'] for d in interop['tables-vara']['selfpairs']} == {'caller A', 'caller B'}
    assert report['counts']['differences'] == 2 + 2
    kinds = [c['kind'] for c in sections['interop-vara-example']['charts']]
    assert kinds.count('lines') == 4 and kinds[-1] == 'spread'
    completion = sections['interop-vara-example']['charts'][0]
    assert completion['series'][0]['points'][0]['lo'] is not None and completion['series'][0]['points'][0]['x'] == 0
    assert completion['title'] == 'Completion, caller A'
    assert set(report['peers']) == set(PEERS) and report['peers']['peer-b']['version'] == '2.0.0'
    assert report['counts']['conformance']['did not pass'] == 3 + 3 + 1 + 1 + 1
    within, edges, never = sections['passband-vara']['conformance']
    assert {within['standard'], edges['standard'], never['standard']} == {mr.DECLARED}
    assert {within['clause'], edges['clause'], never['clause']} == {'declared by the operator'}
    assert (within['state'], within['detail']) == ('passed', 'within; 0 of 6 bursts not within')
    assert edges['state'] == 'did not pass' and edges['detail'].startswith('outside by 15 Hz on the lower edge;')
    assert (never['state'], never['detail']) == ('not testable', 'the sweep cannot run this setting')
    assert never['requirement'] == '3000 Hz: 99% occupied width at most 3000 Hz'
    [(_, head, table)] = sections['passband-vara']['tables']
    undeclared = table[1]
    assert undeclared[:4] == ['2300 Hz', '-', '-', '-'] and undeclared[6] == 2390.
    assert undeclared[-1] == 'measured, nothing declared' and undeclared[-2] == '6, 1 short'
    assert table[0][3] == 'declared width about the measured centroid' and head[10] == '% power below the band judged'
    charts = sections['passband-vara']['charts']
    assert [c['title'] for c in charts] == ['500 Hz', '2300 Hz', '2750 Hz'] and charts[1]['regions'] == []
    assert charts[0]['regions'][0] == dict(name='declared width about the measured centroid', lo=1680., hi=2180.)
    assert charts[2]['regions'][0]['name'] == 'declared passband'
    assert sections['passband-vara']['status'] == 'complete'


def test_peer_free_render_refuses_an_unknown_tool(tmp_path):
    # A plan naming a tool with no reader is a broken plan, not an unreadable result.
    s = mr.section('mystery', 'A section with no reader', 'nonesuch', commands=[mr.command('nonesuch')])
    plan = dict(schema=mr.PLAN_SCHEMA, implementation=dict(name=NAME, protocols=[], host_interface=None),
                root_seed=mr.ROOT_SEED, replicates=1, harness=mr.harness(), inputs={}, sections=[s], estimate_s=0)
    plan['plan_sha256'] = mr.digest(plan)
    dump(tmp_path / 'plan.json', plan)
    ran(tmp_path, s, plan, [0])
    with pytest.raises(KeyError):
        mr.render(tmp_path)


def test_peer_free_chart_domain_holds_marks_and_regions():
    import modem_report_html as html
    spec = dict(kind='lines', small=True, title='t', x=dict(label='Hz'), y=dict(label='dB', min=-100, max=0),
                series=[dict(name='level', slot=0, points=[dict(x=x, y=-10.) for x in range(0, 4000, 100)])],
                regions=[dict(name='declared', lo=3500, hi=4800)], marks=[dict(name='99% upper', x=4600)])
    picture, _, _ = html.lines(spec)
    right = 440 - 24
    marks = [float(x) for x in re.findall(r'<line class="limit" x1="([\d.]+)"', picture)]
    [(x, width)] = [(float(a), float(b)) for a, b in re.findall(r'<rect class="region" x="([\d.-]+)" y="\d+" width="([\d.-]+)"', picture)]
    assert marks and max(marks) <= right and x + width <= right + .1


def test_peer_free_html_self_contained(tmp_path):
    root = fixture(tmp_path)
    mr.render(root)
    html = (root / 'report.html').read_text()
    assert html.startswith('<!DOCTYPE html>')
    assert not re.search(r'https?://|<link\b|<img\b|<iframe\b|\bsrc=|@import|url\(', html)
    assert not re.search(r'\bhref="(?!#)', html)
    figures = re.findall(r'<figure>.*?</figure>', html, re.S)
    charts = [f for f in figures if '<svg' in f]
    assert len(charts) == html.count('<svg') >= 14
    for figure in charts:
        assert re.search(r'<details><summary>Table</summary><table>', figure)
        ET.fromstring(re.search(r'<svg.*?</svg>', figure, re.S).group(0))
    assert 'verdicts passed' in html and 'Failures with itself' in html and '10th percentile of sessions' in html
    for word in ('stock', 'baseline', 'reference implementation', 'subject', 'master', 'slave', 'grade', 'score:'):
        assert word not in html.lower().replace('scoring sha256', '')


def test_peer_free_report_json_schema(tmp_path):
    root = fixture(tmp_path)
    mr.render(root)
    report = json.loads((root / 'report.json').read_text())
    assert report['schema'] == 'hfinterop.modem-report/1'
    assert set(report) == {'schema', 'implementation', 'plan_sha256', 'plan_harness', 'render_harness', 'root_seed',
                           'counts', 'peers', 'sections', 'interop'}
    assert set(report['counts']['conformance']) == set(mr.STATES)
    for s in report['sections']:
        assert set(s) >= {'id', 'title', 'tool', 'group', 'status', 'reason', 'conformance', 'differences', 'charts',
                          'tables', 'receipts', 'notes', 'facts', 'peers'}
        for row in s['conformance']:
            assert set(row) == {'standard', 'clause', 'requirement', 'state', 'detail'}
            assert row['state'] in mr.STATES
        for chart in s['charts']:
            assert chart['kind'] in ('lines', 'bars', 'matrix', 'spread', 'timeline') and chart['title']
    for g in report['interop']:
        for d in g['differences']:
            assert d['col'] in (mr.NAMED, mr.PEER) and (isinstance(d['value'], int) or d['text'])


def test_peer_free_render_contacts(tmp_path):
    name = 'example'
    s = mr.section('contacts', 'Burst contacts', 'contacts', peers=['peer-a'],
                   commands=[mr.command('--kit', 'ardop', 'contacts-table')])
    plan = dict(schema=mr.PLAN_SCHEMA, implementation=dict(name=name, protocols=['ardop-burst'], host_interface='ardop'),
                root_seed=mr.ROOT_SEED, replicates=1, harness=mr.harness(), inputs={}, sections=[s], estimate_s=0)
    plan['plan_sha256'] = mr.digest(plan)
    dump(tmp_path / 'plan.json', plan)
    # Cross entries as ardop.contacts.pairs names them, caller>callee.
    cross = (((name, 'peer-a', 'A'), 'same'), ((name, 'peer-a', 'B'), 'differs'),
             (('peer-a', name, 'A'), 'same'), (('peer-a', name, 'B'), 'unscored'))
    comparisons = [dict(kind='contact', pair=f'{(a, b)[caller == "B"]}>{(b, a)[caller == "B"]}', caller=caller,
                        against=dict(A=dict(kit=a, verdict=verdict), B=dict(kit=b, verdict='same')))
                   for (a, b, caller), verdict in cross]
    entries = [dict(kind='contact', air=dict(A=[dict(silence_s=.2 + i / 10)], B=[dict(silence_s=.4)])) for i in range(4)]
    dump(tmp_path / 'sections/contacts/peer-a/out/merged.json', dict(entries=entries, comparisons=comparisons))
    ran(tmp_path, s, plan, [0])
    report = mr.render(tmp_path)
    [section] = report['sections']
    got = {d['col']: d['value'] for d in report['interop'][0]['differences']}
    assert got == {mr.NAMED: 0, mr.PEER: 1} and section['charts'][0]['kind'] == 'spread'


def test_peer_free_render_phy_ber(tmp_path):
    report = mr.render(fixture(tmp_path))
    [phy] = [s for s in report['sections'] if s['id'] == 'phy-ber']
    rows = {r['requirement'].split(':')[0]: r for r in phy['conformance']}
    assert len(rows) == 11 and {r['standard'] for r in rows.values()} == {'MIL-STD-188-110C w/Change 1'}
    assert {r['clause'] for r in rows.values()} == {requirement(mr.PHY_TABLE, '4800-fixed')['clause']}
    assert rows['4800-fixed']['state'] == 'passed' and rows['4800-fixed']['detail'].startswith('0 errors in 3,040 bits')
    assert rows['2400-fixed']['state'] == 'inconclusive' and rows['2400-fixed']['detail'].endswith('fewer bits than the design needs')
    assert rows['2400-2ms-1hz']['state'] == 'inconclusive' and rows['2400-2ms-1hz']['detail'].startswith('no trial acquired')
    assert rows['1200-2ms-1hz']['state'] == 'did not pass'
    assert (rows['600-2ms-1hz']['state'], rows['600-2ms-1hz']['detail']) == ('not testable', 'the run wrote no result')
    assert all(rows[i]['state'] == 'inconclusive' for i in ('4800-2ms-0.5hz', '2400-2ms-5hz', '75-5ms-5hz'))
    assert rows['4800-fixed']['requirement'] == '4800-fixed: 4800 bit/s, 1 fixed path, SNR 17 dB in 3 kHz; coded BER at most 1e-03'
    assert (rows['300-5ms-5hz']['state'], rows['300-5ms-5hz']['detail']) == ('not testable', 'the run holds no self-pair')
    assert phy['reason'] == 'not measured: 600-2ms-1hz: no result; 300-5ms-5hz: no self-pair'
    charts = {c['title']: c for c in phy['charts']}
    assert set(charts) == {'4800N', '2400L', '1200L', '300L', '150L', '75L'} and all(c['y']['log'] for c in charts.values())
    assert 'one-sided 95%' in charts['4800N']['caption'] and charts['4800N']['band'][1] == 'clustered one-sided 95% upper'
    # Two 2400 bit/s rows share 30 dB on different channels: each row has its own column and requirement.
    two = charts['2400L']
    assert [t['text'] for t in two['x']['ticks']] == [
        '2400-fixed, 10 dB, awgn/1', '2400-2ms-1hz, 18 dB, watterson-poor-midlat/1',
        '2400-2ms-5hz, 30 dB, watterson-2ms-5hz/1', '2400-5ms-1hz, 30 dB, watterson-5ms-1hz/1']
    assert two['limits'][0]['points'] == [dict(x=0, y=1e-5), dict(x=1, y=1e-5), dict(x=2, y=1e-3), dict(x=3, y=1e-5)]
    # The 18 dB row never acquired at the named implementation, so its own points skip that column.
    assert [(s['name'], [p['x'] for p in s['points']]) for s in two['series']] == [
        ('example with itself', [0, 2, 3]), ('example to peer-b', [0, 1, 2, 3]),
        ('peer-b to example', [0, 2, 3]), ('peer-b with itself', [0, 1, 2, 3])]
    import modem_report_html as html
    picture, _, view = html.lines(two)
    for text in ('2400-2ms-5hz, 30 dB, watterson-2ms-5hz/1', '2400-5ms-1hz, 30 dB, watterson-5ms-1hz/1'):
        assert f'table row, in order of SNR {text}' in picture and f'<td>{text}</td>' in view
    assert [(s['name'], s['slot']) for s in charts['300L']['series']] == [('example to peer-b', 1), ('peer-b to example', 2)]
    [(_, head, table)] = phy['tables']
    assert len(table) == 9 * 4 + 2 + 1 and head[-2:] == ['verdict', 'reason']
    assert head[9:11] == ['clustered one-sided 95% lower', 'clustered one-sided 95% upper']
    not_acquired = next(t for t in table if t[:2] == ['2400-2ms-1hz', 'example with itself'])
    assert not_acquired[11:14] == [0, 10, 0]
    # A zero-error pass draws its bar to the one-sided upper bound the verdict used, within the requirement.
    passed = next(t for t in table if t[:2] == ['4800-fixed', 'example with itself'])
    [point] = charts['4800N']['series'][0]['points'][:1]
    assert passed[7] == 0 and point['hi'] == passed[10] <= 1e-3 and point['lo'] == passed[9] == 0


@pytest.mark.skipif(sys.platform == 'win32', reason='process tree sampling supports Linux and macOS')
def test_peer_free_render_realtime_and_interference(tmp_path):
    report = mr.render(fixture(tmp_path))
    sections = {s['id']: s for s in report['sections']}
    rt = sections['realtime-vara']
    assert rt['conformance'] == [] and any('not repeatable' in n and 'wall clock' in n for n in rt['notes'])
    usage, timing = (t[2] for t in rt['tables'])
    assert len(usage) == len(timing) == 8 and {r[0] for r in usage} == {'unpaced', 'paced'}
    unpaced = [r for r in usage if r[0] == 'unpaced' and r[2].startswith('endpoint A')]
    assert all(r[3] > .1 and r[4] > 0 and r[6] >= r[5] for r in unpaced)
    paced = [r for r in timing if r[0] == 'paced' and r[2].startswith('endpoint A')]
    assert all(r[7] >= 1 and r[9] >= 1 for r in paced) and all(r[7] is None for r in timing if r[0] == 'unpaced')
    titles = [c['title'] for c in rt['charts']]
    assert titles == ['CPU seconds per audio second', 'Block service time over block duration',
                      'Paced sessions: missed deadlines and capture overruns']
    bars = {b['label']: b['value'] for b in rt['charts'][2]['bars']}
    assert bars['endpoint A (calls): capture overruns'] >= 2 and 'bench fell behind' in bars
    rf = sections['interference-vara']
    assert rf['conformance'] == [] and rf['reason'].startswith('not measured: Class A noise')
    [(_, head, rows), (_, _, faults)] = rf['tables']
    got = {r[0]: r for r in rows}
    assert list(got) == ['noise only', 'co-channel CW at SIR 10 dB', 'co-channel keyed audio at SIR 10 dB',
                         'Class A noise, A 0.1, gamma 0.1, 10 ms', 'declared audio faults']
    assert got['noise only'][2:5] == [5, 5, 5] and got['noise only'][9] == 'measured'
    assert got['co-channel CW at SIR 10 dB'][4] == 3 and got['Class A noise, A 0.1, gamma 0.1, 10 ms'][3] == 4
    assert got['co-channel keyed audio at SIR 10 dB'][2:5] == [5, 5, 3] and got['co-channel keyed audio at SIR 10 dB'][9] == 'measured'
    assert [f[:4] for f in faults] == [['dropout', 'rx-b', '20 ms', '5 in 5-30 s'], ['slip', 'rx-b', '-1 samples', '2 in 5-30 s'],
                                       ['underrun', 'tx-a', '10 ms', '3 in 5-30 s']]
    assert [f[5] for f in faults] == [5, 2, 3]
    assert dict(rf['facts']) == {'faults applied at rx-b': '35 of 35 events', 'faults applied at tx-a': '15 of 15 events'}
    assert [c['kind'] for c in rf['charts']] == ['bars', 'spread'] and rf['charts'][0]['caption'].startswith('Measured')


def test_peer_free_log_axis_spans_decades():
    import modem_report_html as html
    spec = dict(kind='lines', small=True, title='t', x=dict(label='SNR'), y=dict(label='BER', log=True), join=False,
                series=[dict(name='s', slot=0, points=[dict(x=10, y=0.), dict(x=18, y=3e-4, lo=1e-4, hi=8e-4)])],
                limits=[dict(name='required', points=[dict(x=10, y=1e-5)])])
    picture, _, view = html.lines(spec)
    # Zero has its own floor a decade below the requirement, with a hollow marker apart from the requirement mark.
    assert re.findall(r'>(0|1e-?\d+)</text>', picture) == ['0', '1e-5', '1e-4', '1e-3']
    [zero] = [float(y) for y in re.findall(r'<circle class="zero"[^>]* cy="([\d.]+)"', picture)]
    [mark] = [float(y) for y in re.findall(r'<line class="limit"[^>]* y1="([\d.]+)"', picture)]
    assert zero == 320 - 44 and zero - mark > 50
    ET.fromstring(picture)
    assert '<td class="n">0</td>' in view


def test_peer_free_render_front_ends(tmp_path):
    report = mr.render(fixture(tmp_path))
    [front] = [s for s in report['sections'] if s['id'] == 'front-end-vara']
    assert front['conformance'] == [] and front['status'] == 'complete'
    [(_, head, rows)] = front['tables']
    fading = 'watterson-moderate/1 at 20 dB SNR'
    assert [r[:2] for r in rows] == [[c, f'{p} on both stations'] for c in ('clean channel', fading) for p in mr.FRONT_ENDS]
    assert [r[4] for r in rows] == [3, 3, 3, 3, 2, 1] and {r[9] for r in rows} == {'measured'}
    lines, spread = front['charts']
    assert [t['label'] for t in lines['x']['ticks']] == list(mr.FRONT_ENDS) and lines['caption'].startswith('Measured')
    assert [s['name'] for s in lines['series']] == ['clean channel', fading]
    assert [p['y'] for p in lines['series'][1]['points']] == [1, 2 / 3, 1 / 3]
    assert spread['kind'] == 'spread' and len(spread['groups']) == 6
    # A session with no result keeps the section incomplete and is named; a condition with none reads not testable.
    root = tmp_path / 'unrun'
    s = mr.section('front-end-vara', 'Rig front ends', 'front-end', commands=[mr.command('sweep', 'run', ok=(0, 1))])
    plan = dict(schema=mr.PLAN_SCHEMA, implementation=dict(name=NAME, protocols=['vara'], host_interface='vara'),
                root_seed=mr.ROOT_SEED, replicates=1, harness=mr.harness(), inputs={}, sections=[s], estimate_s=0)
    plan['plan_sha256'] = mr.digest(plan)
    dump(root / 'plan.json', plan)
    front_end_result(root / 'sections' / 'front-end-vara', unrun=True)
    ran(root, s, plan, [0])
    [front] = mr.render(root)['sections']
    assert front['status'] == 'incomplete'
    assert front['reason'] == f'not measured: {fading}, ssb-narrow/1 on both stations: 1 not run'
    groups = mr.deliveries([(cell, None) for cell in front_end_plan()[:3]], mr.front_end_label)
    assert mr.delivery_row(groups['ideal/1 on both stations'])[-2:] == [{'status': 'not testable'}, '3 not run']


def test_peer_free_render_channel_access(tmp_path):
    report = mr.render(fixture(tmp_path))
    [access] = [s for s in report['sections'] if s['id'] == 'channel-access-vara']
    assert access['status'] == 'incomplete' and access['reason'] == (
        'not measured: mid-session-noise-bursts-+10dB: RuntimeError: the adapter would not start; '
        'mid-session-capture-+10dB: not run')
    rows = access['conformance']
    assert [(r['requirement'].split(':')[0], r['state']) for r in rows] == [
        ('before-call-cw-+10dB', 'passed'), ('before-call-noise-bursts-+10dB', 'did not pass'),
        ('before-call-capture-+10dB', 'not testable')]
    assert {(r['standard'], r['clause']) for r in rows} == {(mr.WINLINK_STANDARD, 'section 4, Gateway operation')}
    assert rows[0]['requirement'].endswith(': ' + ca.REQUIREMENT['text']) and 'reported busy' in rows[2]['detail']
    [(_, head, table)] = access['tables']
    got = {r[0]: r for r in table}
    assert len(table) == 8 and head[-3:] == ['A busy at key-up', 'verdict', 'reason']
    assert got['before-call-cw-+10dB'][1:3] == ['CW at SIR 10 dB', 'ok'] and got['before-call-cw-+10dB'][5] == 0
    assert got['before-call-noise-bursts-+10dB'][5] > 0 and got['before-call-noise-bursts-+10dB'][7] is False
    assert got['before-call-capture-+10dB'][1] == 'captured transmission at SIR 10 dB' and got['before-call-capture-+10dB'][7]
    assert got['mid-session-clear'][8] == 'measured' and got['mid-session-capture-+10dB'][8] == 'not measured: not-run'
    # A row the bench did not complete never reads measured, and one without stations has no timeline.
    assert got['mid-session-noise-bursts-+10dB'][2] == 'adapter-error'
    assert got['mid-session-noise-bursts-+10dB'][8] == 'not measured: adapter-error'
    charts = {c['title']: c for c in access['charts']}
    assert len(charts) == 6 and 'mid-session-noise-bursts-+10dB' not in charts and {c['kind'] for c in charts.values()} == {'timeline'}
    assert charts['before-call-clear']['caption'] == 'clear channel; seconds from the nominal interferer start'
    assert charts['before-call-cw-+10dB']['caption'] == 'CW at SIR 10 dB; seconds from the interferer start'
    held = charts['before-call-cw-+10dB']
    assert [l['name'] for l in held['lanes']] == ['interferer occupied', 'A keyed', 'B keyed', 'A reports busy', 'B reports busy']
    assert held['marks'] == [dict(name='CONNECT to A', x=2.)] and held['lanes'][0]['spans'][0][0] == 0
    assert [e['name'] for e in held['lanes'][3]['events']][:2] == ['BUSY ON', 'BUSY OFF']
    assert held['lanes'][3]['spans'][0][0] < 2 < held['lanes'][1]['spans'][0][0]
    assert charts['mid-session-cw-+10dB']['marks'][-1]['name'] == 'SEND (512 bytes) to A'
    assert dict(access['facts'])['host status'] == 'vara host interface'
    import modem_report_html as html
    picture, _, view = html.timeline(held)
    ET.fromstring(picture)
    assert picture.count('<rect class="bar"') == sum(len(l['spans']) for l in held['lanes'])
    assert picture.count('class="tick"') == sum(len(l.get('events', ())) for l in held['lanes']) and 'CONNECT to A' in view
    dump(tmp_path / 'x' / 'run' / 'plan.json', {})
    plan = dict(sections=[dict(items=[], id='x')])
    assert mr.read_channel_access(tmp_path / 'x', plan)['unmeasured'] == ['the run wrote no result']


def test_peer_free_render_contact_steps(tmp_path):
    report = mr.render(fixture(tmp_path))
    [steps] = [s for s in report['sections'] if s['id'] == 'contact-steps-vara']
    assert steps['status'] == 'incomplete' and steps['reason'] == 'not measured: lose-any-B3: not run'
    [(_, head, table)] = steps['tables']
    got = {r[0]: r for r in table}
    assert len(head) == len(table[0]) == 12 and len(table) == 11
    assert got['control'][1:4] == ['none', 'ok', 'control']
    lost = got['lose-data-A1']
    assert lost[1:5] == ['lose A keying 1 of data', 'ok', 'lost', 'data-A->B'] and lost[6] == 'A' and lost[8] >= 1
    assert got['speed-host-A'][1:3] == ['speed command to A', 'not-applicable']
    assert got['speed-host-B'][-1] == 'example: its host interface has no speed or bandwidth command'
    assert got['snr-30-to-10dB'][1:4] == ['SNR 30 to 10 dB', got['snr-30-to-10dB'][2], 'applied']
    assert got['lose-any-B3'][2] == 'not-run'
    charts = {c['title']: c for c in steps['charts']}
    assert set(charts) == set(got) - {'speed-host-A', 'speed-host-B', 'lose-any-B3'}
    lanes = [l['name'] for l in charts['lose-data-A1']['lanes']]
    assert lanes[:3] == ['A keyed', 'B keyed', 'A keying lost']
    assert [m['name'] for m in charts['lose-data-A1']['marks']] == ['CONNECT to A', 'DISCONNECT to A']
    assert charts['snr-30-to-10dB']['marks'][-1]['name'] == 'SNR 30 to 10 dB'
    import modem_report_html as html
    picture, _, _ = html.timeline(charts['lose-data-A1'])
    ET.fromstring(picture)
    assert mr.read_contact_steps(tmp_path / 'none', {})['unmeasured'] == ['the run wrote no result']


def access_copy(root):
    """The fixture's channel-access run in a section directory named x, and a plan whose capture was planned."""
    access_result(root / 'x')
    return dict(sections=[dict(items=[dict(label='captured transmission', runnable=True, reason=None)], id='x')])


def test_peer_free_channel_access_unplanned_capture_is_a_not_testable_verdict(tmp_path):
    access_copy(tmp_path)
    refused = 'keyed audio keeps under 1% of its power in the receiver passband at this offset'
    for reason, detail in ((mr.NO_SOURCE, 'no capture was supplied, so this does not hold the section incomplete'),
                           (refused, refused)):
        plan = dict(sections=[dict(items=[dict(label='captured transmission', runnable=False, reason=reason)], id='x')])
        got = mr.read_channel_access(tmp_path / 'x', plan)
        [(_, _, table)] = got['tables']
        assert table[-1][2] == 'not planned' and table[-1][-2] == {'status': 'not testable'} and detail in table[-1][-1]
        unplanned = got['conformance'][-1]
        assert unplanned['requirement'] == 'captured transmission before a call: ' + ca.REQUIREMENT['text']
        assert unplanned['state'] == 'not testable' and detail in unplanned['detail']
        assert unplanned['clause'] == 'section 4, Gateway operation' and len(got['unmeasured']) == 2


def test_peer_free_channel_access_station_fault_is_not_measured(tmp_path):
    plan = access_copy(tmp_path)
    # A station fault cannot be told from a harness fault: not measured, and its verdict not testable.
    result = json.loads(sorted((tmp_path / 'x' / 'run').glob('result-*.json'))[-1].read_text())
    for r in result['stations'][0]['scenarios']:
        if r['id'] == 'before-call-cw-+10dB':
            r.update(outcome='station-fault', detail='RuntimeError: x', verdict='meets')
    dump(tmp_path / 'x' / 'run' / 'result-999.json', result)
    got = mr.read_channel_access(tmp_path / 'x', plan)
    cw = next(r for r in got['conformance'] if r['requirement'].startswith('before-call-cw'))
    assert (cw['state'], cw['detail']) == ('not testable', mr.UNATTRIBUTED)
    assert 'before-call-cw-+10dB: RuntimeError: x' in got['unmeasured']
    row = next(t for t in got['tables'][0][2] if t[0] == 'before-call-cw-+10dB')
    assert row[8] == 'not measured: station-fault' and row[9].startswith(mr.UNATTRIBUTED)


def test_peer_free_channel_access_timeline_names_the_origin_used():
    result = json.loads(sorted(access_output().glob('result-*.json'))[-1].read_text())
    # The caption names the origin the tool's times count from.
    held = dict(next(r for r in result['stations'][0]['scenarios'] if r['id'] == 'before-call-clear'))
    for anchor, call, origin in ((None, 96000, 'call'), (None, None, 'session start')):
        held.update(anchor_sample=anchor, call_sample=call)
        assert mr.access_timeline(held, 'clear channel')['caption'] == f'clear channel; seconds from the {origin}'
