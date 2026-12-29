# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""hfmodem round demand from synthetic captures; only the last test runs a pipe."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from interop_kit import sha256
import single_impl.hfmodem_demand as demand
from single_impl.hfmodem_demand import (CELL_SEND_BYTES, COVERAGE, KEYING_CAP, NO_ROUNDS, PAYLOAD_BYTES,
                                         REFERENCE, SCHEMA, SEND_BYTES, Watch, reaches, validate)
from throughput_checks import admissible_comparison_rows  # noqa: F401
from throughput_demand import defect
from throughput_workload import CHUNK, HIGH

KIT = 'hfmodem-aether'
WIDTHS = ('500', '2300')
IMPLEMENTATION = dict(selection='own-commit', release=None, commit='a'*40, label='hfmodem own commit '+'a'*40)
ARGV = ['python', 'hfmodem_station.py', KIT, 'native', '{bandwidth_hz}']
ENABLED = [dict(id='d1', kind='data'), dict(id='c1', kind='control')]
CAP = KEYING_CAP
EMPTY = dict(pending=0, admitted=0)


def keying(sample, before, after, *rounds, endpoint='A', frame=320):
    return dict(endpoint=endpoint, sample=sample, before=before, after=after,
                lines=['PTT ON', *(f'ROUND {sample} {mode} {taken} {frame}' for mode, taken in rounds)])


def probe_rows(width, bound, sizes=(300,), hold='d1', end=None, receiver=('c1', 0), label='declared', queue=None):
    """A held probe fed as the bench's feeder feeds it: a declared probe in whole SENDs up to the
    bound, an undeclared one to the bound exactly. It starts from `queue` when given; each round
    takes its size, then the feeder refills. Station B keys once."""
    send = SEND_BYTES if label == 'declared' else 1
    pending = admitted = bound - bound % send if queue is None else queue
    rows = [dict(endpoint='A', sample=48000, before=EMPTY, after=dict(pending=pending, admitted=admitted), lines=[])]
    for index, size in enumerate(sizes):
        assert size <= pending, 'a round cannot take more than is queued'
        sample = 96000*(index+1)
        full = dict(pending=pending, admitted=admitted)
        pending -= size
        drained = dict(pending=pending, admitted=admitted)
        rows.append(keying(sample, full, drained, (hold, size)))
        if refill := (bound - pending) // send * send:
            pending, admitted = pending+refill, admitted+refill
            rows.append(dict(endpoint='A', sample=sample+48000, before=drained,
                             after=dict(pending=pending, admitted=admitted), lines=[]))
    rows.append(keying(144000, EMPTY, EMPTY, receiver, endpoint='B', frame=40))
    probe = dict(width=width, hold=hold, bound=bound, label=label)
    return [dict(probe, **row) for row in rows] + [dict(probe, end=end)]


def all_rows(labels=('declared',), **changes):
    return [row for width in WIDTHS for bound in (HIGH, REFERENCE) for label in labels
            for row in probe_rows(width, bound, label=label,
                                  **changes.get(f'{width}/{bound}/{label}', changes.get(f'{width}/{bound}', {})))]


def indices(rows, width='500', bound=HIGH):
    """One probe's row indices: [fill, (key, refill?)*n, B key, end]."""
    return [i for i, row in enumerate(rows) if (row['width'], row['bound']) == (width, bound)]


@pytest.fixture
def capture(tmp_path):
    descriptor = dict(worker=dict(kind='staged-pipe', clock_contract='staged-sample/1', argv=ARGV),
                      source_receipt=dict(schema='hfinterop.hfmodem-kit/1', kit=KIT, implementation=IMPLEMENTATION))
    header = dict(schema=SCHEMA, kit=KIT, implementation=IMPLEMENTATION, station_argv=ARGV, refusals={},
                  compression=dict.fromkeys(WIDTHS, 'OFF'),
                  modes={width: ['d1 data 300', 'c1 control', 'compression none'] for width in WIDTHS})

    def save(header=header, rows=None, replay=None, maximum=300, kit=KIT, compression='OFF'):
        rows = all_rows() if rows is None else rows
        data = '\n'.join(json.dumps(item, sort_keys=True) for item in (header, *rows))+'\n'
        first, second = tmp_path/'capture.jsonl', tmp_path/'replay.jsonl'
        first.write_text(data)
        second.write_text(data if replay is None else replay)
        evidence = dict(kit=kit, maximum_bytes=maximum, coverage=COVERAGE, compression=compression,
                        capture=dict(path=str(first), sha256=sha256(first)),
                        replay=dict(path=str(second), sha256=sha256(second)))
        return dict(modes=copy.deepcopy(ENABLED), feeder=dict(native_round_demand=evidence))
    return descriptor, copy.deepcopy(header), all_rows(), save


def errors(descriptor, receipt, setting=500, compression='OFF'):
    return validate(receipt['feeder']['native_round_demand'], descriptor, setting, receipt.get('modes'), compression)


def test_clean_capture_passes_and_admits(capture):
    descriptor, header, rows, save = capture
    receipt = save()
    assert errors(descriptor, receipt) == []
    assert defect([receipt, receipt], [descriptor, descriptor], 500, compression='OFF') is None


def test_round_host_bytes_must_equal_pending_drop(capture):
    descriptor, header, rows, save = capture
    rows[1]['lines'][1] = 'ROUND 96000 d1 299 320'
    assert ('ROUND host bytes differ from the pending drop since the previous keying'
            in errors(descriptor, save(rows=rows)))


def test_bytes_may_leave_before_the_keying_request(capture):
    descriptor, header, rows, save = capture
    key = rows[1]
    rows[1:2] = [dict(key, lines=[]), dict(key, before=key['after'])]
    assert errors(descriptor, save(rows=rows)) == []


def test_pending_cannot_fall_without_a_later_round(capture):
    descriptor, header, rows, save = capture
    last = indices(rows)[-3]
    after = rows[last]['after']
    rows.insert(last+1, dict(rows[last], lines=[], before=after, after=dict(after, pending=after['pending']-100)))
    assert 'host pending fell without a ROUND' in errors(descriptor, save(rows=rows))


