# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Synthetic admission and accounting tests; no native imports, builds or ps."""
import copy
import json

import pytest

from ardop.demand_capture import COVERAGE, SCHEMA, OriginalBytes, assess, cases, identity, interval
from interop_kit import sha256
from throughput_workload import HIGH


def read(offset, count, fresh=None, stage='TIMERS'):
    return dict(event='read', stage=stage, reader='fixture', offset=offset, bytes=count,
                fresh_bytes=count if fresh is None else fresh)


def row(case, bound=HIGH):
    partial = case['window'] == 'partial'
    count = 1 if partial else 100
    return dict(case=case, queue_bound=bound, available=1 if partial else bound,
                actual_mode=case['mode'], queue_origin=0, retained_ranges=[],
                consumed_original=count, native_capacity=131072, native_host_free=131072-bound,
                events=[read(0, count), dict(event='HOST', usable=True)])


@pytest.fixture
def capture(tmp_path, monkeypatch):
    import ardop.demand_inventory
    modes = [dict(id='0x48', kind='data', native_type=72, rung=0),
             dict(id='0x24', kind='control', native_type=36)]
    descriptor = dict(status='ready', surface='native-host-parser', bandwidths_hz=[500],
                      worker=dict(kind='ardop-pipe', clock_contract='staged-sample/1'),
                      calibration={}, source_receipt=dict(kit='ardopb', source_copy=str(tmp_path),
                                                         source='fixture', toolchain={}))
    monkeypatch.setattr(ardop.demand_inventory, 'inventory', lambda *args: copy.deepcopy(modes))
    header = dict(schema=SCHEMA, modes=modes, reference_bytes=65536, gaps=[],
                  build=dict(toolchain={}), provenance=identity(descriptor, 500, 'ardopb'),
                  controls=[dict(mode='0x24', consumed_original=0)])
    rows = [row(case, bound) for case in cases('ardopb', modes) for bound in (HIGH, 65536)]

    def save(header=header, rows=rows):
        data = '\n'.join(json.dumps(item, sort_keys=True) for item in (header, *rows))+'\n'
        paths = [tmp_path/name for name in ('first.jsonl', 'second.jsonl')]
        for path in paths:
            path.write_text(data)
        evidence = dict(protocol='ardop1', maximum_bytes=100, coverage=COVERAGE,
                        capture=dict(path=str(paths[0]), sha256=sha256(paths[0])),
                        replay=dict(path=str(paths[1]), sha256=sha256(paths[1])))
        return dict(modes=copy.deepcopy(modes), feeder=dict(native_round_demand=evidence))
    return descriptor, header, rows, save


def test_sum_all_readers_through_suspended_waits():
    r = row(dict(mode='0x48', state='fresh', pattern=0, window='full'))
    r.update(consumed_original=12000, events=[read(0, 4000, stage='HOST'),
             dict(event='yield', usable=False), read(4000, 4000, stage='COMPLETE'),
             dict(event='yield', usable=False), read(8000, 4000, stage='RX'),
             dict(event='HOST', usable=True)])
    assert interval(r) == (12000, 4000)
    r['events'][1]['usable'] = True
    with pytest.raises(ValueError, match='usable HOST'):
        interval(r)


def test_downshift_retry_and_ack_do_not_recount_original_bytes():
    meter = OriginalBytes([(0, 1000)])
    assert meter.read(0, 1000) == 0
    assert meter.read(0, 100) == 0
    assert meter.read(100, 500) == 0
    assert meter.read(600, 500) == 100
    r = row(dict(mode='0x48', state='ack', pattern=0, window='full'))
    r.update(queue_origin=100, retained_ranges=[[0, 1000]], consumed_original=100,
             events=[read(100, 500, 0), read(600, 500, 100), dict(event='HOST', usable=True)])
    assert interval(r) == (100, 500)
    r['events'][0]['fresh_bytes'] = 500
    with pytest.raises(ValueError, match='retransmission'):
        interval(r)


def test_complete_synthetic_matrix_and_admission_binding(capture):
    from throughput_admission import produce
    from throughput_demand import validate, defect
    descriptor, header, rows, save = capture
    assert assess(header, rows)['coverage'] == COVERAGE
    receipt = save()
    assert validate(receipt, descriptor, 500, 'ardop1') == []
    assert defect([receipt]*2, [descriptor]*2, 500, 'ardop1') is None
    receipt.update(fixtures=[], controls_mapping={'fixture': True})
    receipt['feeder']['retained_other_evidence'] = {'rate': 123}
    admitted = produce(receipt, descriptor, 500)
    assert admitted['feeder'] == receipt['feeder']


def test_capture_that_differs_from_its_review_is_refused_by_name(capture):
    from ardop.demand_capture import validate as validate_capture
    from throughput_demand import validate
    descriptor, header, rows, save = capture
    rows[0]['observed_differences'] = ['same-rung NAK resent at once']
    receipt = save()
    evidence = receipt['feeder']['native_round_demand']
    message = (f"capture differs from its review: {rows[0]['case']['mode']} {rows[0]['case']['window']}: "
               'same-rung NAK resent at once')
    assert validate_capture(evidence, descriptor, 500, receipt['modes']) == [message]
    evidence.update(coverage='differs-from-review', review_differences=assess(header, rows)['review_differences'])
    errors = validate(receipt, descriptor, 500, 'ardop1')
    assert message in errors and 'incomplete native round demand coverage' not in errors
    assert not any('incomplete native round capture' in e for e in errors)


