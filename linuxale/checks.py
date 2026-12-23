# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import hashlib
import io
import tarfile

import numpy as np
import pytest

from interop_kit import validate_kestrel_imports

validate_kestrel_imports()

import contacts
import decoder
import paths
import prepare
import run
from hfmodem.bateleur.ale import words as W

CALL = [('TO', 'JOE'), ('TO', 'JOE'), ('TIS', 'SAM')]


def output(items):
    return ''.join(f'[08:14:04] [{label}] {text}\n' for label, text in items).encode('latin-1')


@pytest.fixture
def prepared():
    try:
        return paths.validate()
    except RuntimeError as error:
        pytest.skip(str(error))


def test_peer_free_missing_setup_is_reported(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, 'RECEIPT', tmp_path / 'missing.json')
    with pytest.raises(RuntimeError, match='setup'):
        paths.validate()


def test_peer_free_receipt_must_match_the_built_files(monkeypatch, tmp_path):
    for name in (*paths.DECODERS.values(), paths.TABLES):
        (tmp_path / name).write_bytes(name.encode())
    monkeypatch.setattr(paths, 'BUILD', tmp_path)
    monkeypatch.setattr(paths, 'RECEIPT', tmp_path / 'build.json')
    prepare.write_receipt(paths.RECEIPT, dict(archive_sha256=paths.ARCHIVE_SHA256, products=paths.products(),
                                              adapter_inputs=paths.adapter_inputs()))
    assert paths.validate()['products'] == paths.products()
    (tmp_path / paths.TABLES).write_bytes(b'changed')
    with pytest.raises(RuntimeError, match='changed'):
        paths.validate()


def test_peer_free_setup_refuses_another_archive(tmp_path):
    other = tmp_path / 'other.tar.gz'
    other.write_bytes(b'not LinuxALE')
    with pytest.raises(RuntimeError, match='checksum'):
        prepare.archive_bytes(other)


def test_peer_free_extraction_takes_only_pinned_files(monkeypatch, tmp_path):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w:gz') as archive:
        for name in ('main.c', '../escape'):
            member = tarfile.TarInfo(f'LinuxALE/{name}')
            member.size = 4
            archive.addfile(member, io.BytesIO(b'text'))
    monkeypatch.setattr(prepare, 'FILES', {'main.c': hashlib.sha256(b'text').hexdigest()})
    prepare.extract(raw.getvalue(), tmp_path / 'a')
    assert [p.name for p in tmp_path.rglob('*') if p.is_file()] == ['main.c']
    monkeypatch.setattr(prepare, 'FILES', {'main.c': '0' * 64})
    with pytest.raises(RuntimeError, match='main.c'):
        prepare.extract(raw.getvalue(), tmp_path / 'b')


@pytest.mark.parametrize('word,expected', [
    (W.word(W.TWAS, 'SAM'), ('TWS', 'SAM')),
    (W.word(W.DATA, 'K@@'), ('DATA', 'K@@')),
    (W.word(W.DATA, 'T A'), None),
    (W.word(W.CMD, 'T A'), ('CMD', 'T A')),
    (W.word(W.CMD, 'A\0B'), ('CMD', 'A')),
])
def test_peer_free_printed_words(word, expected):
    assert decoder.shown(word) == expected


def test_peer_free_output_with_newlines_in_a_command():
    items = [('TO', 'JOE'), ('CMD', 'a\n\n'), ('TIS', 'SAM')]
    assert decoder.parse(output(items)) == items
    assert decoder.parse(b'') == []


def test_peer_free_padding_fills_whole_reads_after_a_second_of_silence():
    for size in (0, 1, 7999, 8000, 12345):
        audio = decoder.padded(np.ones(size))
        assert (2 * audio.size + decoder.HEADER_BYTES) % decoder.READ_BYTES == 0
        assert audio.size - size >= decoder.RATE and not audio[size:].any()


@pytest.mark.parametrize('reading,wrong,complete,false', [
    (CALL, 0, 1, 0),
    (CALL[1:], 0, 0, 0),
    ([], 0, 0, 0),
    ([CALL[0], ('CMD', 'g\b!'), *CALL[1:]], 0, 1, 1),
    ([CALL[2], CALL[0]], 1, 0, 0),
    ([*CALL, CALL[2]], 1, 0, 0),
    ([('TO', 'JOB')], 1, 0, 0),
])
def test_peer_free_scoring(reading, wrong, complete, false):
    judged = decoder.score([reading], W.call('JOE', 'SAM'))
    assert (judged['wrong_readings'], judged['complete_readings'], judged['false_commands']) == (wrong, complete, false)


