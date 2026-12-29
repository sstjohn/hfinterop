# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Checks of the bench itself and, unless deselected with -k peer_free, of the prepared implementations."""
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

import numpy as np
import pytest

from weak_signal import analysis, cli, planning, protocol, running, sources, stats, waveform
from weak_signal.protocol import FT8, MODES, WSPR

HERE = Path(__file__).resolve().parent


@pytest.fixture(scope='module')
def prepared():
    try:
        return {name: sources.validate(name) for name in sources.pins()}
    except RuntimeError as error:
        pytest.skip(str(error))


@pytest.fixture(scope='module')
def generator():
    try:
        return sources.generator()
    except RuntimeError as error:
        pytest.skip(str(error))


@pytest.fixture(scope='module')
def plan(prepared):
    return planning.build(slots=1, noise_slots=1)


def stand_in(tmp_path, decodes, wav=None):
    """A declaration whose encoder copies a prepared WAV file and whose decoder prints fixed decodes."""
    (tmp_path / 'decodes.json').write_text(json.dumps(decodes))
    path = tmp_path / 'stand-in.toml'
    path.write_text(f"""schema = "hfinterop.weak-signal/1"
name = "stand-in"
modes = ["WSPR"]
[encode]
command = ["{{python}}", "-c", "import shutil, sys; shutil.copy(sys.argv[1], sys.argv[2])", {json.dumps(str(wav))}, "{{wav}}"]
[decode]
command = ["{{python}}", "-c", "import sys; print(open(sys.argv[1]).read())", {json.dumps(str(tmp_path / 'decodes.json'))}]
dt_origin = "nominal"
snr_calibrated = true
""")
    return planning.build([path], modes=['WSPR'], slots=1, noise_slots=1)


def messages(mode):
    return [message for kind, group in planning.MESSAGES[mode].items() if kind not in planning.UNDESCRIBED
            for message in group]


def test_peer_free_described_numbers():
    assert (FT8.spacing_hz, FT8.symbol_s, FT8.duration_s) == (6.25, .16, 12.64)
    assert FT8.tones * FT8.spacing_hz == FT8.bandwidth_hz == 50
    assert WSPR.duration_s == pytest.approx(110.592) and WSPR.spacing_hz == pytest.approx(1.4648, abs=5e-5)
    assert WSPR.tones * WSPR.spacing_hz == pytest.approx(5.9, abs=.05)
    assert len(protocol.WSPR_SYNC) == len(set(protocol.INTERLEAVE)) == 162
    assert len(protocol.FT8_DATA) * 3 == 174
    assert sorted(protocol.COSTAS) == list(range(7))
    assert len({(j - i, protocol.COSTAS[j] - protocol.COSTAS[i]) for i in range(7) for j in range(i + 1, 7)}) == 21


def test_peer_free_ft8_message_layout():
    grid = protocol.ft8_bits('CQ K1ABC FN42')
    assert int(grid[:28], 2) == 2 and grid[28] == '0' and int(grid[-3:], 2) == 1
    assert int(grid[29:57], 2) == protocol.c28('K1ABC')
    assert int(grid[59:74], 2) == 10342
    kinds = {message: (int(bits[-3:], 2), int(bits[71:74], 2)) for message in messages('FT8')
             for bits in [protocol.ft8_bits(message)]}
    assert all(len(protocol.ft8_bits(message)) == 77 for message in kinds)
    assert kinds['TNX BOB 73 GL'] == (0, 0)
    assert {kinds[m][0] for m in ('CQ YW18FIFA', '<W9XYZ> PJ4/K1ABC RRR', 'CQ K1ABC/MM')} == {4}
    assert {kinds[m][0] for m in ('W9XYZ <PJ4/K1ABC> -11', 'K1ABC/R W9XYZ EN37')} == {1}
    assert kinds['CQ G4ABC/P IO91'][0] == 2 and kinds['<PA9XYZ> <G4ABC/P> 570123 IO91NP'][0] == 5