@pytest.mark.parametrize('change', ['omitted', 'duplicate', 'mode', 'reference', 'control', 'capacity', 'space', 'host'])
def test_incomplete_or_invalid_matrix_cannot_pass(capture, change):
    _, header, rows, _ = capture
    if change == 'omitted':
        rows.pop()
    elif change == 'duplicate':
        rows.append(copy.deepcopy(rows[0]))
    elif change == 'mode':
        rows[0]['actual_mode'] = '0xff'
    elif change == 'reference':
        header['reference_bytes'] = HIGH
    elif change == 'control':
        header['controls'][0]['consumed_original'] = 1
    elif change == 'capacity':
        rows[0]['native_capacity'] = HIGH-1
    elif change == 'space':
        rows[0]['native_host_free'] = 0
    else:
        rows[0]['events'][-1]['usable'] = False
    try:
        result = assess(header, rows)
    except ValueError:
        return
    assert result['coverage'] != COVERAGE


def test_high_shortening_and_overflow_stay_harness_defects(capture):
    from throughput_demand import defect
    _, header, rows, _ = capture
    for r in rows:
        if r['case']['window'] == 'full':
            count = min(r['queue_bound'], HIGH+1)
            r.update(consumed_original=count, events=[read(0, count), dict(event='HOST', usable=True)])
    result = assess(header, rows)
    assert result['maximum_bytes'] == HIGH+1
    assert result['high_reference_differences']
    assert result['coverage'] == 'incomplete'
    assert result['reason_code'] == 'host-queue-demand-exceeded'
    assert defect([dict(feeder=dict(native_round_demand=result))]*2)[0] == 'host-queue-demand-exceeded'


@pytest.mark.parametrize('change', ['source', 'worker', 'setting', 'surface', 'modes', 'probe', 'capture', 'replay', 'maximum', 'build'])
def test_stale_or_rewrapped_capture_rejected(capture, change):
    from throughput_demand import validate
    from throughput_admission import produce
    descriptor, header, rows, save = capture
    receipt = save()
    if change == 'source':
        descriptor['source_receipt']['source'] = 'another source'
    elif change == 'worker':
        descriptor['worker']['new_build'] = True
    elif change == 'surface':
        descriptor['surface'] = 'core-session'
    elif change == 'modes':
        receipt['modes'].pop()
    elif change == 'probe':
        header['provenance']['probe_files']['round_demand.py'] = '0'*64
        receipt = save()
    elif change in ('capture', 'replay'):
        from pathlib import Path
        Path(receipt['feeder']['native_round_demand'][change]['path']).write_text('{}\n')
    elif change == 'maximum':
        receipt['feeder']['native_round_demand']['maximum_bytes'] = 1
    elif change == 'build':
        header['build']['toolchain'] = {'stale': True}
        receipt = save()
    setting = 200 if change == 'setting' else 500
    assert validate(receipt, descriptor, setting, 'ardop1')
    receipt.update(fixtures=[], controls_mapping={})
    with pytest.raises(ValueError):
        produce(receipt, descriptor, setting)


def test_native_inventory_is_rederived_not_supplied_by_manifest(capture, monkeypatch):
    import ardop.demand_inventory
    from throughput_demand import validate
    descriptor, _, _, save = capture
    monkeypatch.setattr(ardop.demand_inventory, 'inventory', lambda *args: [])
    assert 'native round source inventory differs' in validate(save(), descriptor, 500, 'ardop1')


@pytest.mark.parametrize('kit', ['ardopcf', 'ardopb'])
@pytest.mark.parametrize('bandwidth', [200, 500, 1000, 2000])
def test_source_inventory_parser_without_native_code(tmp_path, monkeypatch, kit, bandwidth):
    from ardop.demand_inventory import FILES, inventory
    path = tmp_path/FILES[kit]
    path.parent.mkdir(parents=True)
    if kit == 'besra':
        text = f'_DATA_LADDER: dict = {{{bandwidth}: ((0x48, 80), (0x40, None))}}'
    else:
        name = dict(ardopcf=f'DataModes{bandwidth}', ardopb=f'modes_{bandwidth}', m0lte=f'Modes{bandwidth}')[kit]
        text = f'byte {name}[] = {{0x48, 0x40}};' if kit != 'm0lte' else f'byte[] {name} = [0x48, 0x40];'
    path.write_text(text)
    if kit == 'ardopcf':
        (tmp_path/'src/common/ARDOPC.c').write_text('const short FrameSize[256] = {' + ','.join(['64']*256) + '};')
        monkeypatch.setattr('ardop.demand_inventory.ardopcf_controls', lambda root: [])
    modes = inventory(kit, bandwidth, tmp_path)
    assert [m['native_type'] for m in modes] == [72, 73, 64, 65]
    path.write_text(text.replace('0x40', '0x48'))
    with pytest.raises(ValueError, match='native ladder'):
        inventory(kit, bandwidth, tmp_path)


