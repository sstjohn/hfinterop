# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Each kit's native round demand is re-derived from its capture, never taken from its receipt."""
import copy
from pathlib import Path

import pytest

from throughput_demand import BOUNDS, COVERAGE, defect, produced, validate, write_capture
from throughput_workload import HIGH


def shrike():
    from shrike.demand import configs, implementation, variants
    source = dict(schema='hfinterop.shrike-build/1', verified_commit='a'*40)
    levels = dict(p1=[100, 200], p3=[1, 2, 3, 4, 5, 6])
    rows = [dict(mode=mode, level=level, long=long, turn=turn, escaped=escaped, available=available,
                 consumed_original=24, consumed_wire=24+escaped)
            for mode, level, long, turn in configs(levels, variants(levels)) for available in BOUNDS for escaped in (False, True)]
    modes = ([dict(id=f'p1-{baud}-{turn}-{qrt}-shift-0', kind='data')
              for baud in (100, 200) for turn in (False, True) for qrt in (False, True)] +
             [dict(id=f'p3-{sl}-{long}-shift-1', kind='data') for sl in range(1, 7) for long in (False, True)] +
             [dict(id='p3-changeover-shift-0', kind='data'), dict(id='p3-cs-0-shift-0', kind='control')])
    def drop(header, rows):
        header['levels']['p3'].remove(6)
        return [r for r in rows if (r['mode'], r['level']) != ('p3', 6)]
    def shorten(rows):
        next(r for r in rows if r['available'] == HIGH)['consumed_original'] -= 1
    def stale(descriptor):
        descriptor['source_receipt']['verified_commit'] = 'b'*40
    return dict(kit='shrike', descriptor=dict(source_receipt=source, worker=dict(kind='staged-pipe')), setting=2400,
                modes=modes, header=dict(kit='shrike', protocol='pactor3', implementation=implementation(source),
                                         levels=levels, variants=variants(levels), p4_cache=None),
                rows=rows, maximum=24, drop=drop, dropped=['p3-6-False-shift-1', 'p3-6-True-shift-1'], shorten=shorten, stale=stale)