def test_pending_cannot_rise_without_admission(capture):
    descriptor, header, rows, save = capture
    rows[0]['after'] = rows[1]['before'] = dict(pending=400, admitted=300)
    rows[1]['after'] = dict(pending=100, admitted=300)
    assert 'host pending rose without admission' in errors(descriptor, save(rows=rows))


def test_ledger_rows_must_be_continuous(capture):
    descriptor, header, rows, save = capture
    del rows[0]
    assert 'FLOW ledger is not continuous' in errors(descriptor, save(rows=rows))


@pytest.mark.parametrize('lines', [['ROUND 144000 c1 0 12'], ['PTT ON'], ['PTT ON', 'PTT ON', 'ROUND 144000 c1 0 12']])
def test_a_keying_has_exactly_one_ptt_on_and_its_round(capture, lines):
    descriptor, header, rows, save = capture
    rows[indices(rows)[-2]]['lines'] = lines
    assert 'a keying needs exactly one PTT ON and its ROUND' in errors(descriptor, save(rows=rows))


def test_round_cannot_repeat_a_mode_in_one_keying(capture):
    descriptor, header, rows, save = capture
    rows[1]['lines'][1:] = ['ROUND 96000 d1 200 320', 'ROUND 96000 d1 100 320']
    assert 'ROUND repeats a mode within one keying' in errors(descriptor, save(rows=rows))


def test_round_sample_must_be_its_keying(capture):
    descriptor, header, rows, save = capture
    rows[1]['lines'][1] = 'ROUND 96001 d1 300 320'
    assert 'ROUND sample differs from its keying' in errors(descriptor, save(rows=rows))


def test_round_mode_must_be_listed(capture):
    descriptor, header, rows, save = capture
    rows[indices(rows)[-2]]['lines'][1] = 'ROUND 144000 c9 0 320'
    assert 'ROUND mode c9 is not in MODES 500' in errors(descriptor, save(rows=rows))


def test_held_probe_rounds_only_in_the_held_data_mode(capture):
    descriptor, header, rows, save = capture
    header['modes']['500'].insert(0, 'd2 data 300')
    rows[1]['lines'][1] = 'ROUND 96000 d2 300 320'
    assert 'ROUND in data mode d2 while holding d1' in errors(descriptor, save(header=header, rows=rows))


def test_control_rounds_take_no_host_bytes(capture):
    descriptor, header, rows, save = capture
    b = indices(rows)[-2]
    rows[b]['lines'][1] = 'ROUND 144000 c1 5 12'
    rows[b]['after'] = dict(pending=0, admitted=5)
    assert 'control mode c1 took host bytes' in errors(descriptor, save(rows=rows))


def test_unexpected_probe_fails(capture):
    descriptor, header, rows, save = capture
    rows += probe_rows('500', HIGH, hold='zz')
    assert "unexpected probe ('500', 'zz', 16384, 'declared')" in errors(descriptor, save(rows=rows))


def test_every_data_mode_takes_new_data_at_both_bounds(capture):
    descriptor, header, rows, save = capture
    rows = [row for row in rows if not (row['width'] == '500' and row['bound'] == REFERENCE)]
    assert ('declared probe d1 at 500 Hz, bound 65536 took no new host bytes'
            in errors(descriptor, save(rows=rows)))
    header['modes']['500'].insert(0, 'd2 data 300')
    assert 'declared probe d2 at 500 Hz, bound 16384 took no new host bytes' in errors(descriptor, save(header=header))


def held(sizes, bound=HIGH, **changes):
    return [row for row in probe_rows('500', bound, **changes, sizes=sizes) if 'end' not in row]


def last_key(ledger):
    """The row count up to and including station A's last keying."""
    return max(i for i, row in enumerate(ledger) if row['endpoint'] == 'A' and row['lines'])+1


KINDS = {'d1': 'data', 'd2': 'data', 'c1': 'control'}
REACHED = 'declared probe d1 at 500 Hz, bound 16384: declared window not reached'
SHORT = [REACHED, 'host-queue-round-shortened']
ROOM = HIGH - HIGH % SEND_BYTES


def test_a_probe_must_reach_its_declared_window(capture):
    descriptor, header, rows, save = capture
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(100, 299))})
    assert errors(descriptor, save(rows=rows)) == SHORT
    assert Watch(KINDS, 'd1', 300, HIGH)(held((100, 299))) is None
    assert Watch(KINDS, 'd1', 300, HIGH)(held((100, 300))) == (None, 3)


def test_a_take_above_the_declared_window_is_an_error(capture):
    descriptor, header, rows, save = capture
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(300, 301))})
    assert errors(descriptor, save(rows=rows, maximum=301)) == [
        "declared probe d1 at 500 Hz, bound 16384: take exceeds the program's declared window"]
    assert Watch(KINDS, 'd1', 300, HIGH)(held((299, 301))) == ('window-exceeded', 3)


def test_the_high_probe_targets_the_window_as_far_as_whole_sends_queue(capture):
    descriptor, header, rows, save = capture
    assert ROOM == 16320
    header['modes']['500'][0] = f'd1 data {ROOM}'
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(100, ROOM-101)), f'500/{REFERENCE}': dict(sizes=(ROOM,))})
    assert errors(descriptor, save(header=header, rows=rows, maximum=ROOM)) == [REACHED, 'host-queue-round-shortened']
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(ROOM,)), f'500/{REFERENCE}': dict(sizes=(ROOM,))})
    assert errors(descriptor, save(header=header, rows=rows, maximum=ROOM)) == []
    assert Watch(KINDS, 'd1', ROOM, HIGH)(held((ROOM,))) == (None, 2)


