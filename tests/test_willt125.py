# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""peer_free tests need hfmodem only; the rest need the kit's prepared modem."""
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from interop_kit import validate_kestrel_imports  # noqa: E402
from willt125 import pair, paths, station, symbols  # noqa: E402

validate_kestrel_imports()
HEARD = dict(mode='600S', complete=True)


@pytest.fixture(scope='module')
def modem():
    try:
        paths.validate()
    except RuntimeError as error:
        pytest.skip(str(error))


def test_peer_free_payload_is_repeatable_and_grows_by_extension():
    assert pair.payload(40) == pair.payload(200)[:40]
    assert pair.payload(40, 1) != pair.payload(40)


@pytest.mark.parametrize('got,receptions,findings', [
    (b'abcd', [HEARD], []),
    (b'', [], ['nothing-heard']),
    (b'abcdKe', [dict(HEARD, complete=False)], ['extra-bytes', 'no-eom']),
    (b'ab', [HEARD], ['lost-bytes']),
    (b'abxd', [HEARD], ['wrong-bytes']),
    (b'abcd', [HEARD, HEARD], ['split']),
    (b'abcd', [dict(HEARD, mode='600Z')], ['wrong-mode']),
])
def test_peer_free_judge(got, receptions, findings):
    assert pair.judge(b'abcd', got, receptions, '600S')[1] == findings


def test_peer_free_modes_are_bateleurs():
    from hfmodem.bateleur.spec import MODES110
    assert set(pair.MODES) == set(MODES110)


def test_peer_free_unknown_choices_are_refused():
    for args, options in ((('bateleur', 'other', '600S', 1), {}), (('bateleur', 'bateleur', '9600L', 1), {}),
                          (('bateleur', 'bateleur', '600S', 1), dict(gain=2))):
        with pytest.raises(ValueError):
            pair.trial(*args, **options)


@pytest.mark.parametrize('mode,options', [
    ('4800N', {}), ('600Z', {}), ('2400S', dict(framing='8N1')), ('1200S', dict(order='msb')),
    ('600S', dict(model='awgn/1', snr_db=20, offset_hz=30.)),
])
def test_peer_free_bateleur_hears_itself(mode, options):
    row = pair.trial('bateleur', 'bateleur', mode, 60, **options)
    assert row['delivered'], row['findings']
    if 'offset_hz' in options:
        assert abs(row['receptions'][0]['offset_hz'] - 30) < 1


def test_peer_free_block_size_does_not_change_reception(monkeypatch):
    audio = np.concatenate([np.zeros(4800), station.send('2400S', b'block size') / 4, np.zeros(48000)])
    whole = station.receive('2400S', audio)
    monkeypatch.setattr(station, 'BLOCK', 331)
    assert station.receive('2400S', audio) == whole


def test_peer_free_split_sorts_differences():
    from hfmodem.bateleur import mil110
    from hfmodem.bateleur.spec import MODES110
    m = MODES110['2400S']
    a = np.concatenate([mil110.preamble(m), mil110.data_symbols(m, b'x')])
    b = a.copy()
    b[[-1, -49, -20, 700]] ^= 1
    row = symbols.split('2400S', a, b)
    assert (row['final_probe_symbols'], row['other_symbols']) == (2, 2)


def test_peer_free_setup_refuses_another_commit(tmp_path, monkeypatch):
    monkeypatch.setattr(paths.importlib.util, 'find_spec', lambda name: True)
    clone = tmp_path / 'clone'
    subprocess.run(['git', 'init', '-q', clone], check=True)
    subprocess.run(['git', '-C', clone, '-c', 'user.name=t', '-c', 'user.email=t@localhost',
                    'commit', '-q', '--allow-empty', '-m', 'other'], check=True)
    for name, value in dict(CACHE=tmp_path / 'c', SOURCE=tmp_path / 'c/source', RECEIPT=tmp_path / 'c/build.json').items():
        monkeypatch.setattr(paths, name, value)
    with pytest.raises(RuntimeError, match='git checkout failed'):
        paths.setup(clone)
    with pytest.raises(RuntimeError):
        paths.validate()


