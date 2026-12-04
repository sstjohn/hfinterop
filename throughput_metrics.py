# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pointwise precision for throughput/1; historical sweep metrics stay unchanged."""
import math
from interop_metrics import wilson


def precision(h, g, d):
    if not all(math.isfinite(x) and 0 < x < 1 for x in (h, g, d)):
        raise ValueError('precision fractions must be in (0,1)')
    z = 1.959964
    counts = dict(probability=math.ceil(z*z/(4*h*h)-z*z),
                  goodput=math.ceil(math.log(40)/(2*g*g)), paired=math.ceil(2*math.log(40)/(d*d)))
    return counts | dict(required=max(counts.values()))


def probability(k, n):
    if type(n) is not int or type(k) is not int or not 0 <= k <= n:
        raise ValueError('invalid binomial counts')
    result = wilson(k, n)
    result['method'] = 'Wilson pointwise 95%'
    if n and k in (0, n):
        result['interval95'] = [0, 1-.025**(1/n)] if k == 0 else [.025**(1/n), 1]
        result['method'] = 'exact two-sided binomial boundary 95%'
    return result


def goodput_interval(values, *, ceiling, requested, target, paired=False):
    values = list(values)
    n = len(values)
    if requested < n or requested < 0 or not 0 < target < 1:
        raise ValueError('invalid precision denominator or objective')
    if any(not math.isfinite(v) for v in values):
        raise ValueError('nonfinite goodput')
    if ceiling is not None and (not math.isfinite(ceiling) or ceiling <= 0):
        raise ValueError('invalid proved rate ceiling')
    lower = -ceiling if paired and ceiling is not None else 0
    if ceiling is not None and any(not lower <= v <= ceiling for v in values):
        raise ValueError('observed goodput exceeds proved rate ceiling')
    mean = math.fsum(values)/n if n else None
    half = ceiling*math.sqrt((2 if paired else .5)*math.log(40)/n) if n and ceiling is not None else None
    met = half is not None and n == requested and half <= target*ceiling
    return dict(n=n, requested=requested, missing=requested-n, mean_bps=mean,
                ceiling_bps=ceiling, half_width_bps=half, target_fraction=target,
                interval95=[max(lower, mean-half), min(ceiling, mean+half)] if half is not None else None,
                method='Hoeffding pointwise 95%', objective_met=met,
                status='objective met' if met else 'insufficient evidence')


def paired_interval(left, right, *, ceiling, requested, target):
    common = sorted(left.keys() & right.keys())
    result = goodput_interval([right[k]-left[k] for k in common], ceiling=ceiling,
                             requested=requested, target=target, paired=True)
    return result | dict(missing_pairs=requested-len(common))


def cluster_bootstrap(clusters, *, seed=0, paired=False):
    """Supplement only. Callers/directions/SNRs share a seed-cluster draw."""
    import numpy as np
    groups = [np.asarray(clusters[k], dtype=float) for k in sorted(clusters)]
    if not groups: return None
    if any(g.shape != groups[0].shape or not np.isfinite(g).all() for g in groups):
        raise ValueError('bootstrap requires complete matched cluster vectors')
    data = np.stack(groups)
    rng = np.random.Generator(np.random.PCG64(seed))
    # Bounded batches, not a 10,000 x matrix allocation.
    means = np.stack([data[rng.integers(0, len(data), len(data))].mean(axis=0) for _ in range(10000)])
    return dict(method='supplementary seed-cluster bootstrap', resamples=10000, seed=seed,
                n=len(data), interval95=np.quantile(means, [.025, .975], axis=0).tolist())