def test_cli_fresh_output_and_repeated_settings(tmp_path, monkeypatch):
    import ardop.round_demand as demand
    import throughput
    invoked = []
    def probe(kit, setting, directory):
        invoked.append((kit, setting, directory))
        return dict(protocol='ardop1', kit=kit, setting_hz=setting, coverage='incomplete',
                    maximum_bytes=None, reason_code='native-round-demand-unverified')
    monkeypatch.setattr(demand, 'probe', probe)
    argv = ['demand', '--protocol', 'ardop1', '--kit', 'ardopcf', '--bandwidth', '200',
            '--bandwidth', '500', '--out', str(tmp_path/'fresh')]
    assert throughput.main(argv) == 2
    assert [s for _, s, _ in invoked] == [200, 500]
    with pytest.raises(FileExistsError):
        throughput.main(argv)
    with pytest.raises(SystemExit):
        throughput.main(argv[:-1]+[str(tmp_path/'duplicate'), '--bandwidth', '200'])
    assert not (tmp_path/'duplicate').exists()


def test_unavailable_kit_writes_incomplete_receipt(tmp_path, monkeypatch):
    import sweep_backends
    from ardop.round_demand import probe
    def unavailable(*args):
        raise RuntimeError('missing build')
    monkeypatch.setattr(sweep_backends, 'resolve', unavailable)
    result = probe('ardopb', 500, tmp_path/'probe')
    assert result['maximum_bytes'] is None and result['coverage'] == 'incomplete'
    assert 'missing build' in result['error']
    assert all((tmp_path/'probe'/p).exists() for p in ('first.jsonl', 'second.jsonl', 'round-demand.json'))


def ardopb_queue_source(root, capacity):
    shell = root/'shell'
    shell.mkdir(parents=True, exist_ok=True)
    (shell/'runtime.h').write_text(f'uint8_t tx_queue[{capacity}];\n')
    (shell/'runtime.c').write_text('rt->link.tx_data = rt->tx_queue;\n'
                                   'rt->link.tx_cap = sizeof(rt->tx_queue);\n')


def test_ardopb_native_capacity_and_wiring(tmp_path):
    from ardop.round_demand import ardopb_native_capacity
    ardopb_queue_source(tmp_path, HIGH)
    assert ardopb_native_capacity(tmp_path) == HIGH
    ardopb_queue_source(tmp_path, 32768)
    assert ardopb_native_capacity(tmp_path) == 32768
    (tmp_path/'shell/runtime.c').write_text('rt->link.tx_cap = 32768;\n')
    with pytest.raises(ValueError, match='tx_cap wiring'):
        ardopb_native_capacity(tmp_path)


def test_ardopb_capacity_blocker_receipt_before_build(tmp_path, monkeypatch):
    import ardop.round_demand as demand
    import sweep_backends
    ardopb_queue_source(tmp_path, HIGH)
    descriptor = dict(status='ready', surface='native-host-parser',
                      source_receipt=dict(source_copy=str(tmp_path), build='pinned-fixture'),
                      worker={}, calibration={})
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *args: descriptor)
    def unexpected(*args):
        raise AssertionError('inventory or build ran before capacity gate')
    monkeypatch.setattr(demand, 'inventory', unexpected)
    monkeypatch.setattr(demand, 'build_probe', unexpected)
    result = demand.probe('ardopb', 500, tmp_path/'blocked')
    assert result == json.loads((tmp_path/'blocked/round-demand.json').read_text())
    assert result['coverage'] == 'incomplete'
    assert result['reason_code'] == 'native-round-demand-unverified'
    assert result['maximum_bytes'] is result['reference_bytes'] is None
    assert result['native_capacity'] == HIGH
    assert 'error' not in result
    assert result['provenance']['binding']['source_build_sha256']
    assert len(result['gaps']) == 1
    assert all(part in result['gaps'][0] for part in
               ('shell/runtime.h:110', 'shell/runtime.c:282-283', 'equals HIGH',
                'no larger reference queue is admissible', 'no free native HOST space'))
    assert not (tmp_path/'blocked/first.jsonl').exists()


