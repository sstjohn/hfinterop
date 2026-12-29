# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Delivery thresholds, predeclared sequential tests and multiplicity adjustment."""
from decimal import Context, Decimal
import math

import numpy as np
from scipy import optimize, special, stats

CONFIDENCE = .95
SEQUENTIAL = ('outcome', 'conforms_at', 'fails_at', 'alpha', 'beta')


def _counts(k, n):
    if type(n) is not int or type(k) is not int or not 0 <= k <= n:
        raise ValueError('invalid binomial counts')


def _level(confidence):
    if not (isinstance(confidence, float) and 0 < confidence < 1):
        raise ValueError('confidence must be a fraction in (0,1)')


def clopper_pearson(k, n, confidence=CONFIDENCE):
    _counts(k, n)
    _level(confidence)
    if not n:
        return None
    tail = (1-confidence)/2
    return [0. if k == 0 else float(stats.beta.ppf(tail, k, n-k+1)),
            1. if k == n else float(stats.beta.ppf(1-tail, k+1, n-k))]


def lower_bound(k, n, confidence=CONFIDENCE):
    """Exact one-sided lower confidence bound on a binomial probability."""
    _counts(k, n)
    _level(confidence)
    if not n:
        return None
    return 0. if k == 0 else float(stats.beta.ppf(1-confidence, k, n-k+1))


def upper_bound(k, n, confidence=CONFIDENCE):
    """Exact one-sided upper confidence bound on a binomial probability."""
    _counts(k, n)
    _level(confidence)
    if not n:
        return None
    return 1. if k == n else float(stats.beta.ppf(confidence, k+1, n-k))


def trials_needed(rate, confidence=CONFIDENCE, allowed=0):
    """Fewest trials in which `allowed` failures still put the exact upper bound at or below rate."""
    _level(confidence)
    if not 0 < rate < 1 or type(allowed) is not int or allowed < 0:
        raise ValueError('rate must be in (0,1) and allowed a count')
    # The binomial cdf falls as trials grow, so the smallest passing count is found by bisection.
    low, high = allowed, max(allowed+1, math.ceil(math.log(1-confidence)/math.log1p(-rate)))
    while stats.binom.cdf(allowed, high, rate) > 1-confidence:
        low, high = high, 2*high
    while high-low > 1:
        middle = (low+high)//2
        low, high = (low, middle) if stats.binom.cdf(allowed, middle, rate) <= 1-confidence else (middle, high)
    return high


def exceedance(k, n, p0):
    """Exact one-sided p-value of k or more successes in n when p = p0."""
    _counts(k, n)
    if not 0 < p0 < 1:
        raise ValueError('null probability must be in (0,1)')
    return float(stats.binom.sf(k-1, n, p0))


def _pvalues(pvalues):
    p = np.asarray(pvalues, dtype=float)
    if p.ndim != 1 or not np.all((p >= 0) & (p <= 1)):
        raise ValueError('p-values must lie in [0,1]')
    return p


def holm(pvalues):
    p = _pvalues(pvalues)
    m = len(p)
    order = np.argsort(p, kind='stable')
    adjusted = np.empty(m)
    adjusted[order] = np.minimum(np.maximum.accumulate((m-np.arange(m))*p[order]), 1)
    return adjusted.tolist()


def benjamini_hochberg(pvalues):
    p = _pvalues(pvalues)
    m = len(p)
    order = np.argsort(p, kind='stable')
    adjusted = np.empty(m)
    adjusted[order] = np.minimum(np.minimum.accumulate((p[order]*m/np.arange(1, m+1))[::-1])[::-1], 1)
    return adjusted.tolist()


def adjust(pvalues, alpha=.05):
    """Holm (family-wise) and Benjamini-Hochberg (false discovery) adjustment of named p-values."""
    if not 0 < alpha < 1:
        raise ValueError('alpha must be in (0,1)')
    names = list(pvalues)
    raw = [pvalues[k] for k in names]
    h, b = holm(raw), benjamini_hochberg(raw)
    return dict(alpha=alpha, family=len(names), results={
        k: dict(p=p, holm=hp, benjamini_hochberg=bp, holm_rejects=hp <= alpha, benjamini_hochberg_rejects=bp <= alpha)
        for k, p, hp, bp in zip(names, raw, h, b)})