def test_peer_free_ft8_fields_match_the_authors_examples():
    assert protocol.c28('K1ABC') == 10214965
    assert [protocol.callsign_hash('PJ4/K1ABC', width) for width in (10, 12, 22)] == [346, 1387, 1420834]
    assert [protocol.callsign_hash('YW18FIFA', width) for width in (10, 12, 22)] == [188, 753, 771524]
    assert protocol.grid('FN42') == 10342 and protocol.grid('IO91NP') == 9153543
    assert protocol.ft8_bits('TNX BOB 73 GL')[:71] == '01100011111011011100111011100010101001001010111000000111111101010000000'
    assert protocol.crc14('00000000000000000000000000100000010011011111110011011100100010100001010000001') == '01010101111001'


def test_peer_free_ft8_acknowledgments_are_codes_not_locators():
    codes = {word: int(protocol.ft8_bits(f'K1ABC W9XYZ {word}'.strip())[59:74], 2) for word in ('', 'RRR', 'RR73', '73')}
    assert list(codes.values()) == [protocol.GRIDS + code for code in (1, 2, 3, 4)]


def test_peer_free_ft8_free_text_is_reversible():
    value = int(protocol.ft8_bits('TNX BOB 73 GL')[:71], 2)
    text = ''
    while value:
        value, at = divmod(value, 42)
        text = (' ' + protocol.ALNUM + '+-./?')[at] + text
    assert text == 'TNX BOB 73 GL'


def test_peer_free_ft8_low_reports_and_directed_cq():
    report = {value: int(protocol.ft8_bits(f'K1ABC W9XYZ {value:+03d}')[59:74], 2) - protocol.GRIDS for value in (-30, -31, -50, 49)}
    assert report == {-30: 5, -31: 105, -50: 86, 49: 84}
    cq = protocol.ft8_bits('CQ DX K1ABC')
    assert int(cq[:28], 2) == 1003 + protocol.number('  DX', ' ' + protocol.LETTERS)
    assert int(cq[29:57], 2) == protocol.c28('K1ABC') and int(cq[59:74], 2) == protocol.GRIDS + 1


@pytest.mark.parametrize('message', ['K1ABC W9XYZ -51', 'CQ G4ABC/P K1ABC/R FN42 IO91', 'THIS TEXT IS TOO LONG', 'K1ABC!'])
def test_peer_free_ft8_refuses_what_no_type_carries(message):
    with pytest.raises(ValueError):
        protocol.ft8_bits(message)


def test_peer_free_a_cq_hash_carries_nothing():
    sent = protocol.ft8_bits('CQ PJ4/K1ABC')
    assert protocol.agrees(FT8, sent, '1' * 12 + sent[12:])
    reply = protocol.ft8_bits('<W9XYZ> PJ4/K1ABC RRR')
    assert not protocol.agrees(FT8, reply, '1' * 12 + reply[12:])


def test_peer_free_checksum_leaves_no_remainder():
    for message in messages('FT8'):
        bits = protocol.ft8_bits(message)
        value = int(bits + '00000' + protocol.crc14(bits), 2)
        while value.bit_length() > 14:
            value ^= protocol.CRC14 << value.bit_length() - 15
        assert value == 0


@pytest.mark.parametrize('message', messages('WSPR'))
def test_peer_free_wspr_symbols_read_back(message):
    bits = protocol.wspr_bits(message)
    symbols = protocol.wspr_symbols(bits)
    assert len(bits) == 50 and protocol.wspr_read(symbols) == bits
    assert ''.join(str(symbol & 1) for symbol in symbols) == protocol.WSPR_SYNC
    assert protocol.wspr_read([*symbols[:80], symbols[80] ^ 2, *symbols[81:]]) is None


@pytest.mark.parametrize('message', ['K1ABC FN42 36', 'PJ4/K1ABC/P 37', 'K1ABC/MM 37', 'K1ABC FN4 37', '<K1ABC> FN42 37',
                                     '<PJ4/K1ABC/QRP> FN42AX 37'])
def test_peer_free_wspr_refuses_what_no_type_carries(message):
    with pytest.raises(ValueError):
        protocol.wspr_bits(message)