@pytest.mark.parametrize('kit', ['ardopb'])
def test_partial_native_driver_cannot_issue_complete_coverage(capture, tmp_path, monkeypatch, kit):
    import ardop.round_demand as demand
    import sweep_backends
    descriptor, header, _, _ = capture
    descriptor['source_receipt']['kit'] = kit
    ardopb_queue_source(tmp_path, 131072)
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *args: descriptor)
    monkeypatch.setattr(demand, 'inventory', lambda *args: header['modes'])
    monkeypatch.setattr(demand, 'build_probe', lambda *args: (['fixture'], {'toolchain': {}}))
    def execute(argv, setting, mode, available, pattern, block, recording, *, directory):
        count = min(available, 100)
        return dict(actual_mode=f'0x{mode:02x}', consumed_original=count,
                    retained_ranges=[], queue_origin=0, pcm_hash='fixture', retained=count,
                    waits=1, native_capacity=131072, native_host_free=131072-available,
                    events=([read(0, count)] if recording else [])+[dict(event='HOST', usable=True)])
    monkeypatch.setattr(demand, 'execute_case', execute)
    result = demand.probe(kit, 500, tmp_path/'generated')
    assert 'error' not in result, result
    assert result['maximum_bytes'] == 100
    assert result['coverage'] == 'incomplete'
    assert result['reason_code'] == 'native-round-demand-unverified'
    assert result['missing_cases'] and result['gaps']
    assert result['capture']['sha256'] == result['replay']['sha256']
    assert result['reference_bytes'] == 131071
    assert result['native_capacity'] == 131072


@pytest.mark.parametrize('malformed', ['null\n', '[]\n', '{}\n', '', 'not JSON\n'])
def test_malformed_capture_is_refusal(capture, malformed):
    from pathlib import Path
    from throughput_demand import validate
    descriptor, _, _, save = capture
    receipt = save()
    evidence = receipt['feeder']['native_round_demand']
    path = Path(evidence['capture']['path'])
    path.write_text(malformed)
    evidence['capture']['sha256'] = sha256(path)
    assert any('invalid native round capture' in e for e in validate(receipt, descriptor, 500, 'ardop1'))


@pytest.mark.parametrize('missing', [True, False])
def test_observe_rejects_missing_or_stale_capture_before_spawn(capture, tmp_path, monkeypatch, missing):
    import sweep_backends
    import throughput_runner
    from throughput_plan import build_plans
    descriptor, _, _, save = capture
    descriptor['reason'] = None
    receipt = save()
    if not missing:
        receipt['feeder']['native_round_demand']['maximum_bytes'] = 1
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *args, **kwargs: copy.deepcopy(descriptor))
    plans = build_plans('throughput-hf/1', [dict(protocol='ardop1', stations=['ardopcf'],
                        pairs=[['ardopcf', 'ardopcf']], bandwidths_hz=[500])],
                        disk_budget=70000000000, root_seed='0'*32, full=True, smoke=True, smoke_cells=1,
                        admissions={} if missing else {'ardop1:ardopcf:500': receipt})
    monkeypatch.setattr(throughput_runner, 'endpoint_class', lambda *a: pytest.fail('must reject before spawn'))
    result = throughput_runner.observe(plans['plans'][0]['cells'][0], tmp_path, 'fixture')
    assert result['infrastructure_status'] == 'harness-defect'
    assert result['reason_code'] == 'native-round-demand-unverified'


def trace_read(offset, count, fresh=None, *, pattern=0, triggered=True, mode='0x48', stage='RX'):
    from ardop.demand_capture import original_payload
    return dict(read(offset, count, fresh, stage), payload_hex=original_payload(offset, count, pattern).hex(),
                triggered=triggered, mode=mode)


def host_event(admitted, queue, added=0, usable=True, capacity=100000):
    return dict(event='HOST', usable=usable, admitted=admitted, queue=queue, added=added,
                native_free=capacity-queue+added if usable else 0, at=0)


def trace_row(events, maximum, *, retained=(), bound=100, origin=0, pattern=0):
    return dict(trace_version=2, case=dict(pattern=pattern, mode='0x48'), queue_bound=bound,
                available=bound, initial_admitted=origin+bound, queue_origin=origin,
                retained_ranges=list(retained), events=events, consumed_original=maximum,
                triggered_consumed=maximum, native_capacity=100000, native_host_free=100000-bound)


def test_trace_maximum_over_multiple_host_intervals():
    r = trace_row([host_event(100, 100), trace_read(0, 20), host_event(100, 100),
                   trace_read(0, 30, 10), host_event(100, 100)], 20)
    from ardop.demand_capture import trace_intervals
    assert trace_intervals(r)['totals'] == [20, 10]
    assert interval(r) == (20, 30)
    r['triggered_consumed'] = 10
    with pytest.raises(ValueError, match='triggered'):
        interval(r)


def test_trace_multi_read_sum_and_unusable_host():
    r = trace_row([host_event(100, 100), trace_read(0, 20),
                   dict(event='retire', stage='RX', offset=0, bytes=20),
                   host_event(100, 80, usable=False), trace_read(20, 20, stage='TX-COMPLETE'),
                   host_event(120, 100, added=20)], 40)
    assert interval(r) == (40, 20)
    r['events'][3]['usable'] = True
    with pytest.raises(ValueError, match='refill|free|admit'):
        interval(r)


def test_trace_retained_reread_nak_up_and_ack_retirement():
    r = trace_row([host_event(100, 100), trace_read(0, 10, 0), trace_read(0, 30, 10),
                   dict(event='retire', stage='RX', offset=0, bytes=30),
                   trace_read(30, 40, 40), host_event(130, 100, added=30)], 50, retained=[(0, 20)])
    assert interval(r) == (50, 40)
    r['events'][2]['fresh_bytes'] = 30
    with pytest.raises(ValueError, match='retransmission'):
        interval(r)


