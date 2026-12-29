# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Monitor conformance: truth, mixing and scoring without a peer."""
import json
from pathlib import Path

import numpy as np
import pytest

import monitor_conformance as mc
from interop_channel import RATE
from interop_sweep import exclusive_json, payload

SEED = '0123456789abcdef0123456789abcdef'
CALLS = dict(A='N0CALL', B='N1CALL')
D = dict(A=2400, B=2400)


def keying(sender, start_s, end_s, frame_type=None):
    return dict(sender=sender, start=round(start_s*RATE), end=round(end_s*RATE), frame_type=frame_type)


def truth(*keyings, streams=None, segments=None, opening=None, close=None, session=None):
    streams = streams or dict(A=b'', B=b'')
    return dict(samples=60*RATE, keyings=list(keyings), calls=CALLS, streams=streams,
                segments=segments or {s: [(0, 0, len(v))] for s, v in streams.items()},
                opening=opening, close=close, session=session, typed=dict(A=True, B=True))


def at_m(seconds):
    return seconds+D['A']/RATE


def score(t, detections, join=0):
    return mc.score(t, detections, delays=D, join=join, end=60*RATE)


def test_peer_free_monitor_misses_duplicates_and_false_frames():
    t = truth(keying('A', 1, 2, 'ConReq500M'), keying('B', 3, 3.5, 'ConAck500'), keying('A', 5, 6, 'IDLE'))
    s = score(t, [dict(t_s=at_m(1)-.2, end_s=99, sender='N0CALL', frame_type='ConReq500M'),
                  dict(t_s=at_m(1.5), sender='N0CALL'),
                  dict(t_s=at_m(3.1), sender='N0CALL', frame_type='ConAck500'),
                  dict(t_s=at_m(4))])
    assert s['frames'] | dict(by_type=None) == dict(truth=3, found=2, found_intact=None, by_sender=dict(A=[1, 2], B=[1, 1]), by_type=None)
    assert s['frames']['by_type'] == dict(ConAck500=[1, 1], ConReq500M=[1, 1], IDLE=[0, 1])
    assert (s['duplicates'], s['false_frames']) == (1, 1)
    assert s['false_per_hour'] == pytest.approx(60)
    assert s['sender'] == dict(correct=1, wrong=1, not_given=0)
    assert s['frame_type'] == dict(correct=2, wrong=0, not_given=0)
    assert s['time_error_s']['max'] == pytest.approx(.2)
    assert s['turns'] == dict(truth=2, recognized=1, named=0)


def test_peer_free_monitor_matches_on_start_and_prefers_the_named_sender():
    t = truth(keying('A', 1, 4), keying('B', 1.1, 4))
    s = score(t, [dict(t_s=at_m(1.2), sender='N1CALL'), dict(t_s=at_m(1.3), end_s=at_m(1.31), sender='N0CALL')])
    assert s['frames']['found'] == 2 and s['duplicates'] == 0
    assert s['sender'] == dict(correct=2, wrong=0, not_given=0)
    assert score(t, [dict(t_s=at_m(.7))])['false_frames'] == 1


def test_peer_free_monitor_null_callsign_and_session_are_not_given():
    t = truth(keying('A', 1, 2, 'IDLE'), keying('A', 3, 4, '4PSK.500.100.E'), session='a3')
    s = score(t, [dict(t_s=at_m(1), sender=None, session='a3'), dict(t_s=at_m(3), sender='N0CALL', session='5c')])
    assert s['sender'] == dict(correct=1, wrong=0, not_given=1)
    assert s['session'] == dict(correct=1, wrong=1, not_given=0, not_applicable=0)
    rows = [dict(t_s=at_m(1), session='a3'), dict(t_s=at_m(3))]
    assert score(dict(t, session=None), rows)['session'] == dict(correct=0, wrong=0, not_given=0, not_applicable=2)
    untyped = truth(keying('A', 1, 2), keying('A', 3, 4), session='a3')
    assert score(untyped, rows)['session'] == dict(correct=0, wrong=0, not_given=0, not_applicable=2)
    assert s['turns'] == dict(truth=0, recognized=0, named=0)