@pytest.mark.parametrize('mode, freq_hz, offset_s', [(FT8, 1000., 0.), (FT8, 1503.1, .3), (WSPR, 1500., 0.), (WSPR, 1433.3, -.4)])
def test_peer_free_analysis_recovers_a_transmission(mode, freq_hz, offset_s):
    symbols = waveform.integers(mode.symbols, mode.tones, test='analysis').tolist()
    symbols[:mode.tones] = range(mode.tones)
    found = analysis.measure(mode, waveform.synthesize(mode, symbols, freq_hz, offset_s=offset_s))
    assert found['symbols'] == symbols
    assert set(running.compare(mode, found, freq_hz)) == ({'start_s'} if offset_s else set())
    assert found['start_s'] == pytest.approx(mode.start_s + offset_s, abs=.001)


@pytest.mark.parametrize('change, seen', [
    (dict(spacing=1.02), 'spacing_hz'), (dict(stretch=1.002), 'symbol_s'), (dict(freq_hz=1501.), 'lowest_hz')])
def test_peer_free_analysis_notices_a_wrong_transmission(change, seen):
    symbols = [k % 8 for k in range(79)]
    size = round(FT8.symbol_samples * change.get('stretch', 1))
    tone = np.repeat(symbols, size) * FT8.spacing_hz * change.get('spacing', 1) + change.get('freq_hz', 1500.)
    slot = np.zeros(FT8.slot_s * protocol.RATE)
    slot[6000:6000 + tone.size] = .5 * np.sin(2 * np.pi * np.cumsum(tone) / protocol.RATE)
    assert seen in running.compare(FT8, analysis.measure(FT8, slot), 1500.)


def other_signals(mode, generator):
    at = np.arange(mode.slot_s * protocol.RATE) / protocol.RATE
    for audio in (np.sin(2 * np.pi * 1500 * at), np.sin(2 * np.pi * (1000 + 40 * at) * at), waveform.noise(at.size, test='other')):
        found = analysis.measure(mode, audio * .5)
        assert found is None or protocol.read(mode, found['symbols'], generator) is None


def test_peer_free_other_signals_hold_no_wspr_message():
    other_signals(WSPR, None)


def test_other_signals_hold_no_ft8_message(generator):
    other_signals(FT8, generator)


def test_peer_free_silence_holds_no_transmission():
    assert analysis.measure(FT8, np.zeros(FT8.slot_s * protocol.RATE)) is None


def test_peer_free_noise_level_and_repeatability():
    first, again = (waveform.noise(120000, test='level', slot=1) for _ in range(2))
    assert np.array_equal(first, again) and not np.array_equal(first, waveform.noise(120000, test='level', slot=2))
    density = np.mean(first ** 2) / (protocol.RATE / 2)
    power = waveform.amplitude(-10.) ** 2 / 2
    assert 10 * math.log10(power / (density * 2500)) == pytest.approx(-10., abs=.1)


def test_peer_free_drift_is_first_to_last():
    signal = waveform.synthesize(WSPR, [0] * 162, 1500., drift_hz=4.)
    keyed = signal[protocol.RATE:protocol.RATE + 162 * 8192]
    phase = np.unwrap(np.angle(analysis.analytic(keyed)))
    rate = analysis.smooth(np.diff(phase) * protocol.RATE / (2 * np.pi), 12000)
    middle = rate[60000:-60000]
    assert (middle[-1] - middle[0]) / middle.size * keyed.size == pytest.approx(4., abs=.02)


def test_peer_free_wav_files_are_strict(tmp_path):
    signal = waveform.synthesize(FT8, [0] * 79, 1500.)
    assert np.allclose(waveform.load(waveform.write(tmp_path / 'a.wav', signal)), signal, atol=1 / 32767)
    with pytest.raises(RuntimeError, match='clips'):
        waveform.write(tmp_path / 'b.wav', signal * 3)


def test_peer_free_rates_and_thresholds():
    assert stats.upper_bound(0, 100) == pytest.approx(1 - .05 ** .01)
    assert stats.binomial_tail(3, 50, stats.upper_bound(3, 50)) == pytest.approx(.05)
    assert stats.rising([0, .4, .2, 1]) == pytest.approx([0, .3, .3, 1])
    assert stats.crossing([-3, -2, -1], [0, .25, .75]) == pytest.approx(-1.5)
    assert stats.crossing([-3, -2], [.6, 1]) == -math.inf and stats.crossing([-3, -2], [0, .4]) == math.inf
    decoded = [[int(draw < 25 * k) for draw in waveform.integers(200, 100, test='threshold', k=k)] for k in range(5)]
    point = stats.threshold([-4, -3, -2, -1, 0], decoded, 1, test='threshold')
    assert point['low_db'] <= point['snr_db'] <= point['high_db'] and point['snr_db'] == pytest.approx(-2, abs=.4)