def test_peer_free_failed_setup_keeps_the_prepared_source(tmp_path, monkeypatch):
    monkeypatch.setattr(paths.importlib.util, 'find_spec', lambda name: True)
    for name, value in dict(CACHE=tmp_path / 'c', SOURCE=tmp_path / 'c/source', RECEIPT=tmp_path / 'c/build.json').items():
        monkeypatch.setattr(paths, name, value)
    (tmp_path / 'c/source').mkdir(parents=True)
    (tmp_path / 'c/source/kept').write_text('prepared')
    with pytest.raises(RuntimeError, match='git clone failed'):
        paths.setup(tmp_path / 'missing')
    assert (tmp_path / 'c/source/kept').read_text() == 'prepared'
    assert [p.name for p in (tmp_path / 'c').iterdir()] == ['source']


@pytest.mark.parametrize('options', [dict(offset_hz=5.), dict(model='awgn/1', snr_db=-3), dict(framing='GARBAGE'),
                                     dict(order='middle')])
def test_peer_free_bad_options_stop_before_the_output_exists(tmp_path, options):
    jobs = [(('bateleur', 'bateleur', '600S', 10), options)]
    with pytest.raises(ValueError):
        pair.matrix(tmp_path / 'out', jobs)
    assert not (tmp_path / 'out').exists()


def test_peer_free_an_empty_matrix_is_refused(tmp_path):
    with pytest.raises(ValueError, match='no trials'):
        pair.matrix(tmp_path / 'out', [])
    assert not (tmp_path / 'out').exists()


def test_peer_free_a_failed_trial_is_a_finding(monkeypatch):
    def broken(request):
        raise RuntimeError('the modem process exited with status 1')
    monkeypatch.setattr(pair, 'peer', broken)
    row = pair._run((('bateleur', 'willt125', '600S', 10), {}))
    assert row['findings'] == ['trial-error'] and not row['delivered']
    assert row['failures'] == ['RuntimeError: the modem process exited with status 1']
    assert 'trial-error' in pair.line(row)


def test_symbols_agree_outside_the_final_probes(modem):
    rows = symbols.compare(('4800N', '2400S', '1200L', '600Z', '300S', '150Z', '75S', '75L'))
    assert [row for row in rows if row['other_symbols']] == []


def test_recorded_modem_agrees_outside_the_final_probes(modem):
    row = symbols.recording()
    assert row['probe_symbols'] == 2400 and row['other_probe_differences'] == 0


@pytest.mark.parametrize('sender,receiver', [('bateleur', 'willt125'), ('willt125', 'bateleur')])
@pytest.mark.parametrize('mode,options', [
    ('2400S', {}), ('1200L', {}), ('600Z', {}), ('75S', {}), ('600S', dict(framing='8N1')),
    ('300S', dict(model='awgn/1', snr_db=10, offset_hz=-40.)),
])
def test_modems_hear_each_other(modem, sender, receiver, mode, options):
    row = pair.trial(sender, receiver, mode, 40, **options)
    assert row['delivered'], row['findings']


def test_bateleur_hears_4800(modem):
    assert pair.trial('willt125', 'bateleur', '4800N', 200)['delivered']


@pytest.mark.parametrize('size', [200, 205, 211])
def test_modem_hears_all_of_a_4800_message(modem, size):
    row = pair.trial('bateleur', 'willt125', '4800N', size)
    assert row['right_bytes'] == size


def test_peer_free_ber_link_plans_each_table_row_at_the_long_interleaver():
    import phy_ber
    from phy_requirements import requirement
    link = pair.Link()
    assert set(link.modes.values()) <= set(pair.MODES)
    row = requirement('mil-std-188-110-serial', '600-2ms-1hz')
    plan = phy_ber.make_plan(link, row=row)
    assert (plan['mode'], plan['model'], plan['snr_db'], plan['snr_reference_hz']) == \
        ('600L', 'watterson-poor-midlat/1', 7., 3000)
    assert len(plan['pairs']) == 4
    with pytest.raises(ValueError):
        link.transfer('bateleur', 'nobody', '600L', b'', dict(model='awgn/1', snr_db=7., snr_reference_hz=3000, seed=0))
