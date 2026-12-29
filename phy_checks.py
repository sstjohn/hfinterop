# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""The bit error counter, resynchronisation, intervals and verdicts, checked against an in-process fake modem."""
from dataclasses import dataclass, field
import json
import zlib

import numpy as np
import pytest
from scipy import stats

import phy_ber
from phy_ber import count, design, estimate, make_plan, pack, pattern, run, unpack, verdict
from phy_requirements import TABLES, channel, requirement, requirements
from verdict_stats import trials_needed, upper_bound


def naive(name, bits):
    n, k, inverted = phy_ber.PATTERNS[name]
    register, out = [1]*n, []
    for _ in range(bits):
        bit = register[k-1] ^ register[n-1]
        out.append(bit ^ inverted)
        register = [bit, *register[:-1]]
    return np.array(out, dtype=np.uint8)


@dataclass
class Fake:
    """A pass-through receiver that flips, slips and drops bits at known places, keeping the truth."""
    flips: float = 0.
    burst: int = 1
    slips: tuple = ()
    tail_lost: int = 0
    garbage_after: int | None = None
    truth: dict = field(default_factory=dict)

    def apply(self, bits, seed):
        rng = np.random.default_rng(seed)
        bits = bits.copy()
        starts = np.flatnonzero(rng.random(bits.size) < self.flips/self.burst)
        hit = np.zeros(bits.size, dtype=bool)
        for s in starts:
            hit[s:s+self.burst] = True
        bits[hit] ^= 1
        flipped = int(hit.sum())
        pieces, at, lost, inserted = [], 0, 0, 0
        for where, size in sorted(self.slips):
            pieces.append(bits[at:where])
            if size > 0:
                at, lost = where + size, lost + size
            else:
                pieces.append(rng.integers(0, 2, -size, dtype=np.uint8))
                at, inserted = where, inserted - size
        pieces.append(bits[at:bits.size - self.tail_lost])
        heard = np.concatenate(pieces)
        truth = dict(flipped=flipped, lost=lost + self.tail_lost, inserted=inserted)
        if self.garbage_after is not None:
            heard[self.garbage_after:] = rng.integers(0, 2, heard.size - self.garbage_after, dtype=np.uint8)
        return heard, truth


@dataclass
class FakeLink:
    receivers: dict
    stations: tuple = ('a', 'b')
    modes: dict = field(default_factory=lambda: {2400: 'fake-2400', 4800: 'fake-4800'})
    fail_seeds: tuple = ()

    def timing(self, mode):
        return (2400, 4.8) if mode == 'fake-2400' else (4800, None)

    def provenance(self):
        return dict(fake=True)

    def transfer(self, sender, receiver, mode, data, channel):
        if channel['seed'] in self.fail_seeds:
            raise RuntimeError('fake failure')
        seed = zlib.crc32(f'{sender}/{receiver}/{channel["seed"]}'.encode())
        return pack(self.receivers[receiver].apply(unpack(data), seed)[0])


def counted(fake, bits=40000, name='pn15', seed=1):
    sent = pattern(name, bits)
    heard, truth = fake.apply(sent, seed)
    return count(sent, heard, name), truth


@pytest.mark.parametrize('name', phy_ber.PATTERNS)
def test_peer_free_patterns_are_the_declared_maximal_sequences(name):
    n, _, inverted = phy_ber.PATTERNS[name]
    period = 2**n - 1
    bits = pattern(name, min(period + 2000, 40000))
    assert np.array_equal(bits[:2500], naive(name, 2500))
    if period < 40000:
        assert np.array_equal(bits[:2000], bits[period:period+2000])
        assert all(not np.array_equal(bits[:2000], bits[d:d+2000]) for d in range(1, period) if period % d == 0)
        assert bits[:period].sum() == (2**(n-1) - 1 if inverted else 2**(n-1))
    assert inverted == (name != 'pn9')
    assert np.array_equal(unpack(pack(bits[:2000])), bits[:2000])


def test_peer_free_clean_copy_counts_nothing():
    c, _ = counted(Fake())
    assert {k: c[k] for k in ('errors', 'sync_losses', 'extra')} == dict(errors=0, sync_losses=0, extra=0)
    assert c['bits'] == 40000