def test_peer_free_unresolved_hashes_match_text():
    assert running.heard_as('<W9XYZ> YW18FIFA', '<...> YW18FIFA')
    assert not running.heard_as('CQ PJ4/K1ABC', 'CQ <...>')


def test_peer_free_declarations_are_checked(tmp_path):
    path = tmp_path / 'other.toml'
    path.write_text('schema = "hfinterop.weak-signal/1"\nname = "other"\nmodes = ["FT8"]\n[decode]\ncommand = ["x", "{snr}"]\n'
                    'dt_origin = "slot"\nsnr_calibrated = false\n')
    with pytest.raises(ValueError, match='snr'):
        planning.declaration(path)
    path.write_text(path.read_text().replace('{snr}', '{wav}'))
    assert planning.declaration(path)['decode'] == dict(command=['x', '{wav}'], not_offered={}, dt_origin='slot',
                                                        snr_calibrated=False)
    good = path.read_text()
    for change in (('"slot"', '"file"'), ('false', '"no"'), ('dt_origin = "slot"\n', '')):
        path.write_text(good.replace(*change))
        with pytest.raises(ValueError, match='dt_origin'):
            planning.declaration(path)
    path.write_text(good)
    path.write_text(path.read_text().replace('FT8', 'JT65'))
    with pytest.raises(ValueError):
        planning.declaration(path)


def test_peer_free_message_text_is_never_a_template():
    assert running.argv(['{message}', '{wav}'], message='{wav}', wav='/tmp/x') == ['{wav}', '/tmp/x']


def test_peer_free_bits_are_text_or_hex():
    assert running.bit_string('f70c238b0d194', 50) == protocol.wspr_bits('K1ABC FN42 37')
    assert running.bit_string(None, 50) is None
    with pytest.raises(RuntimeError):
        running.bit_string('f7', 50)


