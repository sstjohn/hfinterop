# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""P4 selection and fail-closed evidence contracts without a modem."""
import json
import sys
from types import SimpleNamespace as NS

import pytest


@pytest.fixture
def native_inventory(monkeypatch):
    import interop_kit
    monkeypatch.setattr(interop_kit, 'validate_kestrel_imports', lambda: None)
    modules = {
        'hfmodem': NS(),
        'hfmodem.shrike': NS(p4chirp=NS(PATH=NS(level=0, crc_bytes=25)),
                            p4turn=NS(LONG_BYTES={2: 40, 3: 69, 4: 141})),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    return modules['hfmodem.shrike'].p4turn.LONG_BYTES


def test_peer_free_p4_inventory_follows_developer_levels(native_inventory):
    from shrike.contracts import setting
    from shrike.p4 import inventory
    assert setting('pactor4')['speed_levels'] == [1, 2, 3, 4]
    native_inventory.update({n: 200*n for n in range(5, 11)})
    cfg = setting('pactor4')
    assert cfg['speed_levels'] == list(range(1, 11))
    assert cfg['level'] == 4 and cfg['bandwidth_hz'] == 2400
    assert cfg['identity'] == 'p4-staged-v1'
    assert inventory()['long_payloads'][10] == 2000


@pytest.mark.parametrize('bad', [0, -1, True, '4'])
def test_peer_free_p4_inventory_rejects_invalid_native_values(native_inventory, bad):
    from shrike.p4 import inventory
    native_inventory[4] = bad
    with pytest.raises(ValueError, match='native P4'):
        inventory()


def test_peer_free_developer_commit_is_explicit_and_still_clean(monkeypatch, tmp_path):
    import interop_kit
    from shrike import paths
    commit = 'a'*40
    release = 'b'*40
    for module in (paths, interop_kit):
        monkeypatch.setattr(module, 'ROOT', tmp_path)
        monkeypatch.setattr(module, 'git', lambda root, *args:
                            commit if args == ('rev-parse', 'HEAD') else release if args[:1] == ('rev-parse',) else '')
    monkeypatch.delenv('HFMODEM_COMMIT', raising=False)
    with pytest.raises(RuntimeError, match='must match'):
        paths.verify_checkout()
    monkeypatch.setenv('HFMODEM_COMMIT', commit)
    assert paths.verify_checkout() == commit
    monkeypatch.setattr(interop_kit, 'git', lambda root, *args: commit if args == ('rev-parse', 'HEAD') else ' M crates/source.rs')
    with pytest.raises(RuntimeError, match='sources are dirty'):
        paths.verify_checkout()
    for invalid in ('main', 'a'*7, 'A'*40, ''):
        monkeypatch.setenv('HFMODEM_COMMIT', invalid)
        with pytest.raises(RuntimeError, match='full lowercase commit'):
            paths.verify_checkout()


def test_peer_free_p4_native_refusal_never_constructs_p3(monkeypatch, native_inventory):
    from shrike import p4, fidelity, demand, paths
    from shrike.staged import PipeOwner
    calls = []
    def refused(**kwargs):
        calls.append(kwargs)
        raise ValueError('only normal P1/P3 core sessions are admitted')
    monkeypatch.setitem(sys.modules, 'hfmodem.shrike.staged_runtime', NS(StagedPactorRuntime=refused))
    monkeypatch.setattr(paths, 'imports', lambda: None)
    assert p4.capability()['reason_code'] == 'p4-staged-unavailable'
    for action in (lambda: fidelity.inventory('pactor4'),
                   lambda: demand.measure('pactor4', '/unused', {}),
                   lambda: PipeOwner('pactor4', 2400, 'N0CALL', 'N1CALL')):
        with pytest.raises(ValueError, match='only normal P1/P3'):
            action()
    assert len(calls) == 4 and all(c['level'] == 4 for c in calls)


def test_peer_free_p4_capability_uses_native_support_not_release_number(monkeypatch):
    from shrike import p4
    monkeypatch.setattr(p4, 'fixture_runtime', lambda: NS())
    assert p4.capability() == dict(status='ready', reason=None)
    assert p4.require_fixture_seam() == NS()


def test_peer_free_p4_plan_records_upstream_blocker(monkeypatch, native_inventory, tmp_path, capsys):
    from shrike import paths, p4
    import throughput, channel_validation, sweep_backends, throughput_execution
    monkeypatch.setattr(paths, 'validate', lambda: None)
    monkeypatch.setattr(paths, 'selection', lambda: {'verified_commit': 'a'*40})
    def refused():
        raise ValueError('only normal P1/P3 core sessions are admitted')
    monkeypatch.setattr(p4, 'fixture_runtime', refused)
    real_load = sweep_backends.load_kit
    monkeypatch.setattr(sweep_backends, 'load_kit', lambda name: paths if name == 'shrike' else real_load(name))
    monkeypatch.setattr(channel_validation, 'require_validation', lambda *a: 'fixture')
    monkeypatch.setattr(throughput_execution, 'machine', lambda: {'model': 'unit-fixture'})
    out = tmp_path/'plan'
    args = ['--plan', 'throughput-hf/1', '--full', '--smoke', '--smoke-cells', '1',
            '--pair', 'pactor4:shrike:shrike', '--workers', '1', '--plan-only',
            '--disk-budget-bytes', '2000000000', '--validation', str(tmp_path/'validation'),
            '--out', str(out)]
    assert throughput.main(args) == 2
    summary = json.loads(capsys.readouterr().out)
    assert any('only normal P1/P3' in r for r in summary['blocked_reasons'])
    plan = json.loads((out/'0000-pactor4'/'plan.json').read_text())
    cell, = plan['cells']
    assert cell['bandwidth_hz'] == 2400 and cell['self_control']
    assert cell['interop_reason'] == 'no-second-implementation'
    assert cell['resolved']['setting_identity'] == 'p4-staged-v1'
    assert cell['resolved']['flow_contracts'][0]['reason_code'] == 'p4-staged-unavailable'
    assert not list(out.rglob('attempts'))
    for station in ('hf', 'signum'):
        assert sweep_backends.resolve('pactor4', station, 'adapter-default')['status'] == 'not-applicable'


def test_peer_free_p4_admission_cannot_reuse_p3_evidence(native_inventory):
    from throughput_admission import validate_admission, occupied_class
    from shrike.contracts import setting
    desc = dict(surface='core-session', setting_identity=setting('pactor4')['identity'])
    errors = validate_admission({'schema': 'hfinterop.tx-admission/1', 'modes': [],
                                 'evidence': {'setting_identity': 'p3-fixed-work-v1'}},
                                desc, 2400, 'pactor4')
    assert 'missing or mismatched PACTOR setting identity' in errors
    assert 'missing measured native round demand' in errors
    assert occupied_class('pactor4', 2400, {'occupied_bandwidth_with_margin_hz': None}) == 3000


@pytest.mark.parametrize('label,expected', [
    *[(f'P4 {word}', f'p4-word-{word}') for word in ('T27','U27','V27','W27','X27','Y27','Z27')],
    ('P4 ROBUST SHORT v38/A', 'p4-robust-short-38-A'),
    ('P4 ROBUST SHORT v37/B', 'p4-robust-short-37-B'),
    ('P4 BODY', 'p4-body'), ('P4 SL1 CHIRP', 'p4-chirp-1'),
    ('P4 SL5 SHORT', 'p4-short-5'), ('P4 SL2 LONG', 'p4-long-2'),
    ('P4 SL10 LONG', 'p4-long-10'), ('P4 SL11 LONG', 'p4-long-11'),
])
def test_peer_free_p4_families(label, expected):
    from shrike.fidelity import family
    assert family(label) == expected


@pytest.mark.parametrize('label', ['P4 something', 'P4 X270', 'P4 SL0 LONG',
                                   'P4 SL5 SHORT garbage', 'P4 ROBUST SHORT v7/C'])
def test_peer_free_p4_unknown_families_fail_closed(label):
    from shrike.fidelity import family
    with pytest.raises(ValueError, match='uncovered'):
        family(label)


@pytest.fixture
def c2_native(monkeypatch, native_inventory, tmp_path):
    from enum import StrEnum
    class Kind(StrEnum):
        WORD='word'; SHORT='short'; BODY='body'; NORMAL='normal'; CHIRP='chirp'; LONG='long'
    native_inventory.update({6: 514, 10: 2584, 11: 3100})
    module = sys.modules['hfmodem.shrike']
    module.p4turn.CYCLE = {k: 3.75 if k in (Kind.LONG, Kind.CHIRP) else 1.25 for k in Kind}
    module.p4turn.Kind = Kind
    monkeypatch.setitem(sys.modules, 'hfmodem.shrike.p4turn', module.p4turn)
    module.p4robusttx = NS(BLOCK_SYMBOLS=64, HEADER_STEPS={'A': (), 'B': ()})
    def entry(size):
        return {'recipe': size}, tmp_path / f'{size}.json'
    def validate(record, size, identity):
        if record != dict(identity=identity, size=size):
            raise ValueError('cache digest mismatch')
    module.p4c2generated = NS(_entry=entry, _validate=validate,
                            cached=lambda size: True,
                            generate=lambda *a: pytest.fail('read-only probe generated cache'))
    module.p4longrates = NS(LEVELS=(6, 10, 11), geometry=lambda sl: NS(systematic=sl*100))
    return module, tmp_path


def test_peer_free_p4_cache_observes_disk_not_memoized_availability(c2_native):
    from shrike.p4 import cache_state
    module, directory = c2_native
    cold = cache_state()
    assert cold['status'] == 'cold' and cold['available_speed_levels'] == [1,2,3,4]
    for level in module.p4longrates.LEVELS:
        size = level*100
        (directory/f'{size}.json').write_text(json.dumps(dict(identity={'recipe':size}, size=size)))
    warm = cache_state()
    assert warm['status'] == 'warm'
    assert warm['available_speed_levels'] == [1,2,3,4,6,10,11]
    assert all(e['valid'] and len(e['sha256']) == 64 for e in warm['entries'])
    (directory/'1000.json').write_text('{}')
    changed = cache_state()
    assert changed['available_speed_levels'] == [1,2,3,4,6,11]
    assert changed != warm


def test_peer_free_p4_fixture_inventory_tracks_available_levels_and_variants(c2_native):
    from shrike.p4 import waveform_inventory, rate_ceiling
    module, directory = c2_native
    size = 1100
    (directory/f'{size}.json').write_text(json.dumps(dict(identity={'recipe':size}, size=size)))
    rows = waveform_inventory()
    assert len({r[0] for r in rows}) == len(rows)
    variants = [r[2][0] for r in rows]
    assert {p['level'] for p in variants if p['kind']=='long'} == {2,3,4,11}
    assert {p['word'] for p in variants if p['kind']=='word'} == set(('X27','V27','T27','U27','Y27','Z27','W27'))
    assert len([p for p in variants if p['kind']=='short']) == 128
    assert {(p['repeat'],p['chirp_slot']) for p in variants if p['kind']=='chirp'} == {(False,0),(False,1),(True,0),(True,1)}
    assert {p['header'] for p in variants if p['kind']=='normal'} == {'A','B'}
    assert rate_ceiling({'kind':'long'}, 2584) == 2584*8/3.75
    assert rate_ceiling({'kind':'word'}, 0) == 1


def test_peer_free_p4_setup_prewarms_and_checks_before_receipt(monkeypatch, tmp_path):
    from shrike import prepare, paths
    monkeypatch.setattr(paths, 'CACHE', tmp_path)
    calls = []
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return NS(returncode=0, check_returncode=lambda: None)
    monkeypatch.setattr(prepare.subprocess, 'run', run)
    prepare.prewarm_cache({'HFMODEM_C2_CACHE': '/selected/cache'})
    assert [args[0][1:] for args in calls[1:]] == [
        ['-m','hfmodem.shrike.p4c2generated'],
        ['-m','hfmodem.shrike.p4c2generated','--check']]
    assert all(kw['env']['HFMODEM_C2_CACHE'] == '/selected/cache' for _,kw in calls)
    assert (tmp_path/'c2-prewarm.log').is_file()


def test_peer_free_p4_cache_change_invalidates_setup(monkeypatch):
    from shrike import paths
    monkeypatch.setattr(paths, 'selection', lambda: {'p4_cache': {'available_speed_levels':[1,2,3,4,5,6]}})
    monkeypatch.setattr(paths, 'current', lambda: {'p4_cache': {'available_speed_levels':[1,2,3,4,5]}})
    with pytest.raises(RuntimeError, match='stale'):
        paths.validate()


def test_peer_free_p4_cold_and_warm_are_distinct_comparison_conditions():
    from throughput_report import contract_mismatches
    warm = dict(protocol='pactor4', p4_cache=[{'available_speed_levels':[1,2,3,4,5,6]}])
    cold = dict(protocol='pactor4', p4_cache=[{'available_speed_levels':[1,2,3,4,5]}])
    assert contract_mismatches(warm, cold) == ['p4_cache']
    assert contract_mismatches(warm, dict(protocol='pactor3')) == []


def test_peer_free_p4_qualification_rejects_p3_only_and_failed_native_cases():
    import xml.etree.ElementTree as ET
    from shrike.qualification import validate_native_tests
    shared = ['test_every_tx_edge_is_a_deadline_and_unadmitted_work_blocks_time',
              'test_staged_uses_the_realtime_pcm_render', 'test_realtime_session_never_enters_staged_code',
              'test_fresh_processes_repeat_events_pcm_and_delivery']
    p4 = ['test_p4_self_pair_round_trip', 'test_saturating_sender_fixed_window',
          'test_idle_turns_resume_payload_and_caller_closes', 'test_every_native_long_round_fits_shared_queue',
          'test_native_short_and_chirp_rounds_fit_shared_queue',
          'test_cold_higher_cache_caps_the_ladder_without_construction',
          'test_p4_refusal_does_not_commit_a_proposal', 'test_p4_labels_cover_native_frame_types']
    cases = [ET.Element('testcase', name=n+'[fixture]') for n in shared]
    with pytest.raises(ValueError, match='incomplete'):
        validate_native_tests('pactor4', cases)
    cases += [ET.Element('testcase', name=n+'[fixture]') for n in p4]
    validate_native_tests('pactor4', cases)
    ET.SubElement(cases[-1], 'skipped')
    with pytest.raises(ValueError, match='incomplete'):
        validate_native_tests('pactor4', cases)


@pytest.mark.parametrize('shorten', [False, True])
def test_peer_free_p4_demand_covers_readers_and_rejects_shortened_high(monkeypatch, c2_native, tmp_path, shorten):
    from shrike import p4, paths, demand
    from throughput_demand import read_capture
    module, _ = c2_native
    Kind = module.p4turn.Kind
    monkeypatch.setattr(paths, 'imports', lambda: None)
    monkeypatch.setattr(p4, 'cache_state', lambda: {'available_speed_levels': [1,2,3,4,6,10,11]})
    module.spec = NS(Protocol=NS(PACTOR1=1, PACTOR3=3))
    module.pactor1 = NS(DATA_FIELD={100: 8, 200: 20})
    module.placement = NS(SPEED_PATHS={})
    module.p4turn.DATA_KINDS = (Kind.BODY, Kind.NORMAL, Kind.CHIRP, Kind.LONG)
    monkeypatch.setitem(sys.modules, 'hfmodem.shrike.arq', NS(State=NS(CONNECTED='connected'), ISS='iss'))
    class Runtime:
        def __init__(self, **kwargs):
            self.sample = 0
            self._pending = None
            a = NS(_outbuf=bytearray(), payload_ledger=NS(spans=None))
            def accept(blob):
                self.available = len(blob)
                self.factor = 2 if blob[:1] == b'\x1e' else 1
                a._outbuf = bytearray(len(blob)*self.factor)
                a.payload_ledger.spans = self.factor
                return True
            def take(count):
                self.native_round_demand = count
                consumed = count - (1 if shorten and self.available == 16384 else 0)
                consumed -= consumed % self.factor
                del a._outbuf[:consumed]
                self._pending = (NS(pcm=[1]*480),)
            a.on_host_data = accept
            a._start_next_packet = lambda **kw: take(24)
            self.ptc = NS(arq=a, _p1_field=lambda baud: None)
            turn = NS(long_level=None, normal_level=6)
            def data(at, kind):
                count = module.p4turn.LONG_BYTES[turn.long_level] if kind == Kind.LONG else {
                    Kind.BODY:31, Kind.NORMAL:40, Kind.CHIRP:22}[kind]
                turn._next = NS(kind=kind, level=turn.long_level)
                take(count)
            turn._data = data
            self.p4 = turn
        def _p4_drive(self):
            pass
    monkeypatch.setitem(sys.modules, 'hfmodem.shrike.staged_runtime', NS(StagedPactorRuntime=Runtime))
    monkeypatch.setattr(p4, 'component_runtime', Runtime)
    monkeypatch.setattr(demand, 'original_prefix', lambda factor, count: count//factor)
    path = tmp_path/'demand'
    if shorten:
        with pytest.raises(ValueError, match='shortened'):
            demand.measure('pactor4', path, dict(verified_commit='c'*40))
        assert not path.exists()
    else:
        receipt = demand.measure('pactor4', path, dict(verified_commit='c'*40))
        assert receipt['maximum_bytes'] == 3100
        assert receipt['capture']['sha256'] == receipt['replay']['sha256']
        header, rows = read_capture(receipt['capture']['path'])
        assert {(r['mode'], r['long'], r['turn']) for r in rows if r['mode'].startswith('p4')} == {
            ('p4-body', False, True), ('p4-normal', False, False), ('p4-chirp', True, False), ('p4-long', True, False)}
        assert header['levels'] == {'p1': [100, 200], 'p4-body': [0], 'p4-normal': [6], 'p4-chirp': [1],
                                    'p4-long': [2, 3, 4, 6, 10, 11]}
        assert {r['mode'] for r in rows} == {'p1','p4-body','p4-normal','p4-chirp','p4-long'}
        assert {r['level'] for r in rows if r['mode']=='p4-long'} == {2,3,4,6,10,11}
        assert all(r['consumed_original'] <= r['consumed_wire'] for r in rows)