def test_peer_free_monitor_session_is_ff_on_frames_that_never_carry_one():
    t = truth(keying('A', 1, 2, 'ConReq500M'), keying('B', 3, 4, 'ConAck500'), keying('A', 5, 6, 'IDFrame'),
              keying('B', 7, 8, 'Ping'), keying('A', 9, 10, 'PingAck'), keying('B', 11, 12, 'DataACK'), session='c4')
    s = score(t, [dict(t_s=at_m(1), session='ff'), dict(t_s=at_m(3), session='c4'), dict(t_s=at_m(5), session='ff'),
                  dict(t_s=at_m(7), session='ff'), dict(t_s=at_m(9), session='ff'), dict(t_s=at_m(11), session='ff')])
    assert s['session'] == dict(correct=5, wrong=1, not_given=0, not_applicable=0)


def test_peer_free_monitor_payload_repeats_recurrences_and_integrity():
    stream = payload('A', 300, 0)+payload('A', 300, 1)
    t = truth(*(keying('A', 2*i, 2*i+1) for i in range(9)), streams=dict(A=stream, B=b''),
              segments=dict(A=[(0, 0, 300), (7*RATE, 300, 600)], B=[]))
    spans = [(0, 64, True), (0, 64, True), (64, 128, True), (256, 290, True), (300, 364, True), (256, 290, True),
             (364, 400, False)]
    rows = [dict(t_s=at_m(2*i), payload=stream[a:b].hex(), integrity=ok) for i, (a, b, ok) in enumerate(spans)]
    rows += [dict(t_s=at_m(14), payload='00010203deadbeef'), dict(t_s=at_m(16), payload='010203')]
    s = score(t, rows)
    assert stream[0:64] == stream[300:364]
    assert s['payload']['A'] == dict(bytes=600, located=226, ambiguous=0)
    assert s['false_bytes'] == 8
    assert (s['frames']['found'], s['frames']['found_intact']) == (9, 6)
    assert score(t, rows[:6]+[dict(rows[6], integrity=True)])['payload']['A']['located'] == 262


def test_peer_free_monitor_a_repeat_stays_in_the_transfer_under_way():
    stream = payload('A', 300, 0)+payload('A', 300, 1)
    t = truth(*(keying('A', i, i+.5) for i in range(1, 6)), streams=dict(A=stream, B=b''),
              segments=dict(A=[(0, 0, 300), (5*RATE, 300, 600)], B=[]))
    rows = [dict(t_s=at_m(i+1), payload=stream[a:b].hex()) for i, (a, b) in enumerate(((0, 64), (64, 128), (0, 64), (128, 192)))]
    s = score(t, rows)
    assert s['payload']['A'] == dict(bytes=600, located=192, ambiguous=0) and s['false_bytes'] == 0
    early = score(t, [dict(t_s=at_m(1), payload=stream[300:364].hex()), dict(t_s=at_m(2), payload=stream[560:580].hex())])
    assert early['payload']['A']['located'] == 64 and early['false_bytes'] == 20
    long = truth(keying('A', 1, 4), streams=dict(A=stream, B=b''), segments=dict(A=[(0, 0, 300), (2*RATE, 300, 600)], B=[]))
    assert score(long, [dict(t_s=at_m(3), payload=stream[560:580].hex())])['false_bytes'] == 20


def test_peer_free_monitor_a_retransmission_after_the_next_offer_is_not_credited_to_it():
    small = payload('A', 200, 0)+payload('A', 200, 1)
    assert small[136:200] == small[336:400]
    t = truth(keying('A', 5, 5.5), keying('A', 12, 12.5), keying('A', 14, 14.5), streams=dict(A=small, B=b''),
              segments=dict(A=[(0, 0, 200), (10*RATE, 200, 400)], B=[]))
    rows = [dict(t_s=at_m(5), payload=small[0:64].hex()), dict(t_s=at_m(12), payload=small[136:200].hex())]
    s = score(t, rows)
    assert s['payload']['A'] == dict(bytes=400, located=64, ambiguous=64) and s['false_bytes'] == 0
    s = score(t, rows+[dict(t_s=at_m(14), payload=small[0:64].hex())])
    assert s['payload']['A'] == dict(bytes=400, located=128, ambiguous=64)
    assert score(t, [dict(t_s=at_m(5), payload=small[136:200].hex())])['payload']['A'] == dict(bytes=400, located=64, ambiguous=0)