def test_peer_free_setup_errors_exit_2(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('HFMODEM_INTEROP_CACHE', str(tmp_path))
    sources.generator.cache_clear()
    assert cli.main(['plan', '--out', str(tmp_path / 'plan.json')]) == 2
    assert cli.main(['run', str(tmp_path / 'absent.json'), '--out', str(tmp_path / 'run')]) == 2
    sources.generator.cache_clear()


def test_peer_free_reports_follow_the_declared_conventions():
    hit = dict(freq_hz=1001., dt_s=.75, snr_db=7.)
    slot = dict(dt_origin='slot', snr_calibrated=False)
    assert running.reported(FT8, slot, hit, 1000., .2, -15) == dict(freq_hz=1., dt_s=.05, snr_db=None, reported_snr_db=7.)
    nominal = dict(dt_origin='nominal', snr_calibrated=True)
    assert running.reported(WSPR, nominal, hit, 1000., .5, 5) == dict(freq_hz=1., dt_s=.25, snr_db=2., reported_snr_db=7.)


def test_peer_free_transmission_findings_are_per_encoder():
    rows = [dict(part='encoding', mode='FT8', encoder='e', message_class='c', message=message, status='as-written',
                 outside={'start_s': dict(measured=measured, written=.5)}, decoders={})
            for message, measured in (('A', 1.18), ('B', 1.19))]
    assert running.findings(rows) == [dict(mode='FT8', encoder='e', kind='transmission', quantity='start_s', written=.5,
                                           measured=[1.18, 1.19], messages=2)]


def test_peer_free_no_codeword_is_the_encoders_finding_alone(tmp_path):
    message = 'K1ABC FN42 37'
    symbols = protocol.wspr_symbols(protocol.wspr_bits(message))
    symbols[80] ^= 2
    sent = waveform.write(tmp_path / 'sent.wav', waveform.synthesize(WSPR, symbols, 1500.))
    plan = stand_in(tmp_path, [dict(bits=None, text='K1ABC FN42 37', freq_hz=1500, dt_s=0, snr_db=0)], sent)
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    row = running.exchange(plan, WSPR, 'stand-in', 'type 1', message, scratch)
    assert row['status'] == 'no-codeword' and row['decoders']['stand-in']['status'] == 'nothing-sent'
    assert [item['kind'] for item in running.findings([row])] == ['encoder-no-codeword']


def test_peer_free_an_undescribed_message_is_recorded_as_sent(tmp_path):
    message, sent = '<K1ABC> FN42 37', protocol.wspr_bits('K1ABC FN42 37')
    with pytest.raises(ValueError):
        protocol.wspr_bits(message)
    assert message in planning.MESSAGES['WSPR']['type 3, 4-character locator']
    wav = waveform.write(tmp_path / 'sent.wav', waveform.synthesize(WSPR, protocol.wspr_symbols(sent), 1500.))
    plan = stand_in(tmp_path, [dict(bits=sent, text='K1ABC FN42 37', freq_hz=1500, dt_s=0, snr_db=0)], wav)
    rows = []
    for encoder in (planning.WRITTEN, 'stand-in'):
        scratch = tmp_path / encoder
        scratch.mkdir()
        rows.append(running.exchange(plan, WSPR, encoder, 'type 3, 4-character locator', message, scratch))
    assert rows[0]['status'] == 'not-applicable' and 'decoders' not in rows[0]
    assert rows[1]['status'] == 'not-described' and rows[1]['on_air_bits'] == sent and rows[1]['written_bits'] is None
    assert rows[1]['decoders']['stand-in']['status'] == 'other-text'
    assert [item['kind'] for item in running.findings(rows)] == ['encoder-not-described', 'decoder-other-text']


def test_peer_free_a_sweep_slot_scores_declared_reports(tmp_path):
    first = planning.TRAFFIC['WSPR'][0]
    plan = stand_in(tmp_path, [dict(bits=protocol.wspr_bits(first), text=first, freq_hz=1502, dt_s=.5, snr_db=-27)])
    row = running.noisy(plan, WSPR, 'centred', -30, 0, tmp_path)
    assert row['decoders']['stand-in']['decoded'] == 1
    assert row['decoders']['stand-in']['reported'] == [dict(freq_hz=2., dt_s=.5, snr_db=3., reported_snr_db=-27.)]
    alone = running.noisy(plan, WSPR, None, None, 0, tmp_path)
    assert alone['decoders']['stand-in']['decoded'] == 0 and len(alone['decoders']['stand-in']['false']) == 1


def generators(tmp_path, ft8_lib=None, wsjtx=None):
    for path, rows, line in ((next(iter(sources.GENERATORS)), ft8_lib, lambda row: f'{row:091b}'),
                             (list(sources.GENERATORS)[1], wsjtx, lambda row: f'"{row << 1:023x}",')):
        if rows is not None:
            (tmp_path / 'weak-signal' / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / 'weak-signal' / path).write_text('\n'.join(map(line, rows)) + '\n')


def test_peer_free_either_generator_copy_serves(tmp_path, monkeypatch):
    monkeypatch.setenv('HFMODEM_INTEROP_CACHE', str(tmp_path))
    rows = waveform.integers(83, 2**31, test='generator').tolist()
    for given, expected in ((dict(ft8_lib=rows), rows), (dict(wsjtx=rows), rows), (dict(ft8_lib=rows, wsjtx=rows), rows),
                            (dict(ft8_lib=rows, wsjtx=rows[::-1]), RuntimeError), ({}, RuntimeError)):
        for old in (tmp_path / 'weak-signal').rglob('*.*'):
            old.unlink()
        generators(tmp_path, **given)
        sources.generator.cache_clear()
        if expected is RuntimeError:
            with pytest.raises(RuntimeError):
                sources.generator()
        else:
            assert sources.generator() == tuple(expected)
    sources.generator.cache_clear()


def test_peer_free_peer_checks_skip_without_setup(tmp_path):
    done = subprocess.run([sys.executable, '-m', 'pytest', '-q', '--noconftest', '-p', 'no:cacheprovider', '-rs',
                           str(HERE / 'checks.py'), '-k', 'not peer_free'], cwd=HERE.parent, capture_output=True, text=True,
                          env={**os.environ, 'HFMODEM_INTEROP_CACHE': str(tmp_path)})
    assert done.returncode == 0 and ' skipped' in done.stdout and 'passed' not in done.stdout, done.stdout[-2000:]
    assert 'weak-signal setup' in done.stdout


def test_peer_free_files_carry_their_licence():
    for path in HERE.iterdir():
        if path.suffix in ('.py', '.c', '.toml'):
            first, second = path.read_text().splitlines()[:2]
            comment = '/* {} */' if path.suffix == '.c' else '# {}'
            assert first == comment.format('SPDX-License-Identifier: AGPL-3.0-only'), path
            assert second == comment.format('SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)'), path


def test_ft8_symbols_read_back(generator):
    for message in messages('FT8'):
        bits = protocol.ft8_bits(message)
        symbols = protocol.ft8_symbols(bits, generator)
        assert len(symbols) == 79 and protocol.ft8_read(symbols, generator) == bits
        assert protocol.ft8_read([*symbols[:20], symbols[20] ^ 1, *symbols[21:]], generator) is None


def test_receipts_bind_the_builds(prepared):
    for name, receipt in prepared.items():
        assert receipt['pin'] == sources.pins()[name] and receipt['products']


@pytest.fixture(scope='module')
def exchanges(plan):
    rows = [running.perform(plan, task) for task in running.schedule(plan) if task[0] == 'exchange']
    assert [row for row in rows if row['part'] == 'error'] == []
    return rows


def test_described_transmissions_measure_as_described(exchanges):
    mine = [row for row in exchanges if row['encoder'] == planning.WRITTEN and row['message_class'] not in planning.UNDESCRIBED]
    assert mine and all(row['status'] == 'as-written' and not row['outside'] for row in mine)


def test_every_decoder_returns_the_transmitted_bits(exchanges):
    seen = 0
    for row in exchanges:
        if row['message_class'] in planning.UNDESCRIBED:
            continue
        for decoder, result in row.get('decoders', {}).items():
            assert row['on_air_bits'] in [item['bits'] for item in result['decodes']], (decoder, row['message'])
            seen += 1
    assert seen


def test_every_departure_becomes_a_finding(exchanges):
    found = running.findings(exchanges)
    for row in exchanges:
        mine = [item for item in found if (item['encoder'], item.get('message')) == (row['encoder'], row['message'])]
        assert bool(mine) == bool(row['status'] not in ('as-written', 'not-applicable')
                                  or any(result['status'] in ('missed', 'other-text') or result['others']
                                         for result in row.get('decoders', {}).values()))
        for quantity in row.get('outside', {}):
            assert any(item['kind'] == 'transmission' and (item['encoder'], item['quantity']) == (row['encoder'], quantity)
                       for item in found)


@pytest.mark.parametrize('mode', MODES)
def test_sweep_ends_bracket_decoding(plan, mode, tmp_path):
    spec = plan['modes'][mode]
    for snr, wanted in ((spec['snr_db'][0] - 4, 0), (spec['snr_db'][-1] + 6, 1)):
        row = running.noisy(plan, MODES[mode], 'centred', snr, 0, tmp_path)
        assert all(result['decoded'] == wanted for result in row['decoders'].values())


def test_a_run_repeats_byte_for_byte(prepared, tmp_path):
    small = planning.build(modes=['FT8'], slots=1, noise_slots=2)
    small['modes']['FT8'].update(snr_db=[-20, -14], conditions={'centred': planning.STILL})
    small = json.loads(running.dump(small))
    for name, workers in (('a', 1), ('b', 2)):
        running.run(small, tmp_path / name, workers)
    for name in ('plan.json', 'trials.jsonl', 'result.json'):
        assert (tmp_path / 'a' / name).read_bytes() == (tmp_path / 'b' / name).read_bytes()
    status = running.load(tmp_path / 'a')['status']
    done = subprocess.run([sys.executable, '-m', 'weak_signal', 'results', str(tmp_path / 'a')], cwd=HERE.parent, capture_output=True)
    assert done.returncode == cli.EXIT[status]