def test_peer_free_flips_are_counted_one_for_one():
    for seed in range(5):
        c, truth = counted(Fake(flips=2e-3), seed=seed)
        assert c['flipped'] == truth['flipped'] and c['errors'] == truth['flipped'] and c['sync_losses'] == 0


@pytest.mark.parametrize('slips', [((10000, 1),), ((10000, 7),), ((10000, -1),), ((10000, -24),),
                                   ((5000, 3), (20000, -5), (30000, 4096)), ((0, 13),), ((0, -40),),
                                   ((15000, 9000),)])
@pytest.mark.parametrize('name', ['pn9', 'pn15', 'pn23'])
def test_peer_free_slips_and_dropouts_count_once_not_as_a_cascade(slips, name):
    if name == 'pn9' and any(abs(s) > 255 for _, s in slips):
        pytest.skip('a slip of more than half the PN9 period is ambiguous')
    c, truth = counted(Fake(slips=slips), name=name)
    assert (c['lost'], c['inserted'], c['flipped']) == (truth['lost'], truth['inserted'], 0)
    assert c['slips'] == len(slips) and c['errors'] == truth['lost'] and c['acquired']


def test_peer_free_a_replayed_segment_is_inserted_bits_not_errors():
    sent = pattern('pn15', 20000)
    heard = np.concatenate([sent[:6000], np.tile(sent[5000:6000], 30), sent[6000:]])
    c = count(sent, heard, 'pn15')
    assert (c['errors'], c['inserted'], c['slips']) == (0, 30000, 30)
    e = estimate([c])
    assert e['ber'] == 0 and e['exact']['upper'] < 2e-4


def test_peer_free_slips_among_flips_keep_both_counts():
    for seed in range(4):
        fake = Fake(flips=5e-4, slips=((12000, 3), (25000, -2)))
        c, truth = counted(fake, seed=seed)
        assert (c['lost'], c['inserted'], c['slips']) == (3, 2, 2)
        assert abs(c['flipped'] - truth['flipped']) <= 2


def test_peer_free_bursts_do_not_lose_sync_unless_long():
    c, truth = counted(Fake(flips=1e-3, burst=8), seed=3)
    assert c['flipped'] == truth['flipped'] and c['lost'] == c['inserted'] == 0


def test_peer_free_tail_dropout_extra_bits_and_lost_sync():
    c, truth = counted(Fake(tail_lost=800))
    assert c['lost'] == 800 and c['errors'] == 800
    sent = pattern('pn15', 4000)
    c = count(sent, np.concatenate([sent, np.ones(64, dtype=np.uint8)]), 'pn15')
    assert c['extra'] == 64 and c['errors'] == 0
    c = count(sent, np.array([], dtype=np.uint8), 'pn15')
    assert c['lost'] == 4000 and c['errors'] == 4000 and not c['acquired']
    c = count(sent, np.random.default_rng(1).integers(0, 2, 4000, dtype=np.uint8), 'pn15')
    assert not c['acquired'] and c['errors'] <= 4000
    junk = np.random.default_rng(2).integers(0, 2, 200, dtype=np.uint8)
    c = count(sent, np.concatenate([junk, sent]), 'pn15')
    assert (c['inserted'], c['errors']) == (200, 0)
    c, _ = counted(Fake(garbage_after=30000))
    assert 9990 <= c['unsynced'] <= 10000 and c['sync_losses'] == 1 and c['events'][-1]['shift'] is None
    assert c['errors'] - c['unsynced'] <= 16


def test_peer_free_exact_bounds_and_bits_needed():
    assert (trials_needed(1e-5), trials_needed(1e-3), trials_needed(1e-5, .95, 1)) == (299572, 2995, 474385)
    for rate, allowed in ((1e-5, 0), (1e-3, 0), (1e-3, 5), (1e-5, 3)):
        n = trials_needed(rate, .95, allowed)
        assert upper_bound(allowed, n) <= rate < upper_bound(allowed, n-1)
    assert upper_bound(0, 10) == pytest.approx(1-.05**.1)
    assert upper_bound(3, 20) == pytest.approx(stats.beta.ppf(.95, 4, 17))


def test_peer_free_intervals_cover_the_true_rate():
    rng = np.random.default_rng(7)
    sent = pattern('pn15', 4000)
    covered = 0
    for rep in range(400):
        heard = sent ^ (rng.random(sent.size) < 2e-3).astype(np.uint8)
        e = estimate([dict(count(sent, heard, 'pn15'))])
        low, high = e['exact']['interval']
        covered += low <= 2e-3 <= high
    assert covered/400 >= .93