def test_a_window_beyond_the_high_queue_stops_at_the_first_new_data(capture):
    descriptor, header, rows, save = capture
    header['modes']['500'][0] = 'd1 data 20000'
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(0, 100)), f'500/{REFERENCE}': dict(sizes=(20000,))})
    assert errors(descriptor, save(header=header, rows=rows, maximum=20000)) == []
    assert Watch(KINDS, 'd1', 20000, HIGH)(held((0, 100))) == (None, 3)
    assert Watch(KINDS, 'd1', 20000, REFERENCE)(held((0, 100), REFERENCE)) is None
    assert Watch(KINDS, 'd1', HIGH, HIGH)(held((100,))) == (None, 2)
    header['modes']['500'][0] = f'd1 data {HIGH}'
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(100,)), f'500/{REFERENCE}': dict(sizes=(HIGH,))})
    receipt = save(header=header, rows=rows, maximum=HIGH)
    assert errors(descriptor, receipt) == []
    assert defect([receipt, receipt], [descriptor, descriptor], 500, compression='OFF') is None
    header['modes']['500'][0] = 'd1 data 20000'
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(100, 16220)), f'500/{REFERENCE}': dict(sizes=(20001,))})
    assert ("declared probe d1 at 500 Hz, bound 65536: take exceeds the program's declared window"
            in errors(descriptor, save(header=header, rows=rows, maximum=20001)))


def test_a_reference_probe_on_a_short_queue_has_not_reached_its_window(capture):
    descriptor, header, rows, save = capture
    header['modes']['500'][0] = 'd1 data 20000'
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(ROOM,)), f'500/{REFERENCE}': dict(sizes=(SEND_BYTES,), queue=SEND_BYTES)})
    assert errors(descriptor, save(header=header, rows=rows, maximum=ROOM)) == [
        'declared probe d1 at 500 Hz, bound 65536: declared window not reached']
    assert Watch(KINDS, 'd1', 20000, REFERENCE)(held((SEND_BYTES,), REFERENCE, queue=SEND_BYTES)) is None


def test_a_window_taken_after_repeats_is_not_understated(capture):
    descriptor, header, rows, save = capture
    window = (1150, 0, 0, 0, 0, 2300)
    header['modes']['500'][0] = 'd1 data 2300'
    rows = all_rows(**{f'500/{b}': dict(sizes=window) for b in (HIGH, REFERENCE)})
    assert errors(descriptor, save(header=header, rows=rows, maximum=2300)) == []
    assert Watch(KINDS, 'd1', 2300, HIGH)(held(window[:-1])) is None
    assert Watch(KINDS, 'd1', 2300, HIGH)(held(window)) == (None, 1+len(window))


def test_station_b_takes_no_host_bytes_in_the_held_mode(capture):
    descriptor, header, rows, save = capture
    rows = all_rows(**{f'500/{HIGH}': dict(receiver=('d1', 0))})
    assert errors(descriptor, save(rows=rows)) == []
    b = indices(rows)[-2]
    rows[b]['lines'][1] = 'ROUND 144000 d1 300 40'
    rows[b]['after'] = dict(pending=0, admitted=300)
    assert errors(descriptor, save(rows=rows)) == ['station B took host bytes in the held mode']


def test_receiver_keyings_in_the_held_mode_do_not_reach_the_window():
    ledger = held((299, 300), receiver=('d1', 300))
    ledger.insert(1, ledger.pop())
    assert Watch(KINDS, 'd1', 300, HIGH)(ledger[:3]) is None
    assert Watch(KINDS, 'd1', 300, HIGH)(ledger) == (None, 4)


def test_an_old_capture_is_a_schema_mismatch(capture):
    descriptor, header, rows, save = capture
    for older in range(1, 5):
        header['schema'] = f'hfinterop.hfmodem-round-demand/{older}'
        assert errors(descriptor, save(header=header)) == ['invalid round demand capture: round demand capture schema differs']


def test_probe_ends_at_the_keying_cap(capture):
    descriptor, header, rows, save = capture
    short = (299,)*CAP
    assert Watch(KINDS, 'd1', 300, HIGH)(held(short[:-1])) is None
    ledger = held(short)
    assert Watch(KINDS, 'd1', 300, HIGH)(ledger) == ('declared-window-not-reached', last_key(ledger))
    at_cap = all_rows(**{f'500/{HIGH}': dict(sizes=(299,)*(CAP-1)+(300,))})
    assert errors(descriptor, save(rows=at_cap)) == []
    past_cap = all_rows(**{f'500/{HIGH}': dict(sizes=(299,)*CAP+(300,))})
    assert errors(descriptor, save(rows=past_cap)) == ['declared probe d1 at 500 Hz, bound 16384 keyed past the keying cap']


@pytest.mark.parametrize('lines, problem', [
    (['d1 data', 'c1 control', 'compression none'], "malformed MODES line 'd1 data'"),
    (['d1 data 0', 'c1 control', 'compression none'], "malformed MODES line 'd1 data 0'"),
    (['d1 data 300', 'c1 control 300', 'compression none'], "malformed MODES line 'c1 control 300'"),
    (['d1 data 300', 'c1 control'], 'MODES reply lacks its compression line'),
    (['d1 data 300', 'c1 control', 'compression maybe'], 'MODES reply lacks its compression line'),
    (['compression none'], 'empty MODES reply'),
])
def test_modes_declares_data_windows_and_compression(capture, lines, problem):
    descriptor, header, rows, save = capture
    header['modes']['500'] = lines
    assert f'invalid round demand capture: {problem}' in errors(descriptor, save(header=header))


UNDECLARED = 'compressed round demand is undeclared'


def compressing(header, setting='TEXT'):
    for lines in header['modes'].values():
        lines[-1] = 'compression yes'
    header['compression'] = dict.fromkeys(WIDTHS, setting)
    return header


def test_a_compressing_program_needs_its_compressed_probes(capture):
    descriptor, header, rows, save = capture
    compressing(header)
    found = errors(descriptor, save(header=header, compression='TEXT'), compression='TEXT')
    assert {UNDECLARED, 'undeclared probe d1 at 500 Hz, bound 65536 has no end'} <= set(found)
    receipt = save(header=header, rows=all_rows(labels=('declared', 'undeclared')), compression='TEXT')
    assert errors(descriptor, receipt, compression='TEXT') == [UNDECLARED]
    code, reason = defect([receipt, receipt], [descriptor, descriptor], 500, compression='TEXT')
    assert code == 'native-round-demand-unverified' and UNDECLARED in reason


