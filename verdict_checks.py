# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Known answers and simulations for verdict statistics."""
import itertools
import math

import numpy as np
import pytest
from scipy import stats

from verdict_stats import (adjust, benjamini_hochberg, clopper_pearson, exceedance, holm, log, lower_bound, operating,
                           sequential_design, sequential_verdict, threshold)


def declared(**changes):
    return dict(outcome='delivery', fails_at=.5, conforms_at=.9, alpha=.1, beta=.1) | changes


def ladder(counts, n=5, clusters=False):
    return [(snr, i < k, i if clusters else None) for snr, k in counts.items() for i in range(n)]


def test_peer_free_exact_binomial_known_answers():
    assert clopper_pearson(7, 10) == pytest.approx([.3475471, .9332605], abs=1e-6)
    assert clopper_pearson(0, 10) == pytest.approx([0, 1-.025**.1])
    assert clopper_pearson(10, 10) == pytest.approx([.025**.1, 1])
    assert lower_bound(5, 5) == pytest.approx(.05**.2)
    assert lower_bound(19, 20) == pytest.approx(.78389, abs=1e-5)
    assert stats.binom.sf(18, 20, lower_bound(19, 20)) == pytest.approx(.05)
    assert lower_bound(0, 4) == 0 and clopper_pearson(0, 0) is None
    assert exceedance(5, 5, .5) == pytest.approx(1/32)
    assert exceedance(0, 7, .3) == 1
    assert exceedance(8, 10, .5) == pytest.approx(56/1024)
    for bad in ((3, 2), (-1, 2), (1.0, 2)):
        with pytest.raises(ValueError):
            lower_bound(*bad)


def test_peer_free_multiplicity_known_answers():
    p = [.01, .04, .03, .005]
    assert holm(p) == pytest.approx([.03, .06, .06, .02])
    assert benjamini_hochberg(p) == pytest.approx([.02, .04, .04, .02])
    # Benjamini and Hochberg (1995), section 4: 15 p-values at q = 0.05.
    paper = [.0001, .0004, .0019, .0095, .0201, .0278, .0298, .0344, .0459, .3240, .4262, .5719, .6528, .7590, 1.]
    assert sum(v <= .05 for v in benjamini_hochberg(paper)) == 4
    assert sum(v <= .05 for v in holm(paper)) == 3
    assert holm([.5]) == [.5] and holm([]) == [] and holm([.6, .6]) == [1, 1]
    result = adjust(dict(a=.01, b=.04, c=.03, d=.005))
    assert result['family'] == 4
    assert [result['results'][k]['holm_rejects'] for k in 'abcd'] == [True, False, False, True]
    assert all(result['results'][k]['benjamini_hochberg_rejects'] for k in 'abcd')
    with pytest.raises(ValueError):
        holm([1.5])



def test_peer_free_sequential_logs_are_correctly_rounded():
    """Plans record the SPRT boundaries; Apple's libm log misrounds these (alpha, beta) and (fails_at, conforms_at)."""
    from decimal import Decimal, localcontext
    from fractions import Fraction
    def exact(x):
        with localcontext(prec=80):
            return float(Fraction(Decimal(x).ln()))
    for alpha, beta in ((.25, .34), (.13, .31)):
        d = sequential_design(declared(fails_at=.1, alpha=alpha, beta=beta), 1)
        assert d['log_upper'] == exact((1-beta)/alpha) and d['log_lower'] == exact(beta/(1-alpha))
    cases = [.49/(1-.01), .46/(1-.07), .28/(1-.26), .69/.13, (1-.25)/(1-.54), (1-.31)/(1-.87), (1-.34)/(1-.75)]
    assert [log(x) for x in cases] == [exact(x) for x in cases]