@pytest.mark.parametrize('change', ['payload', 'offset', 'refill', 'retained', 'free'])
def test_trace_payload_offsets_and_host_ledger_fail_closed(change):
    r = trace_row([host_event(100, 100), trace_read(0, 20), host_event(100, 100)], 20)
    if change == 'payload':
        r['events'][1]['payload_hex'] = '00'*20
    elif change == 'offset':
        r['events'][1]['offset'] = 1
    elif change == 'refill':
        r['events'][-1]['added'] = 1
    elif change == 'retained':
        r['retained_ranges'] = [(95, 10)]
    else:
        r['events'][-1]['native_free'] = 0
    with pytest.raises(ValueError):
        interval(r)


def test_trace_control_only_interval_requires_zero_reads():
    r = trace_row([host_event(100, 100), trace_read(0, 20),
                   dict(event='TX', stage='RX', kind='control', mode='0x24'), host_event(100, 100)], 20)
    with pytest.raises(ValueError, match='control-only'):
        interval(r)


@pytest.fixture
def cf_matrix():
    from ardop.demand_audit import pinned_audit
    from ardop.demand_matrix import declaration, ZERO_ENTRIES
    modes = [dict(id=f'0x{ft:02x}', native_type=ft, kind='data', rung=rung)
             for rung, base in enumerate((0x48, 0x40, 0x46)) for ft in (base, base+1)]
    for mode in modes:
        mode['setup_frame_bytes'] = {0x48: 16, 0x40: 64, 0x46: 128}[mode['native_type'] & ~1]
    modes.append(dict(id='0x24', native_type=36, kind='control'))
    matrix = declaration('ardopcf', modes)
    header = dict(schema=SCHEMA, modes=modes, reference_bytes=65536, gaps=[], matrix=matrix,
                  provenance=dict(kit='ardopcf'), controls=[dict(mode='0x24', consumed_original=0)])
    audit = pinned_audit()
    header['source_audit'] = dict(schema=audit['schema'], complete=True, files=audit['files'],
                                references=[{k: r[k] for k in ('file', 'line', 'sha256')}
                                            for r in audit['references']])
    capacities = {0x48: 16, 0x40: 64, 0x46: 128}
    rows = []
    for case in matrix['cases']:
        prior = capacities[int(case['from_mode'], 16) & ~1] if case['from_mode'] else 0
        bound = prior+1 if case['window'] == 'partial' else case['bound']
        cap = capacities[int(case['mode'], 16) & ~1]
        offset = prior if case['entry'].startswith('ack') else 0
        events = [host_event(bound, bound),
                  dict(event='TX', kind='control', mode='0x24', stage='RX'), host_event(bound, bound)]
        if offset:
            events.append(dict(event='retire', offset=0, bytes=offset, stage='RX'))
        count = min(cap, bound-offset)
        fresh = max(0, offset+count-prior)
        if case['entry'] in ZERO_ENTRIES:
            fresh = 0
        else:
            events += [trace_read(offset, count, fresh, pattern=case['pattern'], mode=case['mode']),
                       dict(event='TX', kind='data', mode=case['mode'], stage='RX')]
        events.append(host_event(bound+offset, bound, added=offset))
        r = trace_row(events, fresh, bound=bound, retained=[(0, prior)] if prior else [])
        r.update(case=case, actual_mode=case['mode'])
        if case['entry'] == 'completion':
            r['events'] = [host_event(bound, bound),
                           dict(event='retire', offset=0, bytes=bound, stage='RX'),
                           dict(event='TX', kind='control', mode='0x24', stage='RX'),
                           host_event(bound, 0)]
            r.update(final_state='IDLE', reads=0, native_host_free=100000)
        rows.append(r)
    return header, rows


def test_declared_ardopcf_matrix_exactly_matches(cf_matrix):
    header, rows = cf_matrix
    assert assess(header, rows)['coverage'] == COVERAGE
    assert not any(c['case']['entry'] == 'nak-up' for c in header['matrix']['unreachable'] if 'case' in c
                   and c['case']['from_mode'] is not None and c['case']['window'] == 'partial')
    assert any(c.get('case', {}).get('entry') == 'ack-up' and c['case']['window'] == 'partial'
               for c in header['matrix']['unreachable'])


@pytest.mark.parametrize('change', ['omitted', 'undeclared', 'duplicate', 'actual_mode', 'matrix'])
def test_declared_ardopcf_matrix_rejects_changes(cf_matrix, change):
    header, rows = cf_matrix
    if change == 'omitted':
        rows.pop()
    elif change == 'undeclared':
        rows[0]['case'] = dict(rows[0]['case'], entry='fictional')
    elif change == 'duplicate':
        rows.append(copy.deepcopy(rows[0]))
    elif change == 'actual_mode':
        rows[0]['actual_mode'] = '0x00'
    else:
        header['matrix']['cases'].pop()
    try:
        result = assess(header, rows)
    except ValueError:
        return
    assert result['coverage'] == 'incomplete'
    assert result['missing_cases']