def log(x):
    """Correctly rounded natural log: plans record the SPRT boundaries, and libm log differs by platform."""
    return float(Decimal(x).ln(Context(prec=40)))


def sequential_design(declaration, max_n):
    """Wald SPRT of H0: p <= fails_at against H1: p >= conforms_at, truncated at max_n trials.

    Boundaries become integer success counts per trial, so a verdict never depends on
    floating-point ties; the operating characteristics are exact under truncation.
    """
    if not isinstance(declaration, dict) or set(declaration) != set(SEQUENTIAL):
        raise ValueError(f'a sequential declaration has exactly {", ".join(SEQUENTIAL)}')
    if declaration['outcome'] != 'delivery':
        raise ValueError('the sequential outcome is delivery')
    p0, p1, alpha, beta = (declaration[k] for k in ('fails_at', 'conforms_at', 'alpha', 'beta'))
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (p0, p1, alpha, beta)):
        raise ValueError('sequential probabilities must be finite numbers')
    if not 0 < p0 < p1 < 1:
        raise ValueError('sequential test needs 0 < fails_at < conforms_at < 1')
    if not (0 < alpha < .5 and 0 < beta < .5):
        raise ValueError('sequential alpha and beta must be in (0,0.5)')
    if type(max_n) is not int or max_n < 1:
        raise ValueError('a sequential test needs at least one replicate')
    upper, lower = log((1-beta)/alpha), log(beta/(1-alpha))
    up, down = log(p1/p0), log((1-p0)/(1-p1))
    def truncated(n_max):
        # The log likelihood ratio after k successes in n is k*(up+down) - n*down.
        conform, fail = [], []
        for n in range(1, n_max+1):
            c = math.ceil((upper+n*down)/(up+down)-1e-9)
            r = math.floor((lower+n*down)/(up+down)+1e-9)
            conform.append(c if c <= n else None)
            fail.append(r if r >= 0 else None)
        return dict(test='sprt', declaration=dict(declaration), max_n=n_max, log_upper=upper, log_lower=lower,
                    conform_at_successes=conform, fail_at_successes=fail)
    def power(n_max):
        return operating(truncated(n_max), p1)['conforms']
    design = truncated(max_n)
    at0, at1 = operating(design, p0), operating(design, p1)
    if at0['conforms'] > alpha+1e-12 or at1['does_not_conform'] > beta+1e-12:
        raise ValueError(f'exact error rates {at0["conforms"]:.4f}/{at1["does_not_conform"]:.4f} exceed the declared '
                         f'alpha/beta at {max_n} replicates')
    if at1['conforms'] < 1-beta:
        # Truncation turns the missing power into inconclusive verdicts; find the replicates that restore it.
        high = max_n
        while power(high) < 1-beta and high < 10000:
            high *= 2
        if power(high) < 1-beta:
            raise ValueError(f'{max_n} replicates conform at conforms_at with probability {at1["conforms"]:.3f}, '
                             f'below 1-beta, and 10000 do not reach it')
        low = high//2 if high > max_n else max_n
        while high-low > 1:
            middle = (low+high)//2
            low, high = (middle, high) if power(middle) < 1-beta else (low, middle)
        raise ValueError(f'{max_n} replicates conform at conforms_at with probability {at1["conforms"]:.3f}, '
                         f'below 1-beta; at least {high} replicates are needed')
    return design | dict(operating=dict(fails_at=at0, conforms_at=at1))


def operating(design, p):
    """Exact probabilities of each verdict and the expected number of trials at probability p."""
    n_max = design['max_n']
    mass = np.zeros(n_max+1)
    mass[0] = 1.
    conforms = fails = expected = 0.
    for n, c, r in zip(range(1, n_max+1), design['conform_at_successes'], design['fail_at_successes']):
        expected += mass.sum()
        mass = np.concatenate(([0.], mass[:-1]))*p+mass*(1-p)
        if c is not None:
            conforms += mass[c:].sum()
            mass[c:] = 0
        if r is not None:
            fails += mass[:r+1].sum()
            mass[:r+1] = 0
    return dict(probability=p, conforms=float(conforms), does_not_conform=float(fails),
                inconclusive=float(mass.sum()), expected_n=float(expected))