def test_peer_free_monitor_a_keying_is_intact_when_any_of_its_rows_passed():
    t = truth(keying('A', 1, 2), keying('A', 3, 4))
    s = score(t, [dict(t_s=at_m(1), integrity=False), dict(t_s=at_m(1.2), integrity=True), dict(t_s=at_m(3), integrity=False)])
    assert (s['frames']['found'], s['frames']['found_intact'], s['duplicates']) == (2, 1, 1)
    assert score(t, [dict(t_s=at_m(1)), dict(t_s=at_m(3))])['frames']['found_intact'] is None
    both = truth(keying('A', 1, 4), keying('B', 1.1, 4))
    rows = [dict(t_s=at_m(1.2), sender='N1CALL', integrity=True), dict(t_s=at_m(1.3), sender='N0CALL', integrity=False),
            dict(t_s=at_m(1.4), sender='N0CALL', integrity=True)]
    assert score(both, rows)['frames']['found_intact'] == 2


@pytest.mark.parametrize('line,reason', [('{"t_s": 1, "payload": 1234}', 'payload'), ('{"t_s": 1, "payload": "abc"}', 'payload'),
                                         ('{"t_s": 1, "sender": ["x"]}', 'sender'), ('{"t_s": Infinity}', 't_s'),
                                         ('{"t_s": 1, "integrity": 1}', 'integrity'), ('{"t_s": 1, "end_s": NaN}', 'end_s'),
                                         ('[1]', 'object'), ('{"t_s": -1}', 't_s'), ('{"t_s": true}', 't_s'),
                                         ('{"t_s": 1e308}', 't_s'), ('{"t_s": 61.5}', 't_s')])
def test_peer_free_monitor_refuses_malformed_rows(line, reason):
    with pytest.raises(ValueError, match=f'row 2: .*{reason}'):
        mc.json_rows('{"t_s": 0.5, "sender": null, "payload": "00ff", "integrity": true}\n'+line, 60)
    assert mc.json_rows('{"t_s": 60.9}', 60) == [dict(t_s=60.9)]


def test_peer_free_monitor_session_id_is_ardop_crc8_of_both_calls(tmp_path):
    assert mc.session_id('M7TFF', 'GB7RDG') == '1d'
    assert mc.session_id('M7TFH', 'GB7EAG-1') == '00'
    assert mc.truth(attempt(tmp_path))['session'] == mc.session_id('N0CALL', 'N1CALL')


def test_peer_free_monitor_join_cuts_a_keying_and_drops_earlier_ones():
    t = truth(keying('A', 1, 2), keying('B', 3, 5), keying('A', 6, 7), opening=round(3.2*RATE), close=round(5.5*RATE))
    join = round(at_m(4)*RATE)
    s = score(t, [dict(t_s=0), dict(t_s=at_m(6)-at_m(4)), dict(t_s=6.4-at_m(4), kind='close')], join=join)
    assert (s['frames']['truth'], s['frames']['found'], s['duplicates']) == (1, 1, 1)
    assert s['cut'] == dict(truth=1, found=1)
    assert s['opening'] == dict(truth=0, recognized=0)
    assert s['close'] == dict(truth=1, recognized=1)
    assert s['turns'] == dict(truth=0, recognized=0, named=0)
    assert score(dict(t, close=round(6.5*RATE)), [dict(t_s=6.4-at_m(4), kind='close')], join=join)['close'] == dict(truth=0, recognized=0)
    assert score(t, [dict(t_s=5.2-at_m(4), kind='close')], join=join)['close'] == dict(truth=1, recognized=0)
    assert score(t, [dict(t_s=5.4-at_m(4), kind='close')], join=join)['close'] == dict(truth=1, recognized=1)
    far = mc.score(t, [dict(t_s=6.0, kind='close')], delays=dict(A=RATE, B=RATE), join=0, end=60*RATE)
    assert far['close'] == dict(truth=1, recognized=0)


def test_peer_free_monitor_data_join_starts_at_the_first_keying_after_the_opening():
    t = truth(keying('A', 1, 2), keying('B', 3, 5), keying('A', 6, 7), opening=round(2.5*RATE))
    delays = dict(A=2400, B=3000)
    assert mc.join_sample(t, 'whole', delays) == 0
    assert mc.join_sample(t, 'data', delays) == 3*RATE+3000
    assert mc.join_sample(dict(t, opening=round(6.5*RATE)), 'data', delays) is None
    assert mc.join_sample(dict(t, opening=None), 'data', delays) is None


