# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Known-pattern bit error counting, exact BER intervals and predeclared BER verdicts for PHY kits.

A kit supplies a link: an object with `stations`, `modes` (user bit rate to the mode at the
maximum interleaving period), `provenance()` and `transfer(sender, receiver, mode, data, channel)`,
which sends bytes one way over the shared channel and returns the bytes the receiver delivered.
"""
from concurrent.futures import ProcessPoolExecutor
import json
import math
import multiprocessing
import os
from pathlib import Path

import numpy as np
from scipy import stats

from interop_channel import PRESETS
from verdict_stats import CONFIDENCE, clopper_pearson, lower_bound, trials_needed, upper_bound

# The ITU-T O.150 patterns x^n + x^k + 1: stages n and k feed back, b[t] = b[t-k] ^ b[t-n], from a
# register of all ones. O.150 inverts the 2^15-1 and 2^23-1 outputs and not the 2^9-1 output.
PATTERNS = {'pn9': (9, 5, False), 'pn15': (15, 14, True), 'pn23': (23, 18, True)}
WINDOW, LOSS = 64, 16
GUARD = 24
COUNTS = ('bits', 'flipped', 'lost', 'unsynced', 'errors', 'inserted', 'extra', 'sync_losses', 'slips')
MINIMUM_UNITS = 100


def pattern(name, bits):
    n, k, inverted = PATTERNS[name]
    out = np.ones(n + bits, dtype=np.uint8)
    # Each block of k outputs depends only on outputs at least k earlier, so it is one vector step.
    for at in range(n, n + bits, k):
        end = min(at + k, n + bits)
        out[at:end] = out[at - k:end - k] ^ out[at - n:end - n]
    return out[n:] ^ np.uint8(inverted)


def period(name):
    return 2**PATTERNS[name][0] - 1


def pack(bits):
    """Bytes sent first bit first, least significant bit of each byte first on air."""
    return np.packbits(bits, bitorder='little').tobytes()


def unpack(data):
    return np.unpackbits(np.frombuffer(data, dtype=np.uint8), bitorder='little')


def _keys(bits, length):
    keys = np.zeros(max(bits.size - length + 1, 0), dtype=np.uint64)
    for j in range(length):
        keys = (keys << np.uint64(1)) | bits[j:j + keys.size].astype(np.uint64)
    return keys


def count(sent, heard, name):
    """Compare heard bits with the sent pattern, resynchronising after slips and dropouts.

    In sync, each heard bit is compared with the sent bit it aligns to. Sync is lost when a window
    of WINDOW bits holds LOSS errors, and regained at the first point where n+GUARD heard bits
    match the pattern exactly, at the alignment nearest the old one. The stretch between is
    explained by a single slip at the point that needs fewest bit errors. A sent bit takes the
    value of its first delivery: `flipped` when wrong, `lost` when a forward slip or the end skips
    it, `unsynced` when sync is lost for good before it. Their sum, `errors`, never exceeds `bits`.
    Heard bits a backward slip adds are `inserted` and those past the pattern's end `extra`;
    neither counts as an error. A receiver that never matches the pattern anywhere has not `acquired`.
    """
    sent, heard = np.asarray(sent, dtype=np.uint8), np.asarray(heard, dtype=np.uint8)
    length = PATTERNS[name][0] + GUARD
    keys = _keys(sent, length)
    order = np.argsort(keys, kind='stable')
    ordered = keys[order]
    heard_keys = _keys(heard, length)
    n, m = sent.size, heard.size
    where = np.searchsorted(ordered, heard_keys)
    matches = (where < ordered.size) & (ordered[np.minimum(where, ordered.size - 1)] == heard_keys)
    state = np.zeros(n, dtype=np.uint8)
    c = dict.fromkeys(COUNTS, 0) | dict(bits=n, acquired=bool(matches.any()), events=[])

    def wrong(start, end, shift):
        """Mismatch per heard bit in [start, end) under shift; a bit off the pattern's ends is wrong."""
        at = np.arange(start, end) + shift
        inside = (at >= 0) & (at < n)
        out = np.ones(end - start, dtype=np.int64)
        out[inside] = heard[start:end][inside] != sent[at[inside]]
        return out

    def deliver(start, end, shift):
        """Sent bits heard in [start, end) under shift take the value of their first delivery."""
        at = np.arange(start, end) + shift
        inside = (at >= 0) & (at < n)
        at = at[inside]
        fresh = state[at] == 0
        state[at[fresh]] = np.where(heard[start:end][inside][fresh] == sent[at[fresh]], 1, 2)

    def regain(start, shift, clean_to):
        """First heard position from start whose window matches the pattern, and its new shift.

        Every match of a window is the same alignment modulo the period, and the nearest to the
        old shift is taken, even where it puts the window's start before the pattern's.
        """
        cycle = period(name)
        for r in np.flatnonzero(matches[start:]) + start:
            new = shift + (int(order[where[r]]) - int(r) - shift + cycle//2) % cycle - cycle//2
            if new != shift or r > clean_to:
                return int(r), new
        return None

    def loss(j, end, shift):
        """The first window from j holding LOSS errors, scanned a block at a time, and its first error."""
        for at in range(j, end, 65536):
            errors = wrong(at, min(at + 65536 + WINDOW, end), shift)
            total = np.concatenate(([0], np.cumsum(errors)))
            starts = np.arange(min(65536, end - at))
            over = np.flatnonzero(total[np.minimum(starts + WINDOW, errors.size)] - total[starts] >= LOSS)
            if over.size:
                return at + int(over[0]), at + int(over[0]) + int(np.flatnonzero(errors[over[0]:])[0])
        return None

    j, shift, final = 0, 0, None
    while True:
        end = max(min(m, n - shift), j)
        lost_sync = loss(j, end, shift)
        if lost_sync is None:
            deliver(j, end, shift)
            c['extra'] += max(m - end, 0)
            break
        s, first = lost_sync
        c['sync_losses'] += 1
        # A slip can show its first errors a little after it happens, so the search starts a window back.
        found = regain(max(j, s - WINDOW), shift, first)
        if found is None:
            deliver(j, first, shift)
            final = first + shift
            c['extra'] += max(m - first - max(n - final, 0), 0)
            c['events'].append(dict(heard_bit=first, sent_bit=final, shift=None))
            break
        r, new = found
        s = min(s, r)
        deliver(j, s, shift)
        step, skip = new - shift, max(shift - new, 0)
        if r - s >= skip:
            before = np.concatenate(([0], np.cumsum(wrong(s, r, shift))))
            fresh = wrong(s, r, new)
            after = fresh.sum() - np.concatenate(([0], np.cumsum(fresh)))
            split = s + int(np.argmin(before[:before.size - skip] + after[skip:]))
            deliver(s, split, shift)
            deliver(split + skip, r, new)
        c['inserted'] += skip
        c['slips'] += step != 0
        c['events'].append(dict(heard_bit=s, sent_bit=s + shift, shift=step))
        j, shift = r, new
    undelivered = state == 0
    if final is not None:
        c['unsynced'] = int(undelivered[max(final, 0):].sum())
    c['flipped'] = int((state == 2).sum())
    c['lost'] = int(undelivered.sum()) - c['unsynced']
    c['errors'] = c['flipped'] + c['lost'] + c['unsynced']
    return c


def estimate(trials, confidence=CONFIDENCE):
    """BER over trials with exact binomial bounds, and the same bounds widened for clustered errors.

    The exact bounds treat every bit error as independent. Errors cluster in fades and decoder
    bursts, so the clustered bounds use the Korn-Graubard effective sample size: the bit count
    divided by the design effect, the between-trial variance of the ratio estimate over its
    binomial variance, never below one, then scaled by (z/t)^2 for the m-1 degrees of freedom of
    that variance. With no errors, or one trial, the design effect is unknown and taken as one,
    and there is no estimated variance to correct.
    """
    k = sum(t['errors'] for t in trials)
    n = sum(t['bits'] for t in trials)
    if not n:
        return dict(bits=0, errors=0, ber=None, confidence=confidence, trials=len(trials), exact=None, clustered=None)
    p, m = k/n, len(trials)
    effect, reason = 1., None
    if m < 2:
        reason = 'one trial: the design effect cannot be estimated'
    elif not k:
        reason = 'no errors: the design effect cannot be estimated'
    elif k < n:
        between = m/(m-1)*sum((t['errors']-p*t['bits'])**2 for t in trials)/n**2
        effect = max(1., between/(p*(1-p)/n))

    def size(q):
        return n/effect*((stats.norm.ppf(q)/stats.t.ppf(q, m-1))**2 if reason is None else 1.)

    def high(q):
        return 1. if k == n else _beta(q, p*size(q)+1, size(q)-p*size(q))

    def low(q):
        return 0. if not k else _beta(1-q, p*size(q), size(q)-p*size(q)+1)

    two = 1-(1-confidence)/2
    return dict(bits=n, errors=k, ber=p, confidence=confidence, trials=m,
                exact=dict(interval=clopper_pearson(k, n, confidence), upper=upper_bound(k, n, confidence),
                           lower=lower_bound(k, n, confidence)),
                clustered=dict(design_effect=effect, design_effect_reason=reason, effective_bits=size(confidence),
                               interval=[low(two), high(two)], upper=high(confidence), lower=low(confidence)))


def _beta(q, a, b):
    return float(stats.beta.ppf(q, a, b))


def design(rate, confidence=CONFIDENCE, allowed=0):
    """The fixed-sample test of BER <= rate: bits needed, and its chance of `meets` below the rate."""
    bits = trials_needed(rate, confidence, allowed)
    return dict(test='exact-binomial', requirement=rate, confidence=confidence, allowed_errors=allowed, bits=bits,
                meets_at={f'{f:g}': float(stats.binom.cdf(allowed, bits, rate*f)) for f in (1, .3, .1)})


def units(link, mode, model, trials, message_bits, minimum=MINIMUM_UNITS):
    """Independent units a run spans: trials, interleaver spans and fade periods, and the floor each must reach.

    Bit errors within an interleaver span or a fade are not independent, so a verdict also needs
    `minimum` of each unit the mode and channel have. A mode without an interleaver, or a channel
    without fading, has no such unit.
    """
    rate, span = link.timing(mode)
    seconds = message_bits/rate
    fading = PRESETS[model]['spread_hz'] if model in PRESETS else None
    return dict(trials=trials, seconds_per_trial=seconds, interleaver_span_s=span,
                interleaver_spans=None if span is None else trials*math.floor(seconds/span + 1e-9),
                fading_bandwidth_hz=fading, fade_periods=None if fading is None else trials*seconds*fading,
                minimum=minimum)


def short_units(u):
    """The units below their floor, as text; empty when every unit reaches it."""
    return [f'{u[name]:.0f} {name.replace("_", " ")}' for name in ('interleaver_spans', 'fade_periods')
            if u[name] is not None and u[name] < u['minimum']]


def verdict(row, plan, result):
    """meets, does-not-meet or inconclusive against the row, or None and why there is no verdict."""
    if row is None:
        return dict(verdict=None, reason='no requirement declared')
    if row['uncertain']:
        return dict(verdict=None, reason=f'uncertain transcription: {row["uncertain"]}')
    if row['model'] is None:
        return dict(verdict=None, reason=row['difference'])
    if result['unacquired']:
        return dict(verdict='inconclusive', reason=f'{result["unacquired"]} trials never acquired the pattern; '
                                                   'the BER covers the data phase of the others only')
    if result['missing']:
        return dict(verdict='inconclusive', reason=f'{result["missing"]} planned trials have no observation')
    if result['estimate']['bits'] < plan['required_bits']:
        return dict(verdict='inconclusive', reason='fewer bits than the design needs')
    if short := short_units(plan['units']):
        return dict(verdict='inconclusive', reason=f'only {" and ".join(short)}; a verdict needs '
                                                   f'{plan["units"]["minimum"]} of each')
    bounds = result['estimate']['clustered']
    if bounds['upper'] <= row['ber']:
        return dict(verdict='meets', reason=None)
    if bounds['lower'] > row['ber']:
        return dict(verdict='does-not-meet', reason=None)
    return dict(verdict='inconclusive', reason=f'the {plan["confidence"]:.0%} bounds straddle {row["ber"]:g}')


def make_plan(link, *, mode=None, model=None, snr_db=None, row=None, bits=None, trials=10, pattern_name='pn15',
              confidence=CONFIDENCE, allowed=0, burst_bits=1, minimum_units=MINIMUM_UNITS, pairs=None,
              first_seed=0, snr_reference_hz=2500):
    """A run fixed before any trial.

    A requirement row sets mode, channel and SNR. Its test needs the design's bits times the
    declared burst length, and enough seconds that every independent unit reaches its floor;
    the run gets the larger unless `bits` is given.
    """
    if pattern_name not in PATTERNS:
        raise ValueError(f'unknown pattern {pattern_name!r}; patterns: {", ".join(PATTERNS)}')
    if type(burst_bits) is not int or burst_bits < 1 or type(minimum_units) is not int or minimum_units < 1:
        raise ValueError('burst bits and minimum units must be positive counts')
    test, required = None, None
    if row is not None:
        if mode is not None or model is not None or snr_db is not None:
            raise ValueError('a requirement fixes the mode, channel and SNR')
        if row['model'] is None:
            raise ValueError(f'{row["id"]}: {row["difference"]}')
        if row['rate'] not in link.modes:
            raise ValueError(f'no mode at {row["rate"]} bit/s')
        mode, model, snr_db = link.modes[row['rate']], row['model'], float(row['snr_db'])
        snr_reference_hz = row['snr_reference_hz']
        test = design(row['ber'], confidence, allowed)
        required = test['bits']*burst_bits
        if bits is None and type(trials) is int and trials >= 1:
            rate, span = link.timing(mode)
            fading = PRESETS.get(model, {}).get('spread_hz')
            seconds = max(math.ceil(minimum_units/trials)*span if span else 0.,
                          minimum_units/trials/fading if fading else 0.)
            bits = max(required, trials*math.ceil(seconds*rate))
    if mode is None or model is None or not bits:
        raise ValueError('a run needs a requirement, or a mode, channel and bit count')
    if model in ('identity/1', None) and snr_db is not None:
        raise ValueError('noise needs a channel model other than identity/1')
    if type(trials) is not int or trials < 1 or type(bits) is not int or bits < 1:
        raise ValueError('trials and bits must be positive counts')
    pairs = [tuple(p) for p in pairs] if pairs else [(a, b) for a in link.stations for b in link.stations]
    if any(set(p) - set(link.stations) for p in pairs) or len(set(pairs)) != len(pairs):
        raise ValueError(f'pairs must be distinct sender, receiver pairs of {", ".join(link.stations)}')
    message = 8*math.ceil(bits/trials/8)
    if pattern_name == 'pn9' and 2*message > period(pattern_name):
        raise ValueError(f'pn9 repeats every {period(pattern_name)} bits, so slips in a {message}-bit message '
                         'would be ambiguous; use pn15 or pn23')
    return dict(mode=mode, model=model, snr_db=snr_db, snr_reference_hz=snr_reference_hz, pattern=pattern_name,
                bits=bits, trials=trials, message_bits=message, seeds=list(range(first_seed, first_seed+trials)),
                pairs=[list(p) for p in pairs], confidence=confidence, design=test, burst_bits=burst_bits,
                required_bits=required, units=units(link, mode, model, trials, message, minimum_units))


def _trial(job):
    link, sender, receiver, plan, seed = job
    sent = pattern(plan['pattern'], plan['message_bits'])
    channel = dict(model=plan['model'], snr_db=plan['snr_db'], snr_reference_hz=plan['snr_reference_hz'], seed=seed)
    try:
        heard = unpack(link.transfer(sender, receiver, plan['mode'], pack(sent), channel))
    except Exception as error:
        return dict(sender=sender, receiver=receiver, seed=seed, outcome='trial-error',
                    error=f'{type(error).__name__}: {error}')
    counts = count(sent, heard, plan['pattern'])
    return dict(sender=sender, receiver=receiver, seed=seed, error=None,
                outcome='counted' if counts['acquired'] else 'not-acquired', **counts)


def run(out, link, plan, row=None, workers=None, report=print):
    """Every planned trial for every pair, the BER of each pair and its verdict; writes result.json."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    jobs = [(link, s, r, plan, seed) for s, r in plan['pairs'] for seed in plan['seeds']]
    rows = []
    pool = None if workers == 1 else ProcessPoolExecutor(workers or max(1, (os.cpu_count() or 2)//2),
                                                         mp_context=multiprocessing.get_context('spawn'))
    try:
        with (out / 'trials.jsonl').open('x') as journal:
            for trial in (pool.map if pool else map)(_trial, jobs):
                rows.append(trial)
                journal.write(json.dumps(trial) + '\n')
                journal.flush()
                report(line(trial))
    finally:
        if pool:
            pool.shutdown()
    pairs = []
    for sender, receiver in plan['pairs']:
        mine = [t for t in rows if (t['sender'], t['receiver']) == (sender, receiver)]
        valid = [t for t in mine if t['outcome'] == 'counted']
        result = dict(sender=sender, receiver=receiver,
                      missing=sum(t['outcome'] == 'trial-error' for t in mine),
                      unacquired=sum(t['outcome'] == 'not-acquired' for t in mine),
                      totals={k: sum(t[k] for t in valid) for k in COUNTS},
                      estimate=estimate(valid, plan['confidence']))
        pairs.append(result | dict(verdict=verdict(row, plan, result)))
    result = dict(schema='hfinterop.phy-ber/1', requirement=row, plan=plan, provenance=link.provenance(),
                  pairs=pairs)
    (out / 'result.json').write_text(json.dumps(result, indent=1) + '\n')
    return result


def line(trial):
    head = f'{trial["sender"]:>8} -> {trial["receiver"]:<8} seed {trial["seed"]:<4}'
    if trial['error']:
        return f'{head} trial-error: {trial["error"]}'
    if not trial['acquired']:
        return f'{head} not acquired: the pattern never appeared in {trial["bits"]} bits sent'
    return (f'{head} {trial["errors"]}/{trial["bits"]} errors ({trial["flipped"]} flipped, {trial["lost"]} lost, '
            f'{trial["unsynced"]} unsynced; {trial["inserted"]} inserted, {trial["slips"]} slips, '
            f'{trial["sync_losses"]} sync losses)')


def summary(pair):
    e, v = pair['estimate'], pair['verdict']
    rate = '-' if e['ber'] is None else f'{e["ber"]:.3g}, {e["confidence"]:.0%} bounds {e["clustered"]["lower"]:.3g}' \
        f' to {e["clustered"]["upper"]:.3g}'
    return (f'{pair["sender"]:>8} -> {pair["receiver"]:<8} {e["errors"]}/{e["bits"]} BER {rate} '
            f'{v["verdict"] or "no verdict"}' + (f' ({v["reason"]})' if v['reason'] else ''))