def test_peer_free_sequential_boundaries_hand_computed():
    # ln(1.8)+ln(5) = ln 9 = the upper bound, so conforming needs k >= 1+n*ln5/ln9.
    d = sequential_design(declared(), 12)
    assert d['log_upper'] == pytest.approx(math.log(9)) and d['log_lower'] == pytest.approx(-math.log(9))
    assert d['conform_at_successes'][:5] == [None, None, None, 4, 5]
    assert d['fail_at_successes'][:4] == [None, 0, 1, 1]
    assert sequential_verdict(d, [True]*4) == dict(verdict='conforms', n=4, successes=4, reason=None)
    assert sequential_verdict(d, [False, False, True])['verdict'] == 'does-not-conform'
    assert sequential_verdict(d, [True, None, True])['n'] == 1
    assert sequential_verdict(d, [True, False, True])['verdict'] == 'inconclusive'
    for bad in (declared(fails_at=.9), declared(alpha=.6), declared(outcome='goodput'), declared(extra=1),
                declared(beta=True)):
        with pytest.raises(ValueError):
            sequential_design(bad, 10)
    # Truncated at 10 trials the test conforms at 0.9 only 85% of the time; 12 restore 1-beta.
    with pytest.raises(ValueError, match='at least 12 replicates'):
        sequential_design(declared(), 10)
    with pytest.raises(ValueError, match='at least 55 replicates'):
        sequential_design(declared(fails_at=.7, alpha=.05), 14)
    assert sequential_design(declared(fails_at=.7, alpha=.05), 55)['operating']['conforms_at']['conforms'] >= .9


@pytest.mark.parametrize('p', [.3, .5, .7, .9])
def test_peer_free_sequential_operating_matches_enumeration(p):
    d = sequential_design(declared(), 12)
    totals = dict(conforms=0., does_not_conform=0., inconclusive=0., expected_n=0.)
    for path in itertools.product((False, True), repeat=12):
        weight = math.prod(p if s else 1-p for s in path)
        verdict = sequential_verdict(d, path)
        totals[verdict['verdict'].replace('-', '_')] += weight
        totals['expected_n'] += weight*verdict['n']
    assert operating(d, p) == pytest.approx(dict(probability=p, **totals))


def test_peer_free_sequential_error_rates_by_simulation():
    d = sequential_design(declared(fails_at=.6, conforms_at=.85, alpha=.05, beta=.1), 60)
    rng = np.random.Generator(np.random.PCG64(20261222))
    runs = 4000
    for p, wrong in ((.6, 'conforms'), (.85, 'does-not-conform')):
        exact = operating(d, p)
        verdicts = [sequential_verdict(d, rng.random(60) < p) for _ in range(runs)]
        rate = sum(v['verdict'] == wrong for v in verdicts)/runs
        mean_n = sum(v['n'] for v in verdicts)/runs
        bound = d['declaration']['alpha' if wrong == 'conforms' else 'beta']
        tolerance = 4*math.sqrt(bound*(1-bound)/runs)
        assert rate <= bound+tolerance
        assert rate == pytest.approx(exact[wrong.replace('-', '_')], abs=tolerance)
        assert mean_n == pytest.approx(exact['expected_n'], rel=.05)
        assert exact['expected_n'] < 30


def test_peer_free_threshold_two_level_closed_form():
    result = threshold(ladder({0: 2, 10: 8}, n=10))
    assert result['status'] == 'fitted'
    assert result['slope_per_db'] == pytest.approx(math.log(16)/10)
    half, ninety = result['estimates']
    assert half['snr_db'] == pytest.approx(5)
    assert ninety['snr_db'] == pytest.approx(5+10*math.log(9)/math.log(16))
    assert ninety['extrapolated'] and not half['extrapolated']
    lo, hi = half['interval_db']
    assert lo < 5 < hi and lo+hi == pytest.approx(10, abs=1e-4)


def test_peer_free_threshold_interval_is_the_likelihood_region_projection():
    trials = ladder({0: 0, 4: 1, 8: 3, 12: 4, 16: 5}) + ladder({4: 2, 8: 2, 12: 5}, n=5)
    result = threshold(trials, probabilities=(.5,))
    estimate = result['estimates'][0]
    x = np.array([t[0] for t in trials], float)
    y = np.array([t[1] for t in trials], float)
    def loglik(a, b):
        eta = a[..., None]+b[..., None]*x
        return np.sum(y*eta-np.logaddexp(0, eta), axis=-1)
    a, b = np.meshgrid(np.linspace(-12, 2, 1401), np.linspace(.01, 1.5, 1491))
    ll = loglik(a, b)
    inside = 2*(ll.max()-ll) <= stats.chi2.ppf(.95, 1)
    theta = -a/b
    assert theta[inside].min() == pytest.approx(estimate['interval_db'][0], abs=.05)
    assert theta[inside].max() == pytest.approx(estimate['interval_db'][1], abs=.05)
    assert theta.flat[np.argmax(ll)] == pytest.approx(estimate['snr_db'], abs=.05)