def test_a_compressed_take_joins_the_maximum_and_may_exceed_high(capture):
    descriptor, header, rows, save = capture
    compressing(header)
    rows = all_rows(labels=('declared', 'undeclared'), **{f'500/{REFERENCE}/undeclared': dict(sizes=(300, 65536))})
    assert 'round demand capture maximum differs' in errors(descriptor, save(header=header, rows=rows, compression='TEXT'),
                                                            compression='TEXT')
    receipt = save(header=header, rows=rows, maximum=65536, compression='TEXT')
    assert errors(descriptor, receipt, compression='TEXT') == [UNDECLARED]
    assert defect([receipt, receipt], [descriptor, descriptor], 500, compression='TEXT')[0] == 'host-queue-demand-exceeded'


def test_a_cell_without_compression_needs_no_compressed_probe(capture):
    descriptor, header, rows, save = capture
    compressing(header, 'OFF')
    assert errors(descriptor, save(header=header)) == []
    found = errors(descriptor, save(header=header, rows=all_rows(labels=('declared', 'undeclared'))))
    assert "unexpected probe ('500', 'd1', 16384, 'undeclared')" in found


def test_the_gate_takes_evidence_only_at_the_cell_compression_setting(capture):
    descriptor, header, rows, save = capture
    receipt = save()
    wrong = 'round demand was measured at another compression setting than the cell'
    assert errors(descriptor, receipt, compression='TEXT') == [wrong]
    code, reason = defect([receipt, receipt], [descriptor, descriptor], 500, compression='TEXT')
    assert code == 'native-round-demand-unverified' and wrong in reason
    assert defect([receipt, receipt], [descriptor, descriptor], 500, compression='OFF') is None
    assert errors(descriptor, save(compression='TEXT'), compression='TEXT') == [
        'round demand evidence names another compression setting than its capture']


def test_the_runner_gates_on_the_cell_compression_setting(admissible_comparison_rows, monkeypatch, tmp_path):
    import throughput_runner as runner
    cell = admissible_comparison_rows[0]['condition']
    cell['resolved']['native_controls'] = dict(cell['resolved']['native_controls'], compression='FILES')
    seen = []
    monkeypatch.setattr(runner, 'demand_defect', lambda *args: seen.append(args) or ('host-queue-demand-exceeded', 'x'))
    assert runner.observe(cell, tmp_path, 'fixture')['reason_code'] == 'host-queue-demand-exceeded'
    assert seen[0][-1] == 'FILES'


def test_an_undeclared_probe_runs_to_the_keying_cap():
    assert Watch(KINDS, 'd1', None, REFERENCE)(held((300,)*(CAP-1), label='undeclared')) is None
    ledger = held((0,)*5+(300,)*CAP, label='undeclared')
    assert Watch(KINDS, 'd1', None, REFERENCE)(ledger) == (None, last_key(ledger))


def test_header_compression_covers_every_width(capture):
    descriptor, header, rows, save = capture
    changed = dict(header, compression={'500': 'OFF'})
    assert errors(descriptor, save(header=changed)) == ['round demand capture compression settings differ from its widths']


def test_host_pending_stays_within_the_probe_bound(capture):
    descriptor, header, rows, save = capture
    rows = all_rows(**{f'500/{HIGH}': dict(queue=ROOM+SEND_BYTES)})
    assert errors(descriptor, save(rows=rows)) == ['host pending exceeded the probe bound']


def test_a_declared_probe_admits_only_whole_sends(capture):
    descriptor, header, rows, save = capture
    rows = all_rows(**{f'500/{HIGH}': dict(queue=ROOM-1)})
    assert errors(descriptor, save(rows=rows)) == ['declared probe admitted a partial SEND']
    compressing(header)
    rows = all_rows(labels=('declared', 'undeclared'), **{f'500/{HIGH}/undeclared': dict(queue=HIGH-1)})
    assert errors(descriptor, save(header=header, rows=rows, compression='TEXT'), compression='TEXT') == [UNDECLARED]


def test_the_send_sizes():
    assert SEND_BYTES % 255 == 0 and SEND_BYTES != CHUNK and CELL_SEND_BYTES == CHUNK
    assert PAYLOAD_BYTES >= (CAP+1)*REFERENCE + SEND_BYTES


LATE_PIPE = r'''
import struct, sys
connect_at, width, log = int(sys.argv[1]), sys.argv[2], open(sys.argv[4], 'a')
print('compression', sys.argv[3], file=log, flush=True)
connected, now, pending, admitted = False, 0, 0, 0
for line in sys.stdin.buffer:
    fields = line.decode().split()
    events, pcm = [], b''
    if fields[0] == 'STAGE':
        now = int(fields[1])
        sys.stdin.buffer.read(int(fields[3])*8)
        if fields[2] == 'TIMERS' and not connected and now >= connect_at:
            connected = True
            events.append(f'CONNECTED N0CALL N1CALL {width}')
        events.append(f'STAGE-ACK {now} {fields[2]}')
    elif fields[0] == 'HOST':
        if fields[3] == 'SEND':
            print('send', len(fields[4])//2, file=log, flush=True)
            pending += len(fields[4])//2
            admitted += len(fields[4])//2
        events.append(f'HOST-ACK {fields[1]} {fields[2]}')
    elif fields[0] == 'BARRIER':
        events.append(f'BARRIER-ACK {fields[1]} none')
    elif fields[0] == 'FLOW':
        events.append(f'FLOW {fields[1]} {pending} 0 {65536-pending} {admitted} 0')
    else:
        pcm = bytes(8*int(fields[2]))
    encoded = ''.join(e+'\n' for e in events).encode()
    sys.stdout.buffer.write(struct.pack('<I', len(encoded))+encoded+pcm)
    sys.stdout.buffer.flush()
'''


def late_cell(tmp_path, monkeypatch, connect_seconds):
    from interop_sweep import expand
    from sweep_checks import plan
    cell = expand(plan(channel=dict(models=['awgn/1'], noise_enabled=False)))['cells'][0]
    script = tmp_path/'pipe.py'
    script.write_text(LATE_PIPE)
    worker = dict(kind='staged-pipe', clock_contract='staged-sample/1',
                  argv=[sys.executable, '-I', str(script), str(connect_seconds*48000), str(cell['bandwidth_hz']),
                        '{compression}', str(tmp_path/'pipe.log')])
    cell['resolved']['endpoints'] = [dict(cell['resolved']['endpoints'][0], worker=worker)]*2
    monkeypatch.setattr(demand, 'CONNECT_SECONDS', 1)
    monkeypatch.setattr(demand, 'BACKSTOP_SECONDS', 6)
    return cell