def sequential_verdict(design, outcomes):
    """Read the declared test along outcomes in plan order; None marks a missing observation."""
    successes = 0
    outcomes = list(outcomes)[:design['max_n']]
    for n, outcome in enumerate(outcomes, 1):
        if outcome is None:
            return dict(verdict='inconclusive', n=n-1, successes=successes,
                        reason=f'trial {n} has no valid observation')
        successes += bool(outcome)
        c, r = design['conform_at_successes'][n-1], design['fail_at_successes'][n-1]
        if c is not None and successes >= c:
            return dict(verdict='conforms', n=n, successes=successes, reason=None)
        if r is not None and successes <= r:
            return dict(verdict='does-not-conform', n=n, successes=successes, reason=None)
    return dict(verdict='inconclusive', n=len(outcomes), successes=successes,
                reason=f'no boundary crossed in {len(outcomes)} of {design["max_n"]} trials')


def _loglik(eta, y):
    return float(np.sum(y*eta-np.logaddexp(0, eta)))


def _ascend(f, gradient, hessian, start):
    """Newton ascent with step halving on a concave log likelihood."""
    value, here = f(start), np.atleast_1d(np.asarray(start, dtype=float))
    for _ in range(200):
        step = np.linalg.solve(-np.atleast_2d(hessian(here)), np.atleast_1d(gradient(here)))
        t = 1.
        while f(here+t*step) < value-1e-12 and t > 1e-12:
            t /= 2
        here, last = here+t*step, value
        value = f(here)
        if np.max(np.abs(t*step)) < 1e-10 or abs(value-last) < 1e-13:
            break
    return here, value