def test_peer_free_symbol_timing_decoder_needs_most_contacts_whole():
    words = W.call('JOE', 'SAM')
    half = decoder.score([CALL, CALL[1:]], words)
    most = decoder.score([CALL, CALL, CALL[1:]], words)
    assert not decoder.acceptable('symbol-timing', half) and decoder.acceptable('symbol-timing', most)
    assert decoder.acceptable('stock', half)
    assert not decoder.acceptable('stock', decoder.score([CALL, [('TO', 'JOB')]], words))
    assert not decoder.acceptable('stock', decoder.score([[]], [W.word(W.DATA, 'T A')]))


def cell(missing=(), status='pass', control=False):
    return dict(status=status, control=control, decoders=dict(stock=dict(missing=[list(item) for item in missing])))


@pytest.mark.parametrize('cells,status,never', [
    ([cell([CALL[0]]), cell([CALL[2]])], 'pass', []),
    ([cell([CALL[0], CALL[2]]), cell([CALL[2]])], 'incomplete', [['TIS', 'SAM']]),
    ([cell(), cell(status='fail')], 'fail', []),
    ([cell([CALL[0]], control=True)], 'pass', []),
])
def test_peer_free_case_status(cells, status, never):
    assert run.case_status(cells) == dict(status=status, stock_never_read=never)


def test_peer_free_an_abnormal_decoder_end_fails_its_case_and_keeps_the_run(monkeypatch, tmp_path):
    from concurrent.futures import Future
    endings = iter([(output(CALL), 'status 139, b\'\''), *[(output(CALL), None)] * 3])
    monkeypatch.setattr(decoder, 'decode', lambda binary, path: next(endings))
    contact = contacts.CASES['call']()
    result = run.cell('call', 'clean', contact, tmp_path / 'cell', alignments=2)
    judged = result['decoders']['stock']
    assert result['status'] == judged['status'] == 'fail' and judged['abnormal_ends'] == {'0': "status 139, b''"}
    assert result['decoders']['symbol-timing']['abnormal_ends'] == {}
    assert 'ended abnormally' in run.summary([dict(case='call', status='fail', cells=[result], stock_never_read=[])],
                                             dict(agree=True, codewords=1, error_patterns=1))
    failed = dict(case='x', cells=[], status='fail', stock_never_read=[], error='RuntimeError: gone')
    assert 'RuntimeError: gone' in run.summary([failed], dict(agree=True, codewords=1, error_patterns=1))


@pytest.mark.parametrize('name', ['call', 'amd-letters', 'sound-twas'])
def test_peer_free_contacts_complete_and_repeat(name):
    first, second = contacts.CASES[name](), contacts.CASES[name]()
    assert not first.problems and first.bursts == second.bursts
    assert np.array_equal(first.audio, second.audio)


def test_peer_free_call_is_a_three_way_handshake_and_a_farewell():
    contact = contacts.CASES['call']()
    assert [burst['station'] for burst in contact.bursts] == ['SAM', 'JOE', 'SAM', 'SAM']
    assert [W.preamble_of(burst['words'][-1]) for burst in contact.bursts] == [W.TIS] * 3 + [W.TWAS]


def test_peer_free_noise_differs_by_attempt_and_repeats_by_seed():
    audio = run.at_level(contacts.CONTROLS['reversed-bits']())
    a, b, again = (run.receive(audio, 10., 'x', attempt)[0] for attempt in (0, 1, 0))
    assert np.array_equal(a, again) and not np.array_equal(a, b) and a.size == audio.size
    assert run.receive(audio, 'clean', 'x', 0) == (audio, None)


def test_golay_tables_agree(prepared):
    assert decoder.tables(paths.BUILD / paths.TABLES)['agree']


@pytest.mark.parametrize('variant', paths.DECODERS)
def test_decoder_reads_a_call_and_not_the_control(prepared, tmp_path, variant):
    for name, contact in (('call', contacts.CASES['call']()), ('control', contacts.CONTROLS['reversed-bits']())):
        path = tmp_path / f'{name}.wav'
        decoder.write_wav(path, run.at_level(contact))
        output, abnormal = decoder.decode(paths.BUILD / paths.DECODERS[variant], path)
        read = decoder.parse(output)
        assert abnormal is None
        assert bool(read) == (name == 'call')
        assert decoder.in_order(read, list(map(decoder.shown, contact.words)))
