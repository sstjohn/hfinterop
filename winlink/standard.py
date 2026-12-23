# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Targets and scoring rules, in exact integers."""
from fractions import Fraction
import math

RELEASE = '2026-12-03'
RATE = 48000
PROFILES = ('WGN', 'MPG', 'MPP')
CHANNEL = {
    'WGN': dict(paths=1, delay_ms=0., spread_hz=0.),
    'MPG': dict(paths=2, delay_ms=.5, spread_hz=.1),
    'MPP': dict(paths=2, delay_ms=2., spread_hz=1.),
}
SPREAD_DEFINITION = 'two standard deviations of a Gaussian Doppler power spectrum'
# The IONOS firmware's Doppler filter is 9.1 dB down at the nominal spread and 37.1 dB down at twice it,
# which puts the nominal spread at 2.05 to 2.07 standard deviations.
IONOS_SPREAD_SIGMAS = (2.05, 2.07)
PASSBAND_HZ = (300, 3300)
SNR_REFERENCE_HZ = 3000
SNR_TOLERANCE_DB = 1.
OCCUPIED_CEILING_HZ = 2400
SPEED_TARGETS = {
    'WGN': {20: 44000, 25: 44000, 30: 44000},
    'MPG': {20: 23650, 25: 31350, 30: 41250},
    'MPP': {20: 24200, 25: 26400, 30: 37400},
}
REFERENCE = {
    'WGN': {20: 40000, 25: 40000, 30: 40000},
    'MPG': {20: 21500, 25: 28500, 30: 37500},
    'MPP': {20: 22000, 25: 24000, 30: 34000},
}
WEAK_TARGET = 1500
POINTS_REQUIRED = 2

PATHS = {
    'speed': dict(payload_bytes=120000, deadline_seconds=600, snrs=(20, 25, 30), profiles=PROFILES),
    'weak': dict(payload_bytes=32000, deadline_seconds=2400, snrs=(0,), profiles=('MPG', 'MPP')),
}
SERIES = {
    'screen': dict(trials=5, speed=5, weak=4, section='A3'),
    'validation': dict(trials=20, speed=19, weak=18, section='2'),
}
SWEEP_SNRS = tuple(range(30, -5, -5))
SWEEP_TRIALS = 5


def target(path, profile, snr):
    if path == 'speed':
        return SPEED_TARGETS[profile].get(snr)
    if path == 'weak':
        return WEAK_TARGET if snr == 0 and profile in PATHS['weak']['profiles'] else None
    raise ValueError('unknown path')


def matrix(path, series='screen', *, sweep=False):
    counts = SERIES[series]
    rows = [(p, s, counts['trials'], 'scored') for p in PATHS[path]['profiles'] for s in PATHS[path]['snrs']]
    if path == 'weak':
        rows.append(('WGN', 0, SERIES['screen']['trials'], 'recorded'))
    if sweep:
        covered = {(p, s) for p, s, n, _ in rows if n >= SWEEP_TRIALS}
        rows += [(p, s, SWEEP_TRIALS, 'sweep') for p in PROFILES for s in SWEEP_SNRS if (p, s) not in covered]
    return rows


def peak_referenced(snr_db, papr_db):
    """SNR on the IONOS dial: a sine at the transmit peak, whose power is half the peak's square."""
    return None if snr_db is None or papr_db is None else snr_db+papr_db-10*math.log10(2)


def judge(verified_bytes, elapsed_samples, payload_bytes, deadline_seconds):
    limit = deadline_seconds*RATE
    for value in (verified_bytes, payload_bytes, limit):
        if type(value) is not int or value < 0:
            raise ValueError('trial counts must be nonnegative integers')
    if elapsed_samples is not None and (type(elapsed_samples) is not int or elapsed_samples <= 0):
        raise ValueError('elapsed samples must be a positive integer')
    if verified_bytes > payload_bytes:
        raise ValueError('more verified bytes than the attachment holds')
    success = verified_bytes == payload_bytes > 0 and elapsed_samples is not None and elapsed_samples <= limit
    return dict(success=success, credited_bytes=payload_bytes if success else 0,
                charged_samples=elapsed_samples if success else limit)


def goodput(judged):
    samples = sum(j['charged_samples'] for j in judged)
    return Fraction(sum(j['credited_bytes'] for j in judged)*60*RATE, samples) if samples else None


def score_point(judged, *, path, profile, snr, series='screen', calibrated, trials=None):
    rule = SERIES[series]
    scheduled = rule['trials'] if trials is None else trials
    wanted = target(path, profile, snr)
    rate = goodput(judged)
    delivered = sum(j['success'] for j in judged)
    reasons = []
    if len(judged) != scheduled:
        reasons.append(f'{len(judged)} of {scheduled} scheduled trials have a valid outcome')
    if calibrated is not True:
        reasons.append('receive SNR not verified within 1 dB in both directions')
    met = None
    if wanted is not None:
        met = dict(deliveries=delivered >= rule[path], goodput=rate is not None and rate >= wanted)
    if reasons:
        verdict = 'incomplete'
    elif met is None:
        verdict = 'recorded'
    else:
        verdict = 'qualifies' if all(met.values()) else 'below-target'
    return dict(profile=profile, snr_db=snr, verdict=verdict, reasons=reasons, trials=len(judged),
                scheduled=scheduled, deliveries=delivered, deliveries_required=rule[path] if wanted else None,
                goodput_bytes_per_minute=float(rate) if rate is not None else None,
                goodput_exact=[rate.numerator, rate.denominator] if rate is not None else None,
                target_bytes_per_minute=wanted, met=met)


def score_path(points, *, path, recorded=()):
    profiles = {}
    for profile in PATHS[path]['profiles']:
        rows = {p['snr_db']: p for p in points if p['profile'] == profile and p['snr_db'] in PATHS[path]['snrs']}
        good = sum(p['verdict'] == 'qualifies' for p in rows.values())
        open_points = len(PATHS[path]['snrs']) - sum(p['verdict'] in ('qualifies', 'below-target') for p in rows.values())
        need = POINTS_REQUIRED if path == 'speed' else 1
        profiles[profile] = dict(qualifying_points=good, required=need, open_points=open_points,
                                 verdict='fail' if good+open_points < need else 'incomplete' if open_points else 'pass')
    verdicts = [p['verdict'] for p in profiles.values()]
    noted = [(p, s) for p, s, _, role in matrix(path) if role == 'recorded']
    have = {(p['profile'], p['snr_db']) for p in (*points, *recorded) if p['verdict'] == 'recorded'}
    if set(noted)-have:
        verdicts.append('incomplete')
    verdict = 'fail' if 'fail' in verdicts else 'incomplete' if 'incomplete' in verdicts else 'pass'
    return dict(path=path, verdict=verdict, profiles=profiles)