def test_peer_free_clustered_bounds_widen_for_bursts():
    trials = [counted(Fake(flips=2e-3, burst=40), seed=s)[0] for s in range(12)]
    e = estimate(trials)
    assert e['clustered']['design_effect'] > 5
    t = stats.t.ppf(.95, 11)
    assert e['clustered']['effective_bits'] == pytest.approx(
        e['bits']/e['clustered']['design_effect']*(stats.norm.ppf(.95)/t)**2)
    assert e['clustered']['upper'] > e['exact']['upper'] and e['clustered']['lower'] < e['exact']['lower']
    flat = estimate([counted(Fake(flips=2e-3), seed=s)[0] for s in range(12)])
    assert flat['clustered']['design_effect'] < 2
    assert estimate([dict(bits=1000, errors=0)])['clustered']['design_effect_reason']


def test_peer_free_table_rows_map_to_bench_channels():
    rows = {r['id']: r for r in requirements('mil-std-188-110-serial')}
    assert len(rows) == 11
    assert {i: r['model'] for i, r in rows.items()} == {
        '4800-fixed': 'awgn/1', '4800-2ms-0.5hz': 'watterson-2ms-0.5hz/1', '2400-fixed': 'awgn/1',
        '2400-2ms-1hz': 'watterson-poor-midlat/1', '2400-2ms-5hz': 'watterson-2ms-5hz/1',
        '2400-5ms-1hz': 'watterson-5ms-1hz/1', '1200-2ms-1hz': 'watterson-poor-midlat/1',
        '600-2ms-1hz': 'watterson-poor-midlat/1', '300-5ms-5hz': 'watterson-5ms-5hz/1',
        '150-5ms-5hz': 'watterson-5ms-5hz/1', '75-5ms-5hz': 'watterson-5ms-5hz/1'}
    assert all(r['difference'] is None for r in rows.values())
    assert rows['2400-fixed']['snr_reference_hz'] == 3000
    model, difference = channel(dict(paths='2 fading', multipath_ms=3, fading_bw_hz=2))
    assert model is None and '3 ms' in difference
    assert all(r['uncertain'] is None for r in rows.values())
    assert channel(dict(paths='2 fading', multipath_ms=1, fading_bw_hz=.5))[0] == 'watterson-moderate/1'
    with pytest.raises(ValueError):
        requirement('mil-std-188-110-serial', '9600-fixed')
    assert TABLES['mil-std-188-110-serial']['standard'] == 'MIL-STD-188-110C w/Change 1'


def plan_for(link, row_id, **changes):
    row = requirement('mil-std-188-110-serial', row_id)
    return row, make_plan(link, row=row, **changes)


def test_peer_free_plans_fix_everything_before_a_trial():
    link = FakeLink(receivers=dict(a=Fake(), b=Fake()))
    row, plan = plan_for(link, '2400-2ms-1hz')
    assert plan['design']['bits'] == plan['required_bits'] == 299572 and plan['trials'] == 10
    assert plan['bits'] == 1152000 and plan['message_bits'] == 115200
    assert plan['units']['interleaver_spans'] == 100 and plan['units']['fade_periods'] == 480
    _, wide = plan_for(link, '4800-fixed', burst_bits=10)
    assert wide['required_bits'] == wide['bits'] == 29950 and wide['units']['interleaver_spans'] is None
    assert plan['pairs'] == [['a', 'a'], ['a', 'b'], ['b', 'a'], ['b', 'b']]
    assert (plan['mode'], plan['model'], plan['snr_db'], plan['snr_reference_hz']) == \
        ('fake-2400', 'watterson-poor-midlat/1', 18., 3000)
    for bad in (dict(mode='x'), dict(pairs=[('a', 'c')]), dict(pattern_name='pn7'), dict(trials=0),
                dict(pattern_name='pn9'), dict(burst_bits=0)):
        with pytest.raises(ValueError):
            plan_for(link, '2400-2ms-1hz', **bad)
    row = dict(requirement('mil-std-188-110-serial', '2400-2ms-1hz'), multipath_ms=3, fading_bw_hz=2)
    row['model'], row['difference'] = channel(row)
    with pytest.raises(ValueError, match='3 ms'):
        make_plan(link, row=row)