@pytest.mark.parametrize('connect_seconds, end', [(3, 'did-not-connect'), (0, 'simulated-backstop')])
def test_connect_has_its_own_deadline_inside_the_backstop(tmp_path, monkeypatch, connect_seconds, end):
    cell = late_cell(tmp_path, monkeypatch, connect_seconds)
    assert demand.probe(cell, 'd1', HIGH, {'d1': 'data'}, 300)[-1]['end'] == end


@pytest.mark.parametrize('window, label', [(300, 'declared'), (None, 'undeclared')])
def test_probes_set_compression_and_send_size(tmp_path, monkeypatch, window, label):
    cell = late_cell(tmp_path, monkeypatch, 0)
    cell['resolved']['native_controls'] = dict(cell['resolved']['native_controls'], compression='TEXT')
    monkeypatch.setattr(demand, 'SEND_BYTES', 1000)
    monkeypatch.setattr(demand, 'CELL_SEND_BYTES', 1000)
    assert demand.probe(cell, 'd1', REFERENCE, {'d1': 'data'}, window)[-1]['label'] == label
    log = (tmp_path/'pipe.log').read_text().split('\n')
    setting = dict(declared='OFF', undeclared='TEXT')[label]
    assert log.count(f'compression {setting}') == 2 and 'compression' not in ' '.join(log).replace(f'compression {setting}', '')
    sends = [int(line.split()[1]) for line in log if line.startswith('send')]
    # 65536 is no multiple of 1000: whole SENDs stop short of it, the cells' feeder splits the last.
    assert sends == dict(declared=[1000]*65, undeclared=[1000]*65+[536])[label]


def test_a_probe_that_runs_out_of_payload_ends_so(tmp_path, monkeypatch):
    cell = late_cell(tmp_path, monkeypatch, 0)
    monkeypatch.setattr(demand, 'PAYLOAD_BYTES', 3*SEND_BYTES)
    assert demand.probe(cell, 'd1', REFERENCE, {'d1': 'data'}, 300)[-1]['end'] == 'payload-exhausted'



def test_probe_end_is_recorded_and_clean(capture):
    descriptor, header, rows, save = capture
    rows[indices(rows)[-1]]['end'] = 'did-not-connect'
    assert 'declared probe d1 at 500 Hz, bound 16384 ended did-not-connect' in errors(descriptor, save(rows=rows))
    del rows[indices(rows)[-1]]
    assert 'declared probe d1 at 500 Hz, bound 16384 has no end' in errors(descriptor, save(rows=rows))


def test_high_round_shorter_than_a_fitting_reference_is_shortened(capture):
    descriptor, header, rows, save = capture
    header['modes']['500'][0] = 'd1 data 400'
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(300,)), f'500/{REFERENCE}': dict(sizes=(400,))})
    assert errors(descriptor, save(header=header, rows=rows, maximum=400)) == SHORT


def test_reference_round_above_high_is_exceeded_not_shortened(capture):
    descriptor, header, rows, save = capture
    header['modes']['500'][0] = 'd1 data 20000'
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=(ROOM,)), f'500/{REFERENCE}': dict(sizes=(20000,))})
    receipt = save(header=header, rows=rows, maximum=20000)
    assert errors(descriptor, receipt) == []
    assert defect([receipt, receipt], [descriptor, descriptor], 500, compression='OFF')[0] == 'host-queue-demand-exceeded'


def test_modes_widths_match_kit_settings(capture):
    descriptor, header, rows, save = capture
    del header['modes']['2300']
    rows = [row for row in rows if row['width'] == '500']
    assert 'MODES widths differ from the kit settings' in errors(descriptor, save(header=header, rows=rows))


def test_malformed_modes_line_fails(capture):
    descriptor, header, rows, save = capture
    header['modes']['500'][0] = 'd1 data 300 extra'
    assert ("invalid round demand capture: malformed MODES line 'd1 data 300 extra'"
            in errors(descriptor, save(header=header)))


def test_header_kits(capture):
    descriptor, header, rows, save = capture
    assert 'round demand evidence names another kit than its capture' in errors(descriptor, save(kit='osprey'))
    header['kit'] = 'signum'
    assert ('invalid round demand capture: round demand capture names no hfmodem kit'
            in errors(descriptor, save(header=header, kit='signum')))


def test_replay_must_match_capture(capture):
    descriptor, header, rows, save = capture
    assert 'round demand replay differs' in errors(descriptor, save(replay='{}\n'))


def test_commit_must_match_setup(capture):
    descriptor, header, rows, save = capture
    receipt = save()
    descriptor['source_receipt']['implementation'] = dict(IMPLEMENTATION, commit='b'*40)
    assert 'round demand capture names another hfmodem commit than setup' in errors(descriptor, receipt)


def test_kit_and_station_must_match_setup(capture):
    descriptor, header, rows, save = capture
    receipt = save()
    descriptor['worker']['argv'] = [*ARGV[:3], '500=0.5', '{bandwidth_hz}']
    descriptor['source_receipt']['kit'] = 'osprey'
    assert {'round demand capture names another kit',
            'round demand station differs from setup'} <= set(errors(descriptor, receipt))


def test_admission_data_modes_match_modes(capture):
    descriptor, header, rows, save = capture
    receipt = save()
    receipt['modes'] = [dict(id='d9', kind='data'), dict(id='c1', kind='control')]
    assert errors(descriptor, receipt) == ['admission data modes differ from MODES']


def test_maximum_is_the_settings_largest_round(capture):
    descriptor, header, rows, save = capture
    assert 'round demand capture maximum differs' in errors(descriptor, save(maximum=301))


def test_staged_sample_1_program_is_unverified(capture):
    descriptor, header, rows, save = capture
    header['modes'] = dict.fromkeys(WIDTHS)
    header['refusals'] = dict.fromkeys(WIDTHS, 'no reply (exit status 1)')
    receipt = save(header=header, rows=[], maximum=None)
    assert NO_ROUNDS in errors(descriptor, receipt)
    code, reason = defect([receipt, receipt], [descriptor, descriptor], 500, compression='OFF')
    assert code == 'native-round-demand-unverified' and NO_ROUNDS in reason