def test_ardopcf_high_reference_difference(cf_matrix):
    header, rows = cf_matrix
    target = next(r for r in rows if r['case']['entry'] == 'idle-resume' and r['case']['window'] == 'reference')
    event = next(e for e in target['events'] if e['event'] == 'read')
    n = event['bytes']-1
    event.update(trace_read(0, n, pattern=target['case']['pattern'], mode=target['case']['mode']))
    target.update(consumed_original=n, triggered_consumed=n)
    result = assess(header, rows)
    assert result['reason_code'] == 'host-queue-round-shortened'


def test_ardopcf_control_zero_proof_requires_source_audit(cf_matrix):
    header, rows = cf_matrix
    for r in rows:
        r['events'] = [e for e in r['events'] if e.get('kind') != 'control']
    result = assess(header, rows)
    assert result['coverage'] == COVERAGE
    del header['source_audit']
    result = assess(header, rows)
    assert result['coverage'] == 'incomplete'
    assert 'native queue reference audit is incomplete' in result['gaps']


def test_descriptor_does_not_invent_control_inventory():
    from ardop.demand_inventory import control_inventory
    assert control_inventory({}) == []
    assert control_inventory(dict(modes=[dict(id='0x24', kind='control')])) == [
        dict(id='0x24', kind='control', native_type=36)]


def test_ardopcf_capture_neutrality_block_perturbation_and_replay(cf_matrix, tmp_path, monkeypatch):
    import ardop.round_demand as demand
    header, rows = cf_matrix
    header['setting_hz'] = 500
    by_case = {json.dumps(r['case'], sort_keys=True): r for r in rows}
    calls = []

    def execute(argv, setting, mode, available, pattern, block, recording, *, directory, case):
        calls.append((json.dumps(case, sort_keys=True), block, recording))
        r = copy.deepcopy(by_case[json.dumps(case, sort_keys=True)])
        r.pop('case')
        r.update(pcm_hash='pcm', state_hash='state', tx_count=2)
        if not recording:
            r['events'] = []
        if block == 127:
            for e in r['events']:
                if 'at' in e:
                    e['at'] += 127
            r['state_hash'] = 'timing may differ'
        return r

    monkeypatch.setattr(demand, 'execute_case', execute)
    first = demand.capture(['fixture'], header, tmp_path/'first')
    demand.capture(['fixture'], header, tmp_path/'second')
    assert first
    assert (tmp_path/'first').read_bytes() == (tmp_path/'second').read_bytes()
    for case in by_case:
        assert [(block, recording) for key, block, recording in calls if key == case] == [
            (120, True), (120, False), (127, True)]*2


@pytest.mark.parametrize('changed', ['baseline', 'perturbed'])
def test_ardopcf_capture_rejects_changed_native_pcm(cf_matrix, tmp_path, monkeypatch, changed):
    import ardop.round_demand as demand
    header, rows = cf_matrix
    header['setting_hz'] = 500
    first = rows[0]
    header['matrix']['cases'] = [first['case']]

    def execute(argv, setting, mode, available, pattern, block, recording, *, directory, case):
        r = copy.deepcopy(first)
        r.pop('case')
        r.update(pcm_hash='bad' if (changed == 'baseline' and not recording) or
                 (changed == 'perturbed' and block == 127) else 'pcm', state_hash='state', tx_count=1)
        if not recording:
            r['events'] = []
        return r

    monkeypatch.setattr(demand, 'execute_case', execute)
    with pytest.raises(ValueError, match='PCM|observation'):
        demand.capture(['fixture'], header, tmp_path/'capture')


def test_probe_files_do_not_stale_runtime_adapter():
    from ardop.demand_capture import probe_identity
    from ardop.sources import adapter_identity
    probe, adapter = probe_identity(), adapter_identity()
    assert 'demand_matrix.py' in probe
    assert 'demand_audit.py' in probe
    assert 'ardopcf/demand_allowlist.json' in probe
    assert not probe.keys() & adapter.keys()


def test_completion_only_final_window_and_explicit_self_reference(cf_matrix):
    header, rows = cf_matrix
    final = [r for r in rows if r['case']['entry'] == 'completion']
    assert len(final) == 2*sum(m['kind'] == 'data' for m in header['modes'])
    assert {r['case']['window'] for r in final} == {'final'}
    assert all(r['available'] == sum(n for _, n in r['retained_ranges']) for r in final)
    assert not any(u.get('case', {}).get('entry') == 'completion' for u in header['matrix']['unreachable'])
    result = assess(header, rows)
    assert result['coverage'] == COVERAGE
    assert result['high_reference_self_comparisons'] == [r['case'] for r in final]