def threshold(trials, probabilities=(.5, .9), confidence=CONFIDENCE):
    """SNR at which a logistic delivery curve reaches each probability, with profile-likelihood intervals.

    trials are (snr_db, delivered, cluster) triples. Trials sharing a cluster share a channel
    realization across the ladder; their correlation widens the interval by a design effect.
    """
    _level(confidence)
    if any(not 0 < q < 1 for q in probabilities):
        raise ValueError('threshold probabilities must be in (0,1)')
    trials = list(trials)
    x = np.array([float(t[0]) for t in trials])
    y = np.array([float(bool(t[1])) for t in trials])
    groups = [t[2] for t in trials]
    if not np.all(np.isfinite(x)):
        raise ValueError('nonfinite SNR')
    levels = sorted(set(x.tolist()))
    clusters = len(set(groups)-{None})
    result = dict(method=f'logistic in SNR, profile likelihood {confidence:.0%}', confidence=confidence,
                  trials=len(trials), delivered=int(y.sum()), levels=len(levels), clusters=clusters,
                  ladder=[dict(snr_db=v, delivered=int(y[x == v].sum()), trials=int((x == v).sum())) for v in levels],
                  bracket_db=None, estimates=[])
    if not trials:
        return result | dict(status='no-trials')
    if y.all():
        return result | dict(status='all-delivered', bracket_db=[None, levels[0]])
    if not y.any():
        return result | dict(status='none-delivered', bracket_db=[levels[-1], None])
    if len(levels) == 1:
        return result | dict(status='single-level')
    worst, best = x[y == 0].max(), x[y == 1].min()
    if worst <= best:
        # No finite maximum likelihood: the fitted curve is a step somewhere in this gap.
        below = max((v for v in levels if v < worst), default=None) if worst == best else float(worst)
        above = min((v for v in levels if v > best), default=None) if worst == best else float(best)
        return result | dict(status='separated', bracket_db=[below, above])
    if x[y == 1].max() <= x[y == 0].min():
        return result | dict(status='not-increasing')
    centre = float(np.mean(x))
    design = np.column_stack([np.ones_like(x), x-centre])
    def f(b): return _loglik(design@b, y)
    def grad(b): return design.T@(y-special.expit(design@b))
    def hess(b):
        w = special.expit(design@b)
        w = w*(1-w)
        return -(design.T@(design*w[:, None]))
    (a, slope), best_ll = _ascend(f, grad, hess, np.zeros(2))
    result['slope_per_db'] = float(slope)
    if slope <= 0:
        return result | dict(status='not-increasing')
    p = special.expit(design@np.array([a, slope]))
    model = np.linalg.inv(design.T@(design*(p*(1-p))[:, None]))
    sandwich = None
    if clusters >= 2 and None not in groups:
        scores = {}
        for g, row, residual in zip(groups, design, y-p):
            scores[g] = scores.get(g, 0)+row*residual
        meat = sum(np.outer(u, u) for u in scores.values())*clusters/(clusters-1)
        sandwich = model@meat@model
    cut = float(stats.chi2.ppf(confidence, 1))
    span = levels[-1]-levels[0]
    mean = float(y.mean())
    slope_lr = 2*(best_ll-_loglik(np.full_like(y, math.log(mean/(1-mean))), y))
    result['slope_likelihood_ratio'] = slope_lr
    reason = None
    if sandwich is None and clusters == 1:
        reason = 'one realization: the correlation along the ladder cannot be estimated; the interval assumes independent trials'
    for q in probabilities:
        logit = math.log(q/(1-q))
        estimate = centre+(logit-a)/slope
        gradient = np.array([-1/slope, -(estimate-centre)/slope])
        effect = max(1., float(gradient@sandwich@gradient/(gradient@model@gradient))) if sandwich is not None else 1.
        limit = effect*cut
        def deviance(theta):
            z = x-theta
            def g(b): return _loglik(logit+b[0]*z, y)
            def dg(b): return np.array([z@(y-special.expit(logit+b[0]*z))])
            def hg(b):
                w = special.expit(logit+b[0]*z)
                return np.array([[-(z*z)@(w*(1-w))]])
            # A steep fitted slope far from the data underflows every weight; the curve
            # through the data's mean keeps them finite.
            starts = [np.array([slope])]
            if x.mean() != theta:
                starts.append(np.array([(math.log(mean/(1-mean))-logit)/(x.mean()-theta)]))
            return 2*(best_ll-_ascend(g, dg, hg, max(starts, key=g))[1])-limit
        def crossing(start, sign):
            """The first change of sign of the deviance walking out from start, or None."""
            inside, step = deviance(start) > 0, max(span, 1.)
            while (deviance(start+sign*step) > 0) == inside and step < 1e6:
                step *= 2
            far = start+sign*step
            if (deviance(far) > 0) == inside:
                return None
            return float(optimize.brentq(deviance, *sorted((start, far)), xtol=1e-6))
        estimate_row = dict(probability=q, snr_db=float(estimate), design_effect=effect if reason is None else None,
                            design_effect_reason=reason, extrapolated=not levels[0] <= estimate <= levels[-1])
        if slope_lr <= limit:
            # Far from the data the profile deviance tends to the slope's likelihood ratio, so
            # without slope evidence the set is the whole line or the line minus one interval.
            grid = np.linspace(levels[0]-4*span, levels[-1]+4*span, 401)
            values = np.array([deviance(t) for t in grid])
            excluded = None
            if values.max() > 0:
                top = int(values.argmax())
                left, right = top, top
                while left > 0 and values[left-1] > 0:
                    left -= 1
                while right < len(grid)-1 and values[right+1] > 0:
                    right += 1
                excluded = [crossing(grid[left], -1), crossing(grid[right], 1)]
            result['estimates'].append(estimate_row | dict(interval_db=[None, None], excluded_db=excluded,
                                                           interval_shape='disjoint' if excluded else 'unbounded'))
            continue
        result['estimates'].append(estimate_row | dict(interval_db=[crossing(estimate, -1), crossing(estimate, 1)],
                                                       excluded_db=None, interval_shape='bounded'))
    return result | dict(status='fitted')