def test_a_refused_width_refuses_only_that_width(capture):
    descriptor, header, rows, save = capture
    header['modes']['2300'] = None
    header['refusals'] = {'2300': 'error reply: ERROR unknown width'}
    rows = [row for row in rows if row['width'] == '500']
    assert errors(descriptor, save(header=header, rows=rows)) == ['MODES 2300 refused: error reply: ERROR unknown width']


def test_forged_evidence_fails_on_every_descriptor(capture, tmp_path):
    descriptor, header, rows, save = capture
    forged = tmp_path/'forged.json'
    forged.write_text('{}\n')
    receipt = dict(feeder=dict(native_round_demand=dict(
        maximum_bytes=1, coverage=COVERAGE, capture=dict(path=str(forged), sha256=sha256(forged)))))
    assert defect([receipt, receipt], [descriptor, descriptor], 500, compression='OFF')[0] == 'native-round-demand-unverified'
    other = dict(worker=dict(kind='staged-pipe'), source_receipt=dict(schema='hfinterop.signum-build/1'))
    assert defect([receipt, receipt], [other, other], 500) == (
        'native-round-demand-unverified', 'no native round demand validator for signum')


def test_a_held_probe_stops_on_a_foreign_data_mode():
    rows = held((299, 300))
    rows[1]['lines'][1] = 'ROUND 96000 d2 299 320'
    assert Watch(KINDS, 'd1', 300, HIGH)(rows) == ('held-mode-not-kept', 2)


@pytest.mark.parametrize('failure, code', [('timeout', 'ipc-watchdog'), ('suspended', 'host-suspended'),
                                           ('eof', 'adapter-error'), ('end', 'arq-timeout')])
def test_probe_failures_become_end_codes(monkeypatch, failure, code):
    import interop_channel
    from sweep_runner import ProtocolEnd

    class Failing:
        def __init__(self, *args, ledger):
            from interop_ipc import HostSuspended
            raise dict(timeout=TimeoutError('x'), suspended=HostSuspended('x'), eof=EOFError('x'),
                       end=ProtocolEnd('arq-timeout', 0, 'demand'))[failure]
    monkeypatch.setattr(interop_channel, 'Duplex', lambda *args, **kwargs: None)
    monkeypatch.setattr(interop_channel, 'spec_from_dict', lambda spec: spec)
    monkeypatch.setattr(demand, 'probe_class', lambda: Failing)
    cell = dict(bandwidth_hz=500, channel={}, reverse_channel=None, resolved=dict(endpoints=[dict(worker=dict(argv=[]))]))
    cell['resolved']['native_controls'] = dict(compression='OFF')
    assert demand.probe(cell, 'd1', HIGH, {'d1': 'data'}, 300) == [
        dict(width='500', hold='d1', bound=HIGH, label='declared', end=code)]


@pytest.mark.parametrize('script, lines, reason', [
    ("w(b'd1 data 300\\nc1 control\\ncompression none\\n'); sys.exit(1)", ['d1 data 300', 'c1 control', 'compression none'], None),
    ("w(b'ERROR unknown width\\n')", None, 'error reply: ERROR unknown width'),
    ('sys.exit(3)', None, 'no reply (exit status 3)'),
    ('time.sleep(60)', None, 'no reply within 0.5 s'),
])
def test_modes_query_refuses_per_width(monkeypatch, script, lines, reason):
    launched = fake_station(monkeypatch, script)
    monkeypatch.setattr(demand, 'MODES_SECONDS', .5)
    assert demand.modes('osprey', {}, 500) == (lines, reason)
    assert launched[0].poll() is not None