@pytest.mark.parametrize('change', ['refill', 'state', 'retained', 'read', 'pending', 'host'])
def test_final_completion_refuses_invalid_end(cf_matrix, change):
    header, rows = cf_matrix
    r = next(r for r in rows if r['case']['entry'] == 'completion')
    if change == 'refill':
        r['events'][-1] = host_event(2*r['available'], r['available'], added=r['available'])
    elif change == 'state':
        r['final_state'] = 'ISS'
    elif change == 'retained':
        r['retained_ranges'][0] = (0, r['available']-1)
    elif change == 'read':
        r['events'].insert(1, trace_read(0, r['available'], 0, mode=r['case']['mode']))
    elif change == 'pending':
        r['events'] = [host_event(r['available'], r['available'])]*2
        r['native_host_free'] -= r['available']
    else:
        r['events'][-1]['usable'] = False
    with pytest.raises(ValueError):
        assess(header, rows)


@pytest.mark.parametrize('change', ['complete', 'line', 'hash', 'file', 'omission'])
def test_control_audit_header_cannot_be_forged(cf_matrix, change):
    header, rows = cf_matrix
    audit = header['source_audit']
    if change == 'complete':
        audit['complete'] = False
    elif change == 'file':
        audit['files']['new.c'] = '0'*64
    elif change == 'omission':
        audit['references'].pop()
    else:
        audit['references'][0]['line' if change == 'line' else 'sha256'] = 0
    assert assess(header, rows)['coverage'] == 'incomplete'


@pytest.fixture
def audit_source(tmp_path, monkeypatch):
    import hashlib
    import ardop.demand_audit as audit
    path = tmp_path/'queue.c'
    path.write_text('extern int bytDataToSendLength;\nvoid control(void) {}\n')
    pinned = dict(schema='hfinterop.ardopcf-queue-audit/1', files={'queue.c': sha256(path)},
                  references=[dict(file='queue.c', line=1,
                                   sha256=hashlib.sha256(path.read_bytes().splitlines()[0]).hexdigest())])
    monkeypatch.setattr(audit, 'pinned_audit', lambda: copy.deepcopy(pinned))
    assert audit.audit_complete(audit.source_audit(tmp_path))
    return tmp_path, path


@pytest.mark.parametrize('change', ['new_file', 'new_reference', 'changed_line', 'removed', 'guard'])
def test_queue_audit_scans_all_sources_and_pins_control_flow(audit_source, change):
    from ardop.demand_audit import source_audit, audit_complete
    root, path = audit_source
    if change == 'new_file':
        (root/'new.h').write_text('int reader(void) { return bytDataToSend[0]; }\n')
    elif change == 'new_reference':
        path.write_text(path.read_text()+'// bytDataToSend\n')
    elif change == 'changed_line':
        path.write_text(path.read_text().replace('extern int', 'int'))
    elif change == 'removed':
        path.write_text('void control(void) {}\n')
    else:
        path.write_text(path.read_text().replace('control', 'data'))
    result = source_audit(root)
    assert result['complete'] is False and not audit_complete(result)


def test_probe_audit_failure_preserves_header_without_build(audit_source, tmp_path, monkeypatch):
    import ardop.round_demand as demand
    root, path = audit_source
    path.write_text(path.read_text()+'int new_reader(void) { return bytDataToSend[0]; }\n')
    monkeypatch.setattr('sweep_backends.resolve', lambda *args: dict(
        status='ready', source_receipt=dict(source_copy=str(root))))
    monkeypatch.setattr(demand, 'build_probe', lambda *args: pytest.fail('must fail before build'))
    result = demand.probe('ardopcf', 500, tmp_path/'failed-probe')
    assert result['coverage'] == 'incomplete' and 'audit is incomplete' in result['error']
    header = json.loads((tmp_path/'failed-probe/first.jsonl').read_text())
    assert header['source_audit']['complete'] is False
    assert len(header['source_audit']['references']) == 2


def test_ardopcf_demand_only_and_waveform_admissions_agree(cf_matrix, tmp_path, monkeypatch):
    from ardop.demand_capture import validate
    from throughput_admission import produce
    header, rows = cf_matrix
    descriptor = dict(status='ready', surface='native-host-parser', bandwidths_hz=[500],
                      worker=dict(kind='ardop-pipe', clock_contract='staged-sample/1'),
                      calibration={}, source_receipt=dict(kit='ardopcf', source_copy=str(tmp_path),
                                                         source='fixture', toolchain={}))
    header.update(provenance=identity(descriptor, 500, 'ardopcf'), build=dict(toolchain={}))
    monkeypatch.setattr('ardop.demand_inventory.inventory', lambda *args: copy.deepcopy(header['modes']))
    monkeypatch.setattr('ardop.demand_audit.source_audit', lambda *args: copy.deepcopy(header['source_audit']))
    paths = [tmp_path/name for name in ('first.jsonl', 'second.jsonl')]
    for path in paths:
        path.write_text('\n'.join(json.dumps(x, sort_keys=True) for x in (header, *rows))+'\n')
    evidence = dict(protocol='ardop1', **assess(header, rows),
                    capture=dict(path=str(paths[0]), sha256=sha256(paths[0])),
                    replay=dict(path=str(paths[1]), sha256=sha256(paths[1])))
    admission = dict(modes=header['modes'], feeder=dict(native_round_demand=evidence))
    assert validate(evidence, descriptor, 500, admission['modes']) == []
    # Waveform manifests can omit probe-only rung/setup metadata. All id/kind
    # pairs (including every control quality code) must still match exactly.
    manifest = dict(admission, modes=[dict(id=m['id'], kind=m['kind']) for m in header['modes']],
                    fixtures=[], controls_mapping={})
    assert produce(manifest, descriptor, 500)['modes'] == manifest['modes']
    manifest['modes'] = [m for m in manifest['modes'] if m['kind'] == 'data']
    with pytest.raises(ValueError, match='enabled TX inventory'):
        produce(manifest, descriptor, 500)
    changed = copy.deepcopy(header['source_audit'])
    changed['complete'] = False
    monkeypatch.setattr('ardop.demand_audit.source_audit', lambda *args: changed)
    assert 'native queue reference source audit differs' in validate(evidence, descriptor, 500, admission['modes'])