def test_peer_free_threshold_bounds_without_a_finite_fit():
    assert threshold(ladder({0: 5, 5: 5}))['bracket_db'] == [None, 0]
    assert threshold(ladder({0: 5, 5: 5}))['status'] == 'all-delivered'
    assert threshold(ladder({0: 0, 5: 0}))['bracket_db'] == [5, None]
    separated = threshold(ladder({0: 0, 5: 0, 10: 5, 15: 5}))
    assert separated['status'] == 'separated' and separated['bracket_db'] == [5, 10] and not separated['estimates']
    assert threshold(ladder({0: 0, 5: 2, 10: 5}))['bracket_db'] == [0, 10]
    assert threshold(ladder({5: 2, 10: 5}))['bracket_db'] == [None, 10]
    assert threshold(ladder({5: 3}))['status'] == 'single-level'
    assert threshold(ladder({0: 5, 5: 0}))['status'] == 'not-increasing'
    assert threshold(ladder({0: 4, 5: 2, 10: 1}))['status'] == 'not-increasing'
    assert threshold([])['status'] == 'no-trials'


def test_peer_free_threshold_survives_a_steep_nearly_separated_ladder():
    trials = [(10, False, None), (5, True, None)]+[(s, s >= 10, None) for s in range(-5, 35, 5) for _ in range(60)]
    result = threshold(trials)
    assert result['status'] == 'fitted' and result['slope_per_db'] > 1
    half = result['estimates'][0]
    assert half['snr_db'] == pytest.approx(7.5, abs=1e-6)
    assert half['interval_db'][0] < 7.5 < half['interval_db'][1]


def test_peer_free_threshold_interval_opens_without_slope_evidence():
    result = threshold(ladder({0: 2, 10: 3, 20: 3}))
    assert result['status'] == 'fitted'
    assert all(e['interval_db'] == [None, None] and e['interval_shape'] != 'bounded' for e in result['estimates'])
    assert [e['interval_shape'] for e in result['estimates']] == ['unbounded', 'disjoint']
    assert result['estimates'][0]['excluded_db'] is None and None not in result['estimates'][1]['excluded_db']


def test_peer_free_weak_slope_gives_a_disjoint_set_not_a_finite_end():
    # Far from the data the profile deviance tends to the slope LR, 2.81 here, under the 3.84 cutoff.
    trials = ladder({-16: 1, -6: 3, -4: 4}, n=8)
    result = threshold(trials, probabilities=(.5,))
    assert result['slope_likelihood_ratio'] == pytest.approx(2.8107, abs=1e-3)
    half = result['estimates'][0]
    assert half['interval_db'] == [None, None] and half['interval_shape'] == 'disjoint'
    lo, hi = half['excluded_db']
    assert hi == pytest.approx(-9.3224, abs=1e-3) and lo < -29.3
    assert not lo < half['snr_db'] < hi


def test_peer_free_bounded_ends_are_searched_past_the_ladder():
    result = threshold(ladder({0: 1, 4: 3, 8: 6}, n=6), probabilities=(.9,))
    estimate = result['estimates'][0]
    assert result['slope_likelihood_ratio'] > stats.chi2.ppf(.95, 1)
    assert estimate['interval_shape'] == 'bounded' and None not in estimate['interval_db']


def test_peer_free_one_realization_has_no_design_effect():
    trials = [(snr, snr > 5, 0) for snr in range(0, 12, 2)]+[(4, True, 0), (6, False, 0)]
    estimate = threshold(trials, probabilities=(.5,))['estimates'][0]
    assert estimate['design_effect'] is None and 'independent' in estimate['design_effect_reason']
    assert threshold([(s, d, None) for s, d, _ in trials], probabilities=(.5,))['estimates'][0]['design_effect'] == 1


def test_peer_free_paired_realizations_widen_the_interval():
    # Each realization delivers from its own threshold upward: outcomes repeat along the ladder.
    cuts = [2, 4, 6, 6, 8, 8, 10, 12]
    trials = [(snr, snr > cut, i) for i, cut in enumerate(cuts) for snr in (0, 3, 5, 7, 9, 11, 13)]
    paired = threshold(trials, probabilities=(.5,))['estimates'][0]
    independent = threshold([(s, d, None) for s, d, _ in trials], probabilities=(.5,))['estimates'][0]
    assert paired['snr_db'] == pytest.approx(independent['snr_db'])
    assert paired['design_effect'] > 1
    assert paired['interval_db'][0] < independent['interval_db'][0]
    assert paired['interval_db'][1] > independent['interval_db'][1]