def fake_station(monkeypatch, script):
    """Station launches run `script` once a request line arrives; `w` frames a reply."""
    from single_impl.hfmodem import Kit
    program = ('import struct, sys, time\n'
               'def w(text): sys.stdout.buffer.write(struct.pack("<I", len(text))+text); sys.stdout.flush()\n'
               'sys.stdin.readline()\n' + script)
    launched = []

    def station(self, worker, home, *arguments):
        launched.append(subprocess.Popen([sys.executable, '-I', '-c', program], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        return launched[-1]
    monkeypatch.setattr(Kit, 'station', station)
    return launched


@pytest.fixture
def produced(capture, monkeypatch):
    descriptor, header, rows, save = capture

    def produce_with(rows):
        def capture_to(kit, path, selection):
            Path(path).write_text('\n'.join(json.dumps(item, sort_keys=True) for item in (header, *rows))+'\n')
        monkeypatch.setattr(demand, 'capture', capture_to)
    return produce_with, rows


def test_produce_and_main_reason_codes(produced, tmp_path, capsys):
    produce_with, rows = produced
    produce_with(rows)
    result = demand.produce(KIT, tmp_path/'clean')
    assert (result['reason_code'], result['errors']) == (None, [])
    assert result['evidence']['500']['maximum_bytes'] == 300
    produce_with(all_rows(**{f'500/{REFERENCE}': dict(sizes=(20000,))}))
    assert demand.main(['--kit', KIT, '--out', str(tmp_path/'exceeded')]) == 2
    assert json.loads(capsys.readouterr().out)['reason_code'] == 'host-queue-demand-exceeded'
    produce_with(rows[1:])
    assert demand.produce(KIT, tmp_path/'broken')['reason_code'] == 'native-round-demand-unverified'
    with pytest.raises(SystemExit):
        demand.main(['--kit', KIT, '--out', str(tmp_path/'clean')])
    assert 'exists; name a new --out directory' in capsys.readouterr().err


def test_throughput_demand_dispatches_by_kit(monkeypatch):
    import ardop.round_demand
    import throughput
    monkeypatch.setattr(demand, 'main', lambda argv: ('hfmodem', argv))
    monkeypatch.setattr(ardop.round_demand, 'main', lambda argv: ('ardop', argv))
    assert throughput.main(['demand', '--kit', 'osprey', '--out', 'x']) == ('hfmodem', ['--kit', 'osprey', '--out', 'x'])
    assert throughput.main(['demand', '--protocol', 'ardop1', '--kit', 'ardopcf'])[0] == 'ardop'


def test_a_pipe_refusing_modes_reports_no_round_identity(capture, tmp_path, monkeypatch):
    descriptor = capture[0]
    endpoint = dict(worker=descriptor['worker'], implementation=IMPLEMENTATION)
    cell = dict(resolved=dict(endpoints=[endpoint], native_controls=dict(compression='OFF')))
    monkeypatch.setattr(demand, 'contact', lambda kit, width, selection: cell)
    fake_station(monkeypatch, 'sys.exit(1)')
    demand.capture(KIT, tmp_path/'capture.jsonl')
    demand.capture(KIT, tmp_path/'replay.jsonl')
    evidence = dict(kit=KIT, maximum_bytes=None, coverage='incomplete', compression='OFF',
                    **{name: dict(path=str(tmp_path/f'{name}.jsonl'), sha256=sha256(tmp_path/f'{name}.jsonl'))
                       for name in ('capture', 'replay')})
    found = validate(evidence, descriptor, 500, compression='OFF')
    assert NO_ROUNDS in found and 'MODES 500 refused: no reply (exit status 1)' in found
    receipt = dict(feeder=dict(native_round_demand=evidence))
    assert defect([receipt, receipt], [descriptor, descriptor], 500, compression='OFF')[0] == 'native-round-demand-unverified'


@pytest.mark.parametrize('descriptor, module', [
    (dict(worker=dict(kind='mercury-sample-ipc')), 'mercury.round_demand'),
    (dict(source_receipt=dict(schema='hfinterop.shrike-build/1')), 'shrike.demand'),
    (dict(worker=dict(kind='ion-sample-ipc')), 'ion.demand')])
def test_other_kits_do_not_load_the_hfmodem_validator(descriptor, module):
    root = Path(__file__).resolve().parents[1]
    receipt = dict(feeder=dict(native_round_demand=dict(kit='osprey', maximum_bytes=256)))
    script = ('import sys, throughput_demand\n'
              f"assert throughput_demand.validate({receipt!r}, {descriptor!r}, 500)\n"
              f"print('single_impl.hfmodem_demand' in sys.modules, {module!r} in sys.modules)")
    out = subprocess.run([sys.executable, '-B', '-c', script], cwd=root, capture_output=True, text=True, check=True)
    assert out.stdout.split() == ['False', 'True']


ROUNDING_PIPE = r'''
import struct, sys
keyed = None
for line in sys.stdin.buffer:
    fields = line.decode().split()
    operation, at = fields[0], int(fields[1])
    events, pcm = [], b''
    if operation == 'STAGE':
        sys.stdin.buffer.read(int(fields[3])*8)
        if fields[2] == 'TIMERS' and keyed is None and at >= 4800:
            keyed = at
            events += ['PTT ON', f'ROUND {at} d1 300 320']
        elif fields[2] == 'TIMERS' and keyed is not None and at >= keyed+4800:
            events.append('PTT OFF')
            keyed = -1
        events.append(f'STAGE-ACK {at} {fields[2]}')
    elif operation == 'HOST':
        events.append(f'HOST-ACK {at} {fields[2]}')
    elif operation == 'BARRIER':
        events.append(f'BARRIER-ACK {at} none')
    else:
        pcm = struct.pack('<d', .1 if keyed and keyed > 0 else 0.)*int(fields[2])
    encoded = ''.join(e+'\n' for e in events).encode()
    sys.stdout.buffer.write(struct.pack('<I', len(encoded))+encoded+pcm)
    sys.stdout.buffer.flush()
'''


def test_staged_loop_carries_round_beside_ptt_on(tmp_path):
    from interop_channel import Duplex, spec_from_dict
    from interop_sweep import expand
    from sweep_checks import plan
    from sweep_runner import ProcessEndpoint, SampleClock
    cell = expand(plan(channel=dict(models=['awgn/1'], noise_enabled=False)))['cells'][0]
    script = tmp_path/'pipe.py'
    script.write_text(ROUNDING_PIPE)
    events, heard, endpoints = [], [], {}
    try:
        for side in 'AB':
            descriptor = dict(worker=dict(kind='staged-pipe', clock_contract='staged-sample/1',
                                          argv=[sys.executable, '-I', str(script)]))
            endpoints[side] = ProcessEndpoint(descriptor, cell, side, tmp_path, events.append)
        clock = SampleClock(endpoints, Duplex(spec_from_dict(cell['channel']), staged=True),
                            record=lambda a, b, heard_a, heard_b, end: heard.append(heard_b))
        while clock.now < 30*480:
            clock.step(30*480)
    finally:
        for endpoint in endpoints.values():
            endpoint.close()
    assert {e['event'] for e in events if e['endpoint'] == 'A'} >= {'PTT ON', 'ROUND 4800 d1 300 320', 'PTT OFF'}
    assert any(block.any() for block in heard)


def test_station_forwards_round_beside_ptt_on():
    import struct
    from single_impl.hfmodem_station import Station, frame
    read, write = os.pipe()
    station = Station(2., write)

    def reply(request, lines, pcm=b''):
        station.request = request
        station.write(frame(lines, pcm))
        station.flush()
        size, = struct.unpack('<I', os.read(read, 4))
        text = os.read(read, size).decode().splitlines()
        return text, os.read(read, len(pcm)) if pcm else b''
    lines, _ = reply(b'STAGE 480 TIMERS 0', ['PTT ON', 'ROUND 480 d1 300 320', 'STAGE-ACK 480 TIMERS'])
    assert lines == ['PTT ON', 'ROUND 480 d1 300 320', 'STAGE-ACK 480 TIMERS']
    lines, pcm = reply(b'TX 480 2', ['PTT OFF'], struct.pack('<2d', .1, .1))
    assert lines[0] == 'PTT OFF' and lines[1].startswith('TX-LEVEL 480 2 ') and pcm == struct.pack('<2d', .2, .2)
    os.close(read)
    os.close(write)


def stub_endpoints(monkeypatch):
    """Resolve every station to a fixed endpoint, so plans expand without a built kit."""
    import sweep_backends
    from interop_sweep import expand
    from single_impl.contracts import KITS
    from sweep_checks import plan
    base = expand(plan(channel=dict(models=['awgn/1'], noise_enabled=False)))['cells'][0]['resolved']['endpoints'][0]
    stub = dict(base, bandwidths_hz=list(KITS[KIT]['settings']), implementation=IMPLEMENTATION,
                worker=dict(kind='staged-pipe', clock_contract='staged-sample/1', argv=ARGV))
    monkeypatch.setattr(sweep_backends, 'resolve', lambda *args, **kwargs: stub)


@pytest.mark.parametrize('compression, setting, labels', [
    ('none', 'TEXT', ['declared']), ('yes', None, ['declared']), ('yes', 'TEXT', ['declared', 'undeclared'])])
def test_capture_probes_at_the_throughput_plan_compression(tmp_path, monkeypatch, compression, setting, labels):
    from throughput_plan import build_plans
    stub_endpoints(monkeypatch)
    selection = dict(demand.selected(KIT), **dict(native_controls=dict(compression=setting)) if setting else {})
    monkeypatch.setattr(demand, 'modes', lambda kit, worker, width: (
        ['d1 data 300', 'c1 control', f'compression {compression}'], None))
    calls = []
    monkeypatch.setattr(demand, 'probe', lambda cell, mode, bound, kinds, window: calls.append(
        (cell['resolved']['native_controls']['compression'], bound, window)) or [])
    demand.capture(KIT, tmp_path/'capture.jsonl', selection)
    windows = dict(declared=300, undeclared=None)
    planned = build_plans('characterize-single/1', [dict(selection, bandwidths_hz=[500])], disk_budget=10**13,
                          root_seed='0'*32, smoke=True, smoke_cells=1)['plans'][0]['cells'][0]
    cells = planned['resolved']['native_controls']['compression']
    assert cells == (setting or 'OFF')
    assert calls == [(cells, bound, windows[label]) for width in WIDTHS for bound in (HIGH, REFERENCE) for label in labels]
    header, _ = demand.read_capture(tmp_path/'capture.jsonl')
    assert header['compression'] == dict.fromkeys(WIDTHS, cells)


def test_demand_cli_takes_the_throughput_selection(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(demand, 'produce', lambda kit, out, selection: out.mkdir() or seen.append(selection)
                        or dict(errors=[], reason_code=None))
    selections = [dict(protocol='ardop1', stations=['ardopcf']),
                  dict(demand.selected(KIT), native_controls=dict(compression='TEXT'))]
    (tmp_path/'selection.json').write_text(json.dumps(selections))
    demand.main(['--kit', KIT, '--out', str(tmp_path/'out'), '--selection', str(tmp_path/'selection.json')])
    assert seen == [selections[1]]


def test_the_keying_cap_counts_only_new_data_keyings(capture):
    descriptor, header, rows, save = capture
    idle = (0,)*10
    assert Watch(KINDS, 'd1', 300, HIGH)(held(idle+(299,)*(CAP-1))) is None
    ledger = held(idle+(299,)*CAP)
    assert Watch(KINDS, 'd1', 300, HIGH)(ledger) == ('declared-window-not-reached', last_key(ledger))
    rows = all_rows(**{f'500/{HIGH}': dict(sizes=idle+(299,)*(CAP-1)+(300,))})
    assert errors(descriptor, save(rows=rows)) == []


QUEUED = dict(sizes=(4000, ROOM-4000))


def test_a_probe_stops_when_it_takes_a_full_queue(capture):
    descriptor, header, rows, save = capture
    header['modes']['500'][0] = 'd1 data 14000'
    assert ROOM-4000 > HIGH-SEND_BYTES
    assert Watch(KINDS, 'd1', 14000, HIGH)(held(**QUEUED)) == (None, 3)
    assert Watch(KINDS, 'd1', 14000, HIGH)(held((4000, ROOM-4001))) is None
    rows = all_rows(**{f'500/{HIGH}': QUEUED, f'500/{REFERENCE}': dict(sizes=(14000,))})
    assert errors(descriptor, save(header=header, rows=rows, maximum=14000)) == ['host-queue-round-shortened']
    assert reaches(13000, 13000, 14000, HIGH) and not reaches(12000, 12000, 14000, HIGH)
    assert not reaches(13000, 13001, 14000, HIGH) and not reaches(0, 0, 14000, 0)


def test_a_full_queue_counts_bytes_that_left_before_the_keying(capture):
    descriptor, header, rows, save = capture
    header['modes']['500'][0] = 'd1 data 14000'
    rows = all_rows(**{f'500/{HIGH}': QUEUED, f'500/{REFERENCE}': dict(sizes=(14000,))})
    key = rows[2]
    rows[2:3] = [dict(key, lines=[]), dict(key, before=key['after'])]
    assert errors(descriptor, save(header=header, rows=rows, maximum=14000)) == ['host-queue-round-shortened']
    ledger = held(**QUEUED)
    ledger[2:3] = [dict(ledger[2], lines=[]), dict(ledger[2], before=ledger[2]['after'])]
    assert Watch(KINDS, 'd1', 14000, HIGH)(ledger) == (None, 4)


def test_the_validator_needs_the_cell_compression_and_always_checks_the_capture(capture):
    descriptor, header, rows, save = capture
    receipt = save()
    assert errors(descriptor, receipt, compression=None) == ['round demand needs the cell compression setting']
    found = errors(descriptor, save(compression='TEXT'), setting=None, compression='TEXT')
    assert 'round demand evidence names another compression setting than its capture' in found


def test_admission_passes_compression_to_the_demand_gate(monkeypatch):
    import throughput_admission
    seen = []
    monkeypatch.setattr(throughput_admission, 'validate_demand', lambda *args: seen.append(args[-1]) or [])
    throughput_admission.validate_admission(dict(modes=[]), dict(surface='adapter-default'), 500, compression='TEXT')
    assert seen == ['TEXT']


def test_a_comparison_group_gates_on_the_plan_compression(admissible_comparison_rows, monkeypatch):
    import throughput_admission
    cell = admissible_comparison_rows[0]['condition']
    cell['resolved']['native_controls'] = dict(cell['resolved']['native_controls'], compression='FILES')
    seen = []
    monkeypatch.setattr(throughput_admission, 'validate_admission',
                        lambda *args, **kwargs: seen.append(kwargs['compression']) or [])
    throughput_admission.comparison_group(cell)
    assert seen == ['FILES', 'FILES']