@pytest.mark.parametrize('setting', [200, 500, 1000, 2000])
def test_source_control_inventory_includes_all_quality_and_bandwidth_codes(tmp_path, monkeypatch, setting):
    from ardop.demand_inventory import inventory
    names = dict(DataNAKmin=0, DataNAKmax=31, DataACKmin=224, DataACKmax=255,
                 BREAK=35, IDLEFRAME=36, DISCFRAME=41, END=44, ConRejBusy=45, ConRejBW=46,
                 IDFRAME=48, PINGACK=61, PING=62, ConAckmin=57, ConAckmax=60)
    requests = [f'ConReq{bw}{suffix}' for suffix in ('M', 'F') for bw in (200, 500, 1000, 2000)]
    acks = [f'ConAck{bw}' for bw in (200, 500, 1000, 2000)]
    names.update(zip(requests, range(49, 57)))
    names.update(zip(acks, range(57, 61)))
    short = ('BREAK', 'IDLEFRAME', 'DISCFRAME', 'END', 'ConRejBusy', 'ConRejBW')
    source = tmp_path/'src/common'
    source.mkdir(parents=True)
    (source/'ARDOPC.h').write_text(''.join(f'#define {name} 0x{ft:02X}\n' for name, ft in names.items()))
    (source/'ARQ.c').write_text(f'int DataModes{setting}[] = {{0x48,0x40}};')
    (source/'ARDOPC.c').write_text(
        'const short FrameSize[256] = {'+','.join(['64']*256)+'};\nBOOL FrameInfo() {\n'+
        '\n'.join(f'case {name}:' for name in (*short, 'IDFRAME', *requests, *acks, 'PING', 'PINGACK'))+
        '\n// 1 Carrier Data modes\n}\nint EncodeARQConRequest() {\n'+
        '\n'.join(f'bytReturn[0] = {name};' for name in requests)+'\n}\nint EncodePing() {}\n')
    (source/'txframe.c').write_text('\n'.join(f'Encode4FSKControl({name}, session, out);' for name in short))
    files = {p.relative_to(tmp_path).as_posix(): sha256(p) for p in source.iterdir()}
    monkeypatch.setattr('ardop.demand_audit.pinned_audit', lambda: dict(files=files))
    modes = inventory('ardopcf', setting, tmp_path)
    assert [m['native_type'] for m in modes if m['kind'] == 'data'] == [72, 73, 64, 65]
    controls = [m['native_type'] for m in modes if m['kind'] == 'control']
    assert controls == [*range(32), 35, 36, 41, 44, 45, 46, *range(48, 63), *range(224, 256)]
    assert len(controls) == 85
    (source/'txframe.c').write_text('changed dispatch\n')
    with pytest.raises(ValueError, match='control inventory source differs'):
        inventory('ardopcf', setting, tmp_path)


def test_ardopcf_probe_promotes_only_audited_complete_replays(cf_matrix, tmp_path, monkeypatch):
    import ardop.round_demand as demand
    header, rows = cf_matrix
    descriptor = dict(status='ready', surface='native-host-parser', worker={}, calibration={},
                      source_receipt=dict(kit='ardopcf', source_copy=str(tmp_path), toolchain={}))
    monkeypatch.setattr('sweep_backends.resolve', lambda *args: descriptor)
    monkeypatch.setattr(demand, 'source_audit', lambda *args: header['source_audit'])
    monkeypatch.setattr(demand, 'inventory', lambda *args: header['modes'])
    monkeypatch.setattr(demand, 'build_probe', lambda *args: (['fixture'], dict(toolchain={})))
    def capture(argv, actual_header, path):
        assert actual_header['gaps'] == []
        assert actual_header['modes'] == header['modes']
        path.write_text('\n'.join(json.dumps(x, sort_keys=True) for x in (actual_header, *rows))+'\n')
        return rows
    monkeypatch.setattr(demand, 'capture', capture)
    result = demand.probe('ardopcf', 500, tmp_path/'complete')
    assert result['coverage'] == COVERAGE and result['reason_code'] is None
    assert result['capture']['sha256'] == result['replay']['sha256']
    assert result['high_reference_self_comparisons']