def attempt(tmp_path, *, kit='ardopcf', events=(), bursts=None, channel=None, audio=True, transfers=1, connected=1.2):
    path = tmp_path/'attempt'
    path.mkdir(parents=True)
    bursts = bursts or dict(A=[(.5, 1)], B=[(1.5, 2)])
    for side, spans in bursts.items():
        x = np.zeros(3*RATE)
        for a, b in spans:
            x[round(a*RATE):round(b*RATE)] = .12*np.sqrt(2)*np.cos(2*np.pi*1500*np.arange(round(b*RATE)-round(a*RATE))/RATE)
        if audio:
            x.astype('<f8').tofile(path/f'tx-{side.lower()}.f64le')
    cell = dict(protocol='ardop1', a=kit, b=kit, caller='A', replicate=0,
                channel=channel or dict(schema='hfinterop.channel/1', root_seed_hex=SEED, realization_group='sweep/1'),
                reverse_channel=None, resolved=dict(scenario=dict(lengths=[100, 50]), directions=['A->B', 'B->A']))
    row = dict(condition=cell, transfers=[dict(direction='A->B', offered_sample=1000*i) for i in range(transfers)],
               connected_samples=dict(A=round(connected*RATE), B=round(1.1*RATE)),
               channels={d: dict(keys=dict(noise='0'*64)) for d in ('A->B', 'B->A')})
    exclusive_json(path/'result.json', row)
    (path/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
    return path


def test_peer_free_monitor_truth_from_bench_records(tmp_path):
    events = [dict(sample=10, endpoint='A', event='TXBEGIN 31'), dict(sample=11, endpoint='A', event='TX 31'),
              dict(sample=60000, endpoint='B', event='TXBEGIN 3a'), dict(sample=61000, endpoint='B', event='TX 3a'),
              dict(sample=62000, endpoint='A', event='HOST-INPUT', command='DISCONNECT'),
              dict(sample=100000, endpoint='A', event='TXBEGIN 29'), dict(sample=101000, endpoint='A', event='TX 29')]
    t = mc.truth(attempt(tmp_path, kit='m0lte', events=events, transfers=3, bursts=dict(A=[(.5, 1), (2.2, 2.5)], B=[(1.5, 2)])))
    assert [(k['sender'], k['start'], k['end'], k['frame_type']) for k in t['keyings']] == [
        ('A', 24000, 48000, 'ConReq200M'), ('B', 72000, 96000, 'ConAck500'), ('A', 105600, 120000, 'DISC')]
    assert t['streams'] == dict(A=payload('A', 100, 0)+payload('A', 50, 1), B=payload('B', 100, 0))
    assert t['segments'] == dict(A=[(0, 0, 100), (2000, 100, 150)], B=[(1000, 0, 100)])
    assert (t['opening'], t['close'], t['calls']) == (round(1.2*RATE), 62000, CALLS)


def test_peer_free_monitor_frame_types_come_only_from_bench_bridges(tmp_path):
    events = [dict(sample=10, endpoint='A', event='TXFAMILY ConReq500M'), dict(sample=60000, endpoint='B', event='TXFAMILY ConAck500')]
    t = mc.truth(attempt(tmp_path, kit='besra', events=events + [dict(sample=11, endpoint='A', event='TX 31')]))
    assert [k['frame_type'] for k in t['keyings']] == [None, None] and t['typed'] == dict(A=False, B=False)
    t = mc.truth(attempt(tmp_path/'x', kit='ardopcf', events=[*events, dict(sample=11, endpoint='A', event='TX 31'),
                                                               dict(sample=12, endpoint='A', event='TX 41'),
                                                               dict(sample=60001, endpoint='B', event='TX 3a')]))
    assert t['typed'] == dict(A=False, B=True) and [k['frame_type'] for k in t['keyings']] == [None, 'ConAck500']
    assert [mc.frame_name(x) for x in (0x05, 0xe3, 0x29, 0x41, 0x74)] == ['DataNAK', 'DataACK', 'DISC', '4PSK.200.100.E', '16QAM.2000.100.E']


def test_peer_free_monitor_refuses_attempts_it_cannot_mix(tmp_path):
    with pytest.raises(mc.Refused, match='audio'):
        mc.truth(attempt(tmp_path, audio=False))
    with pytest.raises(mc.Refused, match='channel/1'):
        mc.truth(attempt(tmp_path/'x', channel=dict(schema='hfinterop.channel/2', root_seed_hex=SEED)))
    plan = mc.build(dict(attempts=[str(tmp_path/'attempt')], monitors=['stub']))
    assert plan['attempts'][0]['applicable'] is False
    for bad in (dict(monitors=['nobody']), dict(snr_db=[[1, 2, 3]]), dict(joins=['late']), dict(models=['rain/1']),
                dict(replicates=0), dict(extra=1)):
        with pytest.raises(ValueError):
            mc.build(dict(attempts=[str(tmp_path/'attempt')], monitors=['stub']) | bad)


def condition(**kw):
    return dict(model='awgn/1', snr_db=[20., 5.], replicate=0, root_seed=SEED) | kw


def test_peer_free_monitor_mix_is_deterministic_and_keyed_apart_from_the_contact(tmp_path):
    path = attempt(tmp_path)
    first, receipt, delays = mc.mix(path, condition(model='watterson-moderate/1'))
    again, same, _ = mc.mix(path, condition(model='watterson-moderate/1'))
    assert np.array_equal(first, again) and mc.digest(receipt) == mc.digest(same)
    assert not np.array_equal(first, mc.mix(path, condition(model='watterson-moderate/1', replicate=1))[0])
    assert delays == D and len(first) % 480 == 0 and len(first) >= 3*RATE+2400
    keys = {k: v['channel']['keys']['noise'] for k, v in receipt['paths'].items()}
    contact = json.loads((path/'result.json').read_text())['condition']['channel']
    from channel_rng import key_for
    for direction in ('A->B', 'B->A'):
        assert key_for(root_seed_hex=SEED, realization_group=contact['realization_group'], replicate=0, direction=direction,
                       component='receiver', quadrature='noise') not in keys.values()
    assert keys['A->M'] != keys['B->M']
    assert receipt['receivers']['M']['noise_path'] == 'A->M'
    assert receipt['paths']['B->M']['gain_db'] == pytest.approx(-15)


def band_power(x, lo=300, hi=2800):
    spectrum = np.abs(np.fft.rfft(x))**2/len(x)**2*2
    f = np.fft.rfftfreq(len(x), 1/RATE)
    return spectrum[(f >= lo) & (f < hi)].sum()


@pytest.mark.parametrize('side,snr', [('A', 20.), ('B', 5.)])
def test_peer_free_monitor_each_path_keeps_its_snr(tmp_path, side, snr):
    path = attempt(tmp_path, bursts=dict(A=[(0, 3)] if side == 'A' else [], B=[(0, 3)] if side == 'B' else []))
    quiet = attempt(tmp_path/'q', bursts=dict(A=[], B=[]))
    noise = mc.mix(quiet, condition())[0][RATE:2*RATE]
    heard = mc.mix(path, condition())[0][RATE:2*RATE]
    signal = band_power(heard)-band_power(noise)
    assert 10*np.log10(signal/band_power(noise)) == pytest.approx(snr, abs=.5)


def test_peer_free_monitor_runs_the_bench_tone_cell_with_the_stub(tmp_path, capsys):
    from interop_sweep import expand
    from sweep_runner import execute
    spec = dict(schema='hfinterop.sweep/1', protocol='bench-fixture', stations=['tone'], pairs='all-unordered-plus-self',
                callers=['A'], bandwidths_hz=[500], bandwidth_policy='forced-both', scenarios=['smoke-bidi'],
                root_seed_hex=SEED, replicates=1, realization_group='fixture/1', disk_budget_bytes=10**9,
                channel=dict(models=['identity/1'], noise_enabled=False))
    source = tmp_path/'attempt'
    source.mkdir()
    exclusive_json(source/'result.json', execute(expand(spec)['cells'][0], source, 'v'))
    (tmp_path/'monitor.toml').write_text(f'attempts = ["{source}"]\nmonitors = ["stub"]\nsnr_db = [30, [20, 5]]\n'
                                         'replicates = 2\njoins = ["whole", "data"]\n')
    assert mc.main(['plan', str(tmp_path/'monitor.toml'), '--out', str(tmp_path/'run')]) == 0
    assert mc.main(['run', str(tmp_path/'run')]) == 0
    result = json.loads((tmp_path/'run'/'result.json').read_text())
    assert len(result['cells']) == 4 and len(result['rows']) == 8
    ok = [r for r in result['rows'] if r['status'] == 'ok']
    assert len(ok) == 4 and all(r['join'] == 'whole' for r in ok)
    assert {r['status'] for r in result['rows'] if r['join'] == 'data'} == {'not-applicable'}
    assert all(r['scores']['frames']['truth'] == 2 and r['scores']['frames']['found'] == 1 for r in ok)
    assert all(c['delays'] == D for c in result['cells'])
    assert all(r['scores']['time_error_s']['max'] <= .011 for r in ok)
    assert result['cells'][0]['wav_sha256']['whole'] != result['cells'][1]['wav_sha256']['whole']
    assert 'stub awgn/1 whole: 30 0.50, A20/B5 0.50' in (tmp_path/'run'/'summary.txt').read_text()
    assert mc.main(['run', str(tmp_path/'run')]) == 2 and 'already has a result' in capsys.readouterr().err
    events = source.joinpath('events.jsonl').read_bytes()
    source.joinpath('events.jsonl').write_text('')
    (tmp_path/'run'/'result.json').unlink()
    import shutil
    shutil.rmtree(tmp_path/'run'/'cells')
    assert mc.main(['run', str(tmp_path/'run')]) == 2 and 'changed since it was planned' in capsys.readouterr().err
    assert not (tmp_path/'run'/'cells').exists()
    source.joinpath('events.jsonl').write_bytes(events)
    assert mc.main(['run', str(tmp_path/'run')]) == 0


def test_peer_free_monitor_runs_a_data_join_and_reports_bad_monitors(tmp_path, monkeypatch, capsys):
    import sys
    bad = 'print(\'{"t_s": 1, "payload": 1234}\')'
    huge = 'print(\'{"t_s": 1e308}\')'
    monkeypatch.setitem(mc.MONITORS, 'bad', dict(argv=lambda wav: [sys.executable, '-c', bad], parse=mc.json_rows, sha256='0'*64))
    monkeypatch.setitem(mc.MONITORS, 'late', dict(argv=lambda wav: [sys.executable, '-c', 'print(\'{"t_s": 2.8}\')'],
                                                parse=mc.json_rows, sha256='0'*64))
    monkeypatch.setitem(mc.MONITORS, 'huge', dict(argv=lambda wav: [sys.executable, '-c', huge], parse=mc.json_rows, sha256='0'*64))
    source = attempt(tmp_path)
    (tmp_path/'monitor.toml').write_text(f'attempts = ["{source}"]\nmonitors = ["stub", "bad", "huge", "late"]\nsnr_db = [30]\n'
                                         'joins = ["whole", "data"]\n')
    assert mc.main(['plan', str(tmp_path/'monitor.toml'), '--out', str(tmp_path/'run')]) == 0
    mix = mc.mix
    monkeypatch.setattr(mc, 'mix', lambda *a: (_ for _ in ()).throw(RuntimeError('mixing failed')))
    assert mc.main(['run', str(tmp_path/'run')]) == 2 and 'mixing failed' in capsys.readouterr().err
    assert not (tmp_path/'run'/'cells').exists()
    monkeypatch.setattr(mc, 'mix', mix)
    assert mc.main(['run', str(tmp_path/'run')]) == 1
    rows = {(r['monitor'], r['join']): r for r in json.loads((tmp_path/'run'/'result.json').read_text())['rows']}
    assert {r['status'] for (m, _), r in rows.items() if m in ('bad', 'huge')} == {'monitor-error'}
    assert (rows['late', 'whole']['status'], rows['late', 'data']['status']) == ('ok', 'monitor-error')
    assert 'row 1: payload is not hex' in rows['bad', 'whole']['detail']
    assert rows['huge', 'data']['status'] == 'monitor-error' and 'row 1: t_s' in rows['huge', 'data']['detail']
    whole, data = rows['stub', 'whole'], rows['stub', 'data']
    assert (whole['scores']['frames']['truth'], whole['scores']['frames']['found']) == (2, 2)
    assert data['join_s'] == pytest.approx(1.5+2400/RATE)
    assert data['scores']['frames'] | dict(by_sender=None, by_type=None) == dict(
        truth=1, found=1, found_intact=None, by_sender=None, by_type=None)
    assert data['scores']['time_error_s']['max'] <= .011
    late = attempt(tmp_path/'late', connected=2.5)
    (tmp_path/'late.toml').write_text(f'attempts = ["{late}"]\nmonitors = ["stub"]\njoins = ["data"]\n')
    assert mc.main(['plan', str(tmp_path/'late.toml'), '--out', str(tmp_path/'late-run')]) == 0
    assert mc.main(['run', str(tmp_path/'late-run')]) == 0
    row, = json.loads((tmp_path/'late-run'/'result.json').read_text())['rows']
    assert (row['status'], row['detail']) == ('not-applicable', 'no keying followed the opening')


def test_peer_free_monitor_is_a_listed_command():
    here = Path(mc.__file__).parent
    for name in ('cli.py', 'console.py'):
        assert 'monitor' in (here/name).read_text()
    assert 'monitor_conformance_checks.py' in (here/'interop_kit.py').read_text()