def test_peer_free_each_station_is_measured_both_ways_and_against_itself(tmp_path):
    link = FakeLink(receivers=dict(a=Fake(), b=Fake(flips=2e-3, slips=((300, 8),))))
    row, plan = plan_for(link, '4800-fixed', trials=4)
    result = run(tmp_path / 'out', link, plan, row, workers=1, report=lambda _: None)
    verdicts = {(p['sender'], p['receiver']): p['verdict']['verdict'] for p in result['pairs']}
    assert verdicts == {('a', 'a'): 'meets', ('b', 'a'): 'meets', ('a', 'b'): 'does-not-meet',
                        ('b', 'b'): 'does-not-meet'}
    into_b = next(p for p in result['pairs'] if p['receiver'] == 'b')
    assert into_b['totals']['slips'] == 4 and into_b['totals']['lost'] == 32
    saved = json.loads((tmp_path / 'out/result.json').read_text())
    assert saved['schema'] == 'hfinterop.phy-ber/1' and saved['requirement']['id'] == '4800-fixed'
    assert len((tmp_path / 'out/trials.jsonl').read_text().splitlines()) == 16


def test_peer_free_verdict_needs_the_statistics(tmp_path):
    link = FakeLink(receivers=dict(a=Fake(flips=1e-3), b=Fake()), fail_seeds=(2,))
    row, plan = plan_for(link, '4800-fixed', pairs=[('a', 'a'), ('b', 'b')], trials=4)
    result = run(tmp_path / 'out', link, plan, row, workers=1, report=lambda _: None)
    assert all(p['missing'] == 1 and p['verdict']['verdict'] == 'inconclusive' for p in result['pairs'])
    link = FakeLink(receivers=dict(a=Fake(flips=1e-3), b=Fake()))
    _, short = plan_for(link, '4800-fixed', bits=800, trials=2)
    result = run(tmp_path / 'short', link, short, row, workers=1, report=lambda _: None)
    assert {p['verdict']['reason'] for p in result['pairs']} == {'fewer bits than the design needs'}
    _, near = plan_for(link, '4800-fixed', pairs=[('a', 'a')], trials=4)
    result = run(tmp_path / 'near', link, near, row, workers=1, report=lambda _: None)
    assert result['pairs'][0]['verdict']['verdict'] == 'inconclusive'
    link = FakeLink(receivers=dict(a=Fake(), b=Fake(garbage_after=0)))
    _, deaf = plan_for(link, '4800-fixed', pairs=[('a', 'b')], trials=2)
    result = run(tmp_path / 'deaf', link, deaf, row, workers=1, report=lambda _: None)
    assert result['pairs'][0]['unacquired'] == 2 and 'data phase' in result['pairs'][0]['verdict']['reason']
    link = FakeLink(receivers=dict(a=Fake(), b=Fake()))
    row2, few = plan_for(link, '2400-2ms-1hz', pairs=[('a', 'a')], bits=299572)
    result = run(tmp_path / 'few', link, few, row2, workers=1, report=lambda _: None)
    assert result['pairs'][0]['estimate']['errors'] == 0
    assert result['pairs'][0]['verdict'] == dict(
        verdict='inconclusive', reason='only 20 interleaver spans; a verdict needs 100 of each')
    doubtful = dict(row, uncertain='illegible cell')
    assert verdict(doubtful, plan, result['pairs'][0])['verdict'] is None
    assert verdict(None, plan, result['pairs'][0])['reason'] == 'no requirement declared'


def test_peer_free_free_runs_report_ber_without_a_verdict(tmp_path):
    link = FakeLink(receivers=dict(a=Fake(flips=1e-3), b=Fake()))
    plan = make_plan(link, mode='fake-2400', model='awgn/1', snr_db=12., bits=8000, trials=2, pairs=[('a', 'a')])
    result = run(tmp_path / 'out', link, plan, workers=1, report=lambda _: None)
    pair = result['pairs'][0]
    assert pair['verdict'] == dict(verdict=None, reason='no requirement declared')
    low, high = pair['estimate']['exact']['interval']
    assert low < pair['estimate']['ber'] < high


def test_peer_free_designs_state_their_power():
    d = design(1e-5)
    assert d['bits'] == 299572 and d['meets_at']['1'] <= .05 and .7 < d['meets_at']['0.1'] < .8