def mercury():
    from mercury.round_demand import cases
    pin = dict(commit='c'*40, inventory_sha256='d'*64)
    inventory = dict(levels=7, pieces=[23, 24], floors={'500': [103], '2300': [100, 103], '2750': [100, 103]})
    def rows_for(inventory):
        return [dict(bandwidth=bw, floor=floor, piece=piece, level=level, mode=floor if level == 0 else 10+level,
                     loss_percent=loss, available=available, requested_frames=9, frames=9,
                     consumed=min(available, 11500), retained=min(available, 11500),
                     reads=(min(available, 11500)+2299)//2300, largest_read=min(available, 2300))
                for bw, floor, piece, level, loss, available in sorted(cases(inventory))]
    shape = dict(prefix=-1, frames=1, pattern=-1, geometry=-1)
    modes = ([dict(id=f'shape-{mode}', kind='data', shape=shape | dict(mode=mode, nav=1))
              for mode in (100, 103, *range(11, 17))] +
             [dict(id='shape-control', kind='data', shape=shape | dict(mode=111, nav=0))])
    def drop(header, rows):
        header['inventory']['floors']['2300'] = [100]
        return [r for r in rows if (r['bandwidth'], r['floor']) != (2300, 103)]
    def shorten(rows):
        next(r for r in rows if r['available'] == HIGH)['frames'] = 8
    def stale(descriptor):
        descriptor['source_receipt']['native']['sources']['mercury']['commit'] = 'e'*40
    return dict(kit='mercury', descriptor=dict(source_receipt=dict(native=dict(sources=dict(mercury=pin))),
                                               worker=dict(kind='mercury-sample-ipc')), setting=2300,
                modes=modes, header=dict(kit='mercury', implementation=pin, inventory=inventory),
                rows=rows_for(inventory), maximum=11500, drop=drop, dropped=['103 at 2300 Hz'], shorten=shorten, stale=stale)


def freedata():
    levels = [dict(speed=0, mode='18', bytes=47), dict(speed=1, mode='21500', bytes=112),
              dict(speed=2, mode='10', bytes=503), dict(speed=3, mode='2124381', bytes=1206)]
    def case(level, available):
        return dict(available=available, requested_speed=level['speed'], actual_speed=level['speed'],
                    bytes=level['bytes'], frames=['00'])
    rows = [dict(speed=level['speed'], mode=level['mode'], bounded=case(level, HIGH), reference=case(level, 65536))
            for level in levels]
    modes = [dict(id='19', kind='control'), dict(id='20', kind='control')] + [
        dict(id=level['mode'], kind='data') for level in levels]
    def drop(header, rows):
        header['inventory'].pop(0)
        return rows[1:]
    def shorten(rows):
        rows[0]['bounded']['bytes'] -= 1
    def stale(descriptor):
        descriptor['source_receipt']['binding'] = 'f'*64
    return dict(kit='freedata', descriptor=dict(source_receipt=dict(binding='b'*64), worker=dict(kind='freedata-sample-ipc')),
                setting=2438, modes=modes,
                header=dict(kit='freedata', implementation='b'*64,
                            inventory=[dict(speed=level['speed'], mode=level['mode']) for level in levels]),
                rows=rows, maximum=1206, drop=drop, dropped=['18'], shorten=shorten, stale=stale)


def ion():
    rows = [dict(kind='ARQ', level=level, long=long, cue=cue, bounded=100+level, reference=100+level,
                 bounded_frames=2, reference_frames=2)
            for level in range(17) for long in (False, True) for cue in (False, True)]
    rows += [dict(kind='STREAM', option=option, clean=clean, bounded=1024, reference=1024)
             for option in range(11) for clean in (False, True)]
    modes = ([dict(id=f'arq-{level}-{int(long)}-{int(cue)}-0-0-0', kind='data')
              for level in range(17) for long in (False, True) for cue in (False, True)] +
             [dict(id=f'stream-{option}', kind='data') for option in range(11)] + [dict(id='tone-0', kind='control')])
    def drop(header, rows):
        header['inventory']['levels'] = 16
        return [r for r in rows if r.get('level') != 16]
    def shorten(rows):
        rows[0]['bounded'] -= 1
    def stale(descriptor):
        descriptor['source_receipt']['binding'] = 'f'*64
    return dict(kit='ion', descriptor=dict(source_receipt=dict(binding='b'*64), worker=dict(kind='ion-sample-ipc')),
                setting=2450, modes=modes,
                header=dict(kit='ion', implementation='b'*64, inventory=dict(levels=17, options=11)),
                rows=rows, maximum=1024, drop=drop, dropped=[f'arq-16-{long}-{cue}-0-0-0' for long in (0, 1) for cue in (0, 1)], shorten=shorten, stale=stale)


def aether():
    sessions = [dict(bw=500, fast=False, rungs=15, max_data=6), dict(bw=2300, fast=False, rungs=20, max_data=6),
                dict(bw=2300, fast=True, rungs=26, max_data=12)]
    def rows_for(sessions):
        return [dict(bw=s['bw'], fast=s['fast'], mode=mode, count=count, retry=retry, policy=policy,
                     bounded=100+mode%20, reference=100+mode%20, bounded_frames=[dict(mode=mode)], reference_frames=[dict(mode=mode)])
                for s in sessions for mode in range(s['rungs']) for count in range(1, s['max_data']+1)
                for retry in range(4) for policy in range(3)]
    modes = ([dict(id=f'2300-{mode}-0-{count}-0', kind='data') for mode in (0, 19, 25) for count in (1, 6, 12)] +
             [dict(id=f'500-0-{rv}-1-{control}', kind='data') for rv in (0, 2, 3) for control in range(3)] +
             [dict(id='2300-connect', kind='data'), dict(id='2300-control-false', kind='control')])
    def drop(header, rows):
        header['inventory']['sessions'].pop()
        return [r for r in rows if not r['fast']]
    def shorten(rows):
        rows[0]['bounded'] -= 1
    def stale(descriptor):
        descriptor['source_receipt']['binding'] = 'f'*64
    return dict(kit='aether', descriptor=dict(source_receipt=dict(binding='b'*64), worker=dict(kind='aether-sample-ipc')),
                setting=2300, modes=modes,
                header=dict(kit='aether', implementation='b'*64, inventory=dict(sessions=sessions, rv_sequence=[0, 0, 2, 3], policies=3)),
                rows=rows_for(sessions), maximum=119, drop=drop,
                dropped=['2300-0-0-12-0', '2300-19-0-12-0', '2300-25-0-1-0', '2300-25-0-12-0', '2300-25-0-6-0'],
                shorten=shorten, stale=stale)


def data2g():
    names = {'0': ['n10-qpsk-r1/3'], '1': ['n10-qpsk-r1/3'], '2': ['n10-qpsk-r1/3', 'w48-qpsk-r1/2']}
    rows = [dict(cap=int(cap), mode=mode, hint=hint, duplicate=dup, bounded=200*(hint+1), reference=200*(hint+1),
                 bounded_slots=3, reference_slots=3, rv_cycle=2)
            for cap, modes in names.items() for mode in modes for hint in range(4) for dup in (False, True)]
    modes = ([dict(id=f'{mode}/{hint}/{dup}/0/{rv}/0', kind='data')
              for mode in names['2'] for hint in range(4) for dup in (0, 1) for rv in (0, 1)] +
             [dict(id='n10-qpsk-r1/3/-1/0/1/0/0/7', kind='control')])
    def drop(header, rows):
        header['inventory']['modes']['2'] = ['n10-qpsk-r1/3']
        return [r for r in rows if (r['cap'], r['mode']) != (2, 'w48-qpsk-r1/2')]
    def shorten(rows):
        rows[0]['bounded'] -= 1
    def stale(descriptor):
        descriptor['source_receipt']['binding'] = 'f'*64
    return dict(kit='data2g', descriptor=dict(source_receipt=dict(binding='b'*64), worker=dict(kind='data2g-sample-ipc')),
                setting=2300, modes=modes,
                header=dict(kit='data2g', implementation='b'*64, inventory=dict(hints=4, bandwidths=['500', '1200', '2300'], modes=names)),
                rows=rows, maximum=800, drop=drop,
                dropped=[f'w48-qpsk-r1/2/{hint}/{dup}/0/{rv}/0' for hint in range(4) for dup in (0, 1) for rv in (0, 1)],
                shorten=shorten, stale=stale)


@pytest.fixture(autouse=True)
def carousel(monkeypatch):
    import mercury.round_demand
    monkeypatch.setattr(mercury.round_demand, 'native_axes', lambda: dict(levels=7, pieces=[23, 24]))


@pytest.fixture(params=[shrike, mercury, freedata, ion, aether, data2g], ids=lambda f: f.__name__)
def kit(request, tmp_path):
    case = request.param()

    def receipt(header=None, rows=None, replay=None, maximum=None, modes=None, named=None):
        directory = tmp_path/f'evidence-{len(list(tmp_path.iterdir()))}'
        directory.mkdir()
        header, rows = header or case['header'], rows or case['rows']
        write_capture(directory/'capture.jsonl', header, rows)
        write_capture(directory/'replay.jsonl', header, replay or rows)
        evidence = produced(named or case['kit'], directory/'capture.jsonl', directory/'replay.jsonl',
                            case['maximum'] if maximum is None else maximum, COVERAGE)
        return dict(modes=case['modes'] if modes is None else modes, feeder=dict(native_round_demand=evidence))

    def errors(descriptor=None, protocol=None, **evidence):
        return validate(receipt(**evidence), descriptor or case['descriptor'], case['setting'], protocol)

    case.update(receipt=receipt, errors=errors)
    return case


def test_honest_evidence_passes(kit):
    assert kit['errors']() == []


def test_a_forged_maximum_fails(kit):
    assert kit['errors'](maximum=1) == ['native round demand capture maximum differs']


def test_a_round_missing_from_the_source_inventory_fails(kit):
    rows = kit['rows'][1:]
    errors = kit['errors'](rows=rows, replay=rows, modes=[])
    assert len(errors) == 1 and ('inventory' in errors[0] or 'levels' in errors[0]), errors


def test_an_enabled_mode_missing_from_capture_and_inventory_fails(kit):
    header = copy.deepcopy(kit['header'])
    rows = kit['drop'](header, copy.deepcopy(kit['rows']))
    assert kit['errors'](header=header, rows=rows, replay=rows) == sorted(
        f'enabled mode {mode} has no measured native round' for mode in kit['dropped'])


def test_a_replay_that_differs_from_its_capture_fails(kit):
    replay = copy.deepcopy(kit['rows'])
    kit['shorten'](replay)
    assert kit['errors'](replay=replay) == ['native round demand replay differs']


def test_a_capture_from_another_commit_fails(kit):
    descriptor = copy.deepcopy(kit['descriptor'])
    kit['stale'](descriptor)
    assert kit['errors'](descriptor=descriptor) == ['native round demand capture names another implementation than setup']


def test_a_round_shortened_at_high_fails(kit):
    rows = copy.deepcopy(kit['rows'])
    kit['shorten'](rows)
    assert kit['errors'](rows=rows, replay=rows) == ['host-queue-round-shortened']


def test_another_kits_capture_fails(kit):
    header = dict(kit['header'], kit='other')
    assert kit['errors'](header=header) == ['native round demand capture names another kit']


def test_evidence_naming_another_kit_than_its_capture_fails(kit):
    assert kit['errors'](named='other') == ['native round demand capture names another kit']


def test_check_hashes_the_capture_it_reads(kit):
    import importlib
    from throughput_demand import VALIDATORS
    evidence = kit['receipt']()['feeder']['native_round_demand']
    with Path(evidence['capture']['path']).open('a') as stream:
        stream.write('\n')
    errors = importlib.import_module(VALIDATORS[kit['kit']]).validate(
        evidence, kit['descriptor'], kit['setting'], kit['modes'])
    assert 'native round demand capture hash differs' in errors


def test_a_malformed_descriptor_reads_unverified(kit):
    descriptor = dict(kit['descriptor'], source_receipt=dict(kit['descriptor']['source_receipt']))
    descriptor['source_receipt'].pop(next(k for k in descriptor['source_receipt'] if k != 'schema'))
    errors = kit['errors'](descriptor=descriptor)
    assert len(errors) == 1 and errors[0].startswith('invalid native round demand capture'), errors


@pytest.mark.parametrize('kit', [shrike], ids=['shrike'], indirect=True)
def test_shrike_capture_from_another_protocol_fails(kit):
    assert kit['errors'](protocol='pactor3') == []
    assert kit['errors'](protocol='pactor1') == ['native round demand capture names another protocol than the cell']


def test_ion_evidence_never_chooses_its_own_validator(tmp_path):
    case = ion()
    for name in ('capture', 'replay'):
        write_capture(tmp_path/f'{name}.jsonl', case['header'], case['rows'])
    evidence = produced('ion', tmp_path/'capture.jsonl', tmp_path/'replay.jsonl', case['maximum'], COVERAGE)
    receipt = dict(modes=case['modes'], feeder=dict(native_round_demand=evidence))
    assert validate(receipt, case['descriptor'], case['setting']) == []
    # On these endpoints ion's validator would raise KeyError, or admit an Ion-format capture.
    for descriptor in (dict(worker=dict(kind='native-pipe')),
                       dict(worker=dict(kind='staged-pipe'), source_receipt=dict(binding='b'*64))):
        assert validate(receipt, descriptor, case['setting']) == ['no native round demand validator for this endpoint']


def test_kits_without_a_validator_fail_closed(tmp_path):
    capture = tmp_path/'capture.jsonl'
    write_capture(capture, dict(kit='signum'), [dict(consumed=256)])
    evidence = produced('signum', capture, capture, 256, COVERAGE)
    receipt = dict(feeder=dict(native_round_demand=evidence))
    for descriptor, name in ((dict(source_receipt=dict(schema='hfinterop.signum-build/1')), 'signum'),
                             (dict(worker=dict(kind='native-pipe')), 'this endpoint'),
                             (None, 'signum')):
        assert validate(receipt, descriptor, 500) == [f'no native round demand validator for {name}']
        assert defect([receipt, receipt], [descriptor, descriptor], 500)[0] == 'native-round-demand-unverified'


def test_qualified_leaves_demand_to_the_throughput_cell(monkeypatch):
    import throughput_admission
    from throughput_admission import qualified, validate_admission
    descriptor = dict(surface='native-granted-ipc', worker=dict(kind='aether-sample-ipc'), calibration={})
    assert 'missing measured native round demand' in validate_admission(dict(feeder={}), descriptor, 500)
    assert 'missing measured native round demand' not in validate_admission(dict(feeder={}), descriptor, 500, demand=False)
    other = []
    monkeypatch.setattr(throughput_admission, 'validate_admission',
                        lambda *args, demand=True: other + ['missing measured native round demand']*demand)
    qualified({'500': {}, '2300': {}}, descriptor, (500, 2300))
    other.append('stale admission binding')
    with pytest.raises(ValueError, match='stale admission binding'):
        qualified({'500': {}}, descriptor, (500,))


def test_only_throughput_cells_carry_an_admission():
    from throughput_workload import admitted
    assert admitted(dict(resolved={}), 'A') is None
    assert admitted(dict(resolved=dict(throughput_admissions=[dict(modes=[1]), dict(modes=[2])])), 'B') == dict(modes=[2])


def test_a_pactor_receipt_checks_demand_through_its_own_endpoint(tmp_path):
    from throughput_admission import validate_admission
    case, endpoint = ion(), dict(shrike()['descriptor'], surface='staged-pipe')
    case['shorten'](case['rows'])
    for name in ('capture', 'replay'):
        write_capture(tmp_path/f'{name}.jsonl', case['header'], case['rows'])
    evidence = produced('ion', tmp_path/'capture.jsonl', tmp_path/'replay.jsonl', case['maximum'], COVERAGE)
    receipt = dict(modes=[], feeder=dict(native_round_demand=evidence))
    assert 'native round demand capture names another kit' in validate_admission(receipt, endpoint, 2400, 'pactor3')
    without = validate_admission(receipt, endpoint, 2400, 'pactor3', demand=False)
    assert not any(e.startswith('host-queue') or 'native round demand' in e for e in without), without


@pytest.mark.parametrize('kit', [shrike, ion, aether, data2g], ids=lambda f: f.__name__, indirect=True)
@pytest.mark.parametrize('mode_id', ['p1', 'p4', 'connect', '2300-x-0-1-0', 'arq-x-0-0-0-0-0', 'a/x/0/0/0/0', ''])
def test_a_malformed_mode_id_reads_unverified(kit, mode_id):
    modes = kit['modes'] + [dict(id=mode_id, kind='data')]
    assert kit['errors'](modes=modes) == [f'enabled mode {mode_id} has no measured native round']


def test_mercury_axes_come_from_the_pinned_carousel(tmp_path, monkeypatch):
    import io
    import tarfile
    import mercury.round_demand as demand
    import single_impl.sources as sources
    from interop_kit import sha256
    from single_impl.sources import digest, inventory
    monkeypatch.undo()
    monkeypatch.setattr(sources, 'cache', lambda: tmp_path)
    tree = tmp_path/'tree/mercury-c/datalink_arq'
    tree.mkdir(parents=True)
    (tree/'carousel.h').write_text('#define CAR_PIECE        24     /* bytes */\n#define CAR_PIECE_FLOOR  23\n'
                                   '#define CAR_NLEVELS      7\n')
    pin = dict(commit='c'*40, inventory_sha256=digest(inventory(tmp_path/'tree/mercury-c')))
    monkeypatch.setattr(sources, 'pins', lambda: dict(mercury=pin))
    case = mercury()
    for name in ('capture', 'replay'):
        write_capture(tmp_path/f'{name}.jsonl', case['header'], case['rows'])
    receipt = dict(modes=case['modes'], feeder=dict(native_round_demand=produced(
        'mercury', tmp_path/'capture.jsonl', tmp_path/'replay.jsonl', case['maximum'], COVERAGE)))
    errors = validate(receipt, case['descriptor'], case['setting'])
    assert len(errors) == 1 and errors[0].startswith('invalid native round demand capture: pinned carousel unavailable: '
                                                     'offline setup requires'), errors
    archive = tmp_path/'archives'/f"mercury-{pin['commit']}.tar.gz"
    archive.parent.mkdir(exist_ok=True)
    with tarfile.open(archive, 'w:gz') as tar:
        tar.add(tmp_path/'tree/mercury-c', arcname='mercury-c')
    pin['archive_sha256'] = sha256(archive)
    assert demand.native_axes() == dict(levels=7, pieces=[23, 24])
    assert validate(receipt, case['descriptor'], case['setting']) == []


# A header narrowed with its rows leaves enabled modes uncovered; rows narrowed under an intact
# header fail the source inventory even with no mode enabled.
NARROWED = dict(
    mercury_pieces=(mercury, lambda i: i.update(pieces=[24, 24]), lambda r: r['piece'] == 24, False),
    aether_rvs=(aether, lambda i: i.update(rv_sequence=[0, 0]), lambda r: r['retry'] < 2, True),
    aether_policies=(aether, lambda i: i.update(policies=1), lambda r: r['policy'] == 0, True),
    data2g_hints=(data2g, lambda i: i.update(hints=2), lambda r: r['hint'] < 2, True),
    data2g_duplicates=(data2g, lambda i: None, lambda r: not r['duplicate'], False),
    ion_cue=(ion, lambda i: None, lambda r: r['kind'] == 'STREAM' or not r['cue'], False),
    ion_long=(ion, lambda i: None, lambda r: r['kind'] == 'STREAM' or not r['long'], False))


@pytest.mark.parametrize('case', NARROWED.values(), ids=NARROWED.keys())
def test_a_capture_with_a_narrowed_inventory_axis_fails(tmp_path, case):
    make, narrow, keep, enabled = case
    kit = make()
    header = copy.deepcopy(kit['header'])
    narrow(header['inventory'])
    rows = [r for r in kit['rows'] if keep(r)]
    for name in ('capture', 'replay'):
        write_capture(tmp_path/f'{name}.jsonl', header, rows)
    evidence = produced(kit['kit'], tmp_path/'capture.jsonl', tmp_path/'replay.jsonl', kit['maximum'], COVERAGE)
    receipt = dict(modes=kit['modes'] if enabled else [], feeder=dict(native_round_demand=evidence))
    assert set(validate(receipt, kit['descriptor'], kit['setting'])) - {'native round demand capture maximum differs'}


def test_shrike_validation_needs_no_checkout(tmp_path, monkeypatch):
    import sys
    from shrike.demand import configs, implementation
    for name in ('hfmodem', 'hfmodem.shrike', 'hfmodem.shrike.p4turn'):
        monkeypatch.setitem(sys.modules, name, None)
    source = dict(schema='hfinterop.shrike-build/1', verified_commit='a'*40)
    levels = {'p1': [100], 'p4-body': [0], 'p4-long': [3]}
    variants = {'p1': [[False, False], [False, True]], 'p4-body': [[False, True]], 'p4-long': [[True, False]]}
    rows = [dict(mode=mode, level=level, long=long, turn=turn, escaped=escaped, available=available,
                 consumed_original=24, consumed_wire=24) for mode, level, long, turn in configs(levels, variants)
            for available in BOUNDS for escaped in (False, True)]
    header = dict(kit='shrike', protocol='pactor4', implementation=implementation(source), levels=levels,
                  variants=variants, p4_cache=None)
    for name in ('capture', 'replay'):
        write_capture(tmp_path/f'{name}.jsonl', header, rows)
    receipt = dict(modes=[dict(id='p4-long-3-shift-0', kind='data')], feeder=dict(native_round_demand=produced(
        'shrike', tmp_path/'capture.jsonl', tmp_path/'replay.jsonl', 24, COVERAGE)))
    descriptor = dict(source_receipt=source, worker=dict(kind='staged-pipe'))
    assert validate(receipt, descriptor, 2400, 'pactor4') == []
    del header['variants']
    (tmp_path/'old').mkdir()
    for name in ('capture', 'replay'):
        write_capture(tmp_path/f'old/{name}.jsonl', header, rows)
    receipt['feeder']['native_round_demand'] = produced('shrike', tmp_path/'old/capture.jsonl', tmp_path/'old/replay.jsonl',
                                                        24, COVERAGE)
    assert validate(receipt, descriptor, 2400, 'pactor4')[0].startswith('invalid native round demand capture')


@pytest.mark.parametrize('sequence,retry', [([0, 0, 2, 3], 4), ([0, 0, 2, 3], -1), ([], 0)])
def test_an_aether_retry_outside_its_sequence_reads_unverified(tmp_path, sequence, retry):
    case = aether()
    header = copy.deepcopy(case['header']);header['inventory']['rv_sequence'] = sequence
    rows = copy.deepcopy(case['rows']);rows[0]['retry'] = retry
    for name in ('capture', 'replay'):
        write_capture(tmp_path/f'{name}.jsonl', header, rows)
    evidence = produced('aether', tmp_path/'capture.jsonl', tmp_path/'replay.jsonl', case['maximum'], COVERAGE)
    errors = validate(dict(modes=case['modes'], feeder=dict(native_round_demand=evidence)), case['descriptor'], 2300)
    assert errors and not any(e.startswith('invalid native round demand capture') for e in errors), errors


@pytest.mark.parametrize('error', [IndexError, ImportError])
def test_a_validator_fault_reads_unverified(tmp_path, error):
    from throughput_demand import check
    for name in ('capture', 'replay'):
        write_capture(tmp_path/f'{name}.jsonl', dict(kit='synthetic', implementation=None), [dict(consumed=1)])
    evidence = produced('synthetic', tmp_path/'capture.jsonl', tmp_path/'replay.jsonl', 1, COVERAGE)
    def assess(header, rows):
        raise error('fault')
    assert check(evidence, 'synthetic', None, None, assess) == ['invalid native round demand capture: fault']
