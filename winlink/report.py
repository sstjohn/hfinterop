# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Score a run and write its record."""
import csv
import json
import math
import platform
from pathlib import Path
from statistics import median

from interop_kit import sha256
from interop_sweep import artifact_inventory, digest
from winlink.calibrate import NOISE_SAMPLES, cell_name, within
from winlink.integration import collect
from winlink.requirements import OUTSIDE, REQUIREMENTS
from winlink.runner import ROUTING_TOLERANCE, following
from winlink.standard import (OCCUPIED_CEILING_HZ, PASSBAND_HZ, PATHS, RATE, RELEASE, SERIES, SNR_TOLERANCE_DB, judge,
                              peak_referenced, score_path, score_point)
from winlink.stations import fixed_drive
from verdict_stats import CONFIDENCE, lower_bound, threshold

DIRECTIONS = ('A->B', 'B->A')
DIFFERENCES = (
    "Both stations run hfmodem's B2F session code, not Winlink Express.",
    'Stations are driven on a shared sample clock through their staged adapters. No sound card, radio or PTT line '
    'is involved, and compute time never delays a station.',
    'One call command is given per trial. If the modem gives up calling, the trial has failed.',
    'The receiver hears nothing of its own transmitter, and both directions share a fixed 50 ms path.',
)


CAUSES = dict(station="The station's keyed level accounts for the miss.",
              noise='The noise power accounts for the miss, a bench fault.',
              calibration="Calibration's own error accounts for most of the miss.")


LEVELS = {
    False: 'The adapter sets every transmitted burst to 0.12 RMS. A radio with one fixed drive setting would send '
           'waveforms with higher peaks at lower mean power.',
    True: 'One fixed gain serves every transmission, as a drive setting does. SNR is set on the mean power of what each '
          'station keys as sender or as receiver.',
}


def snr_off(row, trial):
    if trial['profile'] != 'WGN' or not trial['noise']:
        return {}
    return {d: c['measured']['snr_db'] for d, c in row['channels'].items() if c['measured']['snr_db'] is not None
            and abs(c['measured']['snr_db']-trial['snr_db']) > SNR_TOLERANCE_DB}


def noise_tolerance_db(samples):
    # A noise power read over T seconds of band B varies by 1/sqrt(B*T); allow six of that, trial against calibration.
    band = PASSBAND_HZ[1]-PASSBAND_HZ[0]
    spread = math.sqrt(RATE/(band*samples)+RATE/(band*NOISE_SAMPLES))
    return 10*math.log10(1+6*spread)


def snr_attribution(row, trial, calibration):
    """Split a receive-SNR miss into terms the bench measured; the three offsets sum to it."""
    point = next((p for p in (calibration or {}).get('points', [])
                  if (p['profile'], p['snr_db']) == (trial['profile'], trial['snr_db'])), None)
    if point is None:
        return None
    out = {}
    for d, measured in snr_off(row, trial).items():
        heard, cal = row['channels'][d], point['senders'][trial['sender']][d]
        keyed = 10*math.log10(heard['measured']['signal_mean_square']/cal['signal_mean_square'])
        noise = 10*math.log10(heard['measured']['noise_mean_square']/cal['noise_mean_square'])
        allowed, error = noise_tolerance_db(heard['samples']), cal['measured_db']-cal['set_db']
        out[d] = dict(station=d[0], set_snr_db=trial['snr_db'], measured_snr_db=measured, keyed_offset_db=keyed,
                      noise_offset_db=noise, noise_tolerance_db=allowed, calibration_error_db=error,
                      cause='noise' if abs(noise) > allowed else 'station' if abs(keyed) >= abs(error) else 'calibration')
    return out


def evidence_problem(path, row, plan, trial):
    if row.get('plan_sha256') != plan['plan_sha256']:
        return 'result belongs to another plan'
    if row.get('clipped'):
        return 'the bench clipped '+' and '.join(row['clipped'])
    if off := snr_off(row, trial):
        return 'receive SNR was '+', '.join(f'{v:.1f} dB {d}' for d, v in off.items())
    if any(row['trial'].get(k) != v for k, v in trial.items()):
        return 'result was run with other settings'
    if artifact_inventory(path/'evidence') != row.get('artifacts'):
        return 'evidence files changed after the run'
    return None


def per_minute(count, seconds):
    return count*60/seconds if seconds else None


def link_modes(row, receiver):
    """What the receiving station took on each link mode, from the call to its verification or the call's end."""
    spans = (row.get('link_spans') or {}).get(receiver)
    if not spans:
        return None
    call = row['call']
    begin = call['call_sample']
    stop = call['verified_samples'][receiver] or call['end_sample']
    modes = {}
    for span, after in zip(spans, [*spans[1:], None]):
        if span['mode'] is None:
            continue
        start, end = max(span['sample'], begin), min(after['sample'] if after else stop, stop)
        mode = modes.setdefault(span['mode'], dict(bytes=0, seconds=0., first_seconds=(start-begin)/RATE))
        mode['bytes'] += span['bytes']
        mode['seconds'] += max(end-start, 0)/RATE
    total = sum(m['bytes'] for m in modes.values())
    for m in modes.values():
        m.update(share=m['bytes']/total if total else None, bytes_per_minute=per_minute(m['bytes'], m['seconds']))
    return modes


def link_mode_cell(records):
    rows = [r for r in records if r.get('link_modes')]
    if not rows:
        return None
    cell = {}
    for name in sorted({m for r in rows for m in r['link_modes']}):
        mine = [r['link_modes'].get(name) or dict(bytes=0, seconds=0., share=0.) for r in rows]
        count, seconds = sum(m['bytes'] for m in mine), sum(m['seconds'] for m in mine)
        shares = [m['share'] for m in mine if m['share'] is not None]
        cell[name] = dict(bytes=count, seconds=seconds, median_share=median(shares) if shares else None,
                          bytes_per_minute=per_minute(count, seconds))
    return cell


def trial_records(store, plan, calibration):
    records = []
    trims = (calibration or {}).get('trims', {})
    for trial in plan['trials']:
        path, row = store.selected(trial['trial'])
        attempts = [dict(attempt=p.name, valid=bool(r and r['valid']), reached_seconds=(r or {}).get('reached_seconds'),
                         reason=None if r and r['valid'] else (r or {}).get('detail') or (r or {}).get('infrastructure')
                         or 'no result: interrupted, or still running') for p, r in store.attempts(trial['trial'])]
        record = dict(trial, attempts=attempts, status='not-run' if not attempts else 'no-valid-outcome')
        if row is None and store.audit(trial['trial']):
            record.update(status='rejected', problem=store.audit(trial['trial']))
        if row is not None:
            record['environment'] = row.get('environment')
            record['transmit'] = {side: {k: t.get(k) for k in ('widest', 'widest_steady', 'papr_db')}
                                  for side, t in row['transmit'].items()}
            problem = store.audit(trial['trial']) or evidence_problem(path, row, plan, trial)
            expected = [trims.get(trial['sender'], {}).get(cell_name(trial['profile'], trial['snr_db']), {}).get(d) for d in DIRECTIONS]
            if problem is None and row['trial']['trim_db'] != expected:
                problem = 'result was run on another calibration'
            if problem:
                record.update(status='rejected', problem=problem)
                if problem.startswith('receive SNR'):
                    record['snr_attribution'] = snr_attribution(row, trial, calibration)
            else:
                verdict = judge(row['verified_bytes'], row['elapsed_samples'], trial['payload_bytes'],
                                trial['deadline_seconds'])
                measured = {d: row['channels'][d]['measured'] for d in DIRECTIONS}
                record.update(
                    status='scored', outcome=row['outcome'], judged=verdict, verified_bytes=row['verified_bytes'],
                    elapsed_seconds=row['elapsed_samples']/RATE if row['elapsed_samples'] else None,
                    charged_seconds=verdict['charged_samples']/RATE,
                    acquisition_seconds=row['acquisition_seconds'], teardown=row['teardown'],
                    measured_snr_db={d: m['snr_db'] for d, m in measured.items()},
                    peak_referenced_snr_db={d: peak_referenced(m['snr_db'], row['transmit'][d[0]].get('papr_db'))
                                            for d, m in measured.items()},
                    headroom_db={d: m['headroom_db'] for d, m in measured.items()},
                    keyed_level_db={s: row['transmit'].get(s, {}).get('level_db') for s in 'AB'},
                    delivered_levels=row.get('delivered_levels'), logs=str(path.relative_to(store.root)/'evidence'),
                    result_sha256=digest(row),
                    bytes_per_minute=per_minute(verdict['credited_bytes'], verdict['charged_samples']/RATE),
                    link_modes=link_modes(row, 'B' if trial['sender'] == 'A' else 'A'),
                    delivery_diagnosis=row.get('call', {}).get('delivery_diagnosis'))
        records.append(record)
    return records


def bench_problem(store, plan, calibration):
    if calibration is None:
        return 'the bench was never calibrated'
    if calibration.get('plan_sha256') != plan['plan_sha256']:
        return 'the calibration belongs to another plan'
    if sha256(store.root/'calibration.json') not in {r.get('sha256') for r in store.ledger() if r['event'] == 'calibrated'}:
        return 'the calibration was changed or replaced'
    for trial in plan['clean']:
        path, row = store.selected(trial['trial'])
        if row is None or row['verified_bytes'] != trial['payload_bytes']:
            return f'{trial["trial"]} did not verify'
        if problem := store.audit(trial['trial']) or evidence_problem(path, row, plan, trial):
            return f'{trial["trial"]}: {problem}'
    routed = {r['trial']: r for r in calibration['routing']['rows']}
    for trial in plan['clean']:
        r = routed.get(trial['trial'])
        if r is None or max(r['largest_difference'].values()) >= ROUTING_TOLERANCE or min(r['keyed_samples'].values()) <= 0:
            return 'audio was not shown to pass through the channel both ways'
    return None


def level_error(point, records):
    worst = 0.
    for sender, rows in point['senders'].items():
        mine = [r for r in records if r['status'] == 'scored' and r['sender'] == sender
                and (r['profile'], r['snr_db']) == (point['profile'], point['snr_db'])]
        for station, direction in zip('AB', DIRECTIONS):
            row = rows[direction]
            keyed = [10**((r['keyed_level_db'][station]-row['keyed_level_db'])/10) for r in mine
                     if r['keyed_level_db'][station] is not None]
            if keyed:
                error = row['measured_db']+10*math.log10(sum(keyed)/len(keyed))-row['set_db']
                worst = max(worst, error, key=abs)
    return worst


def score(plan, calibration, records, problem=None):
    good = {(p['profile'], p['snr_db']): set(p['senders']) == {'A', 'B'} and all(
        within(rows) and all(r['set_db'] == p['snr_db'] for r in rows.values()) for rows in p['senders'].values())
        for p in (calibration or {}).get('points', [])}
    errors = {(p['profile'], p['snr_db']): level_error(p, records) for p in (calibration or {}).get('points', [])}
    trusted = problem is None
    points, sweep = [], []
    for cell in plan['cells']:
        key = (cell['profile'], cell['snr_db'])
        judged = [r['judged'] for r in records if (r['profile'], r['snr_db']) == key and r['status'] == 'scored']
        point = score_point(judged, path=plan['path'], profile=cell['profile'], snr=cell['snr_db'],
                            series=plan['series'], trials=cell['trials'], calibrated=trusted and good.get(key) is True and abs(errors[key]) <= SNR_TOLERANCE_DB)
        point['snr_error_db'] = errors.get(key)
        point['link_modes'] = link_mode_cell([r for r in records if (r['profile'], r['snr_db']) == key and r['status'] == 'scored'])
        (points if cell['role'] == 'scored' else sweep).append(point | dict(role=cell['role']))
    return dict(points=points, recorded=sweep, path=score_path(points, path=plan['path'], recorded=sweep))


def supplementary(score, records, path):
    """Confidence statements beside the standard's counts; the verdict never reads them."""
    family = len(PATHS[path]['profiles'])*len(PATHS[path]['snrs'])
    complete = {(p['profile'], p['snr_db']) for p in (*score['points'], *score['recorded']) if p['verdict'] != 'incomplete'}
    ladders = {}
    for r in records:
        if r['status'] == 'scored' and (r['profile'], r['snr_db']) in complete:
            ladders.setdefault(r['profile'], []).append((r['snr_db'], r['judged']['success'], None))
    return dict(scope='supplementary: not part of the standard and never read by its verdict', confidence=CONFIDENCE,
                family=family,
                points=[dict(profile=p['profile'], snr_db=p['snr_db'], verdict=p['verdict'], deliveries=p['deliveries'],
                             trials=p['trials'], lower_bound=lower_bound(p['deliveries'], p['trials']),
                             simultaneous_lower_bound=lower_bound(p['deliveries'], p['trials'], 1-(1-CONFIDENCE)/family))
                        for p in score['points'] if p['verdict'] in ('qualifies', 'below-target')],
                thresholds={profile: threshold(trials) for profile, trials in ladders.items()
                            if len({t[0] for t in trials}) > 1})


def guarded(compute, *args):
    """A statistics failure is recorded in its own section and never stops the record."""
    try:
        return compute(*args)
    except Exception as error:
        return dict(error=f'{type(error).__name__}: {error}', points=[], thresholds={})


def widest(rows, key):
    found = [dict(t[key], trial=name) for name, t in rows if t.get(key)]
    return max(found, key=lambda b: b['width_hz'], default=None)


def spectrum(records, store, plan):
    rows = [(r['trial'], t) for r in records for t in r.get('transmit', {}).values()]
    for trial in plan['clean']:
        _, row = store.selected(trial['trial'])
        rows += [(trial['trial'], t) for t in (row or {}).get('transmit', {}).values()]
    top, steady = widest(rows, 'widest'), widest(rows, 'widest_steady')
    if top is None:
        verdict = 'incomplete'
    elif top['width_hz'] <= OCCUPIED_CEILING_HZ:
        verdict = 'within-ceiling'
    elif steady is not None and steady['width_hz'] <= OCCUPIED_CEILING_HZ:
        verdict = 'short-bursts-above-ceiling'
    else:
        verdict = 'above-ceiling'
    return dict(verdict=verdict, ceiling_hz=OCCUPIED_CEILING_HZ, widest=top, widest_steady=steady,
                setting_hz=plan['selection']['bandwidth_hz'],
                scope='bursts sent in this run; states it never used are not covered')


def build(store):
    plan = store.plan(check=False)
    body = {k: v for k, v in plan.items() if k != 'plan_sha256'}
    if digest(body) != plan['plan_sha256']:
        raise ValueError('the plan was changed after it was written')
    if plan['harness_sha256']['winlink/standard.py'] != sha256(Path(__file__).with_name('standard.py')):
        raise ValueError('the scoring rules changed since this plan was written; report with the hfinterop that ran it')
    path = store.root/'calibration.json'
    calibration = json.loads(path.read_text()) if path.exists() else None
    records = trial_records(store, plan, calibration)
    problem = bench_problem(store, plan, calibration)
    result = score(plan, calibration, records, problem)
    checks = collect(store, plan)
    return dict(schema='hfinterop.winlink-record/1', standard=RELEASE, path=plan['path'], series=plan['series'],
                sweep=plan['sweep'], plan_sha256=plan['plan_sha256'], verdict=result['path']['verdict'], score=result,
                supplementary=guarded(supplementary, result, records, plan['path']),
                occupied_bandwidth=spectrum(records, store, plan), calibration=calibration, trials=records,
                only=plan['only'], bench_problem=problem, integration=dict(checks=checks) if checks else None,
                clean=[dict(trial=t['trial'], result_sha256=digest(r), verified_bytes=r['verified_bytes'],
                            completion_seconds=r['completion_seconds']) if r else dict(trial=t['trial'], result_sha256=None)
                       for t in plan['clean'] for _, r in [store.selected(t['trial'])]],
                scoring_sha256=sha256(Path(__file__).with_name('standard.py')),
                reported_on=platform.platform())


def number(value, places=1):
    return '' if value is None else f'{value:,.{places}f}'


def point_rows(points):
    rows = []
    for p in points:
        rate = p['goodput_bytes_per_minute']
        rows.append(f'| {p["profile"]} | {p["snr_db"]:+d} | {p["deliveries"]} of {p["scheduled"]} | {p["trials"]} | '
                    f'{number(rate, 0)} | {number(p["target_bytes_per_minute"], 0) or "recorded only"} | {p["verdict"]}'
                    + (f': {"; ".join(p["reasons"])}' if p['reasons'] else '')+' |')
    return rows


def interval(estimate):
    lo, hi = estimate['interval_db']
    if estimate['interval_shape'] == 'disjoint':
        return 'any SNR except '+bracket(estimate['excluded_db'])
    if lo is None and hi is None:
        return 'any SNR'
    return f'{lo:+.1f} to {hi:+.1f}'


def bracket(bounds):
    lo, hi = bounds
    if lo is None:
        return f'at or below {hi:+.1f} dB'
    if hi is None:
        return f'at or above {lo:+.1f} dB'
    return f'{lo:+.1f} to {hi:+.1f} dB'


def curve(fit):
    if fit['status'] == 'fitted':
        return [cell for e in fit['estimates'] for cell in (
            f'{e["snr_db"]:+.1f}'+(' (outside the SNRs run)' if e['extrapolated'] else ''), interval(e))] + ['logistic fit']
    lo, hi = fit['bracket_db'] or (None, None)
    plain = {'all-delivered': lambda: f'every trial delivered, down to {hi:+.0f} dB',
             'none-delivered': lambda: f'no trial delivered, up to {lo:+.0f} dB',
             'separated': lambda: f'a step {bracket((lo, hi))}; no curve fits',
             'single-level': lambda: 'one SNR only', 'not-increasing': lambda: 'delivery does not rise with SNR'}
    return ['', '', '', '', plain[fit['status']]()]


def supplementary_rows(extra):
    out = ['', '## Supplementary statistics', '',
           'Not part of the standard: its counts above decide every verdict. A delivery is a trial whose attachment '
           'verified within its deadline.']
    if extra.get('error'):
        return out+['', f'Not computed: {extra["error"]}.']
    if extra['points']:
        out += ['', f'Exact one-sided {extra["confidence"]:.0%} lower bounds on the per-trial delivery probability of each '
                f'complete scored point. The simultaneous bound holds at once for all {extra["family"]} points the path '
                'schedules.', '',
                '| Profile | Set SNR, dB | Point | Verified | Lower bound | Simultaneous lower bound |',
                '| --- | --- | --- | --- | --- | --- |']
        out += [f'| {q["profile"]} | {q["snr_db"]:+d} | {q["verdict"]} | {q["deliveries"]} of {q["trials"]} | '
                f'{q["lower_bound"]:.3f} | {q["simultaneous_lower_bound"]:.3f} |' for q in extra['points']]
    if extra['thresholds']:
        out += ['', f'SNR at which a logistic delivery curve reaches 50% and 90%, with {extra["confidence"]:.0%} '
                'profile-likelihood intervals, from the trials of every complete point of each profile.', '',
                '| Profile | Trials | 50%, dB | Interval | 90%, dB | Interval | Basis |',
                '| --- | --- | --- | --- | --- | --- | --- |']
        out += [f'| {name} | {fit["trials"]} | '+' | '.join(curve(fit))+' |' for name, fit in extra['thresholds'].items()]
    return out


def link_mode_rows(record):
    cells = [p for p in record['score']['points']+record['score']['recorded'] if p.get('link_modes')]
    if not cells:
        return []
    out = ['', '## Link modes, supplementary', '',
           'Bytes each receiving station took on each link mode its modem reported, from the call to verification, '
           'and the rate on that mode alone. The standard scores the whole call; these figures do not change a verdict.',
           '', '| Profile | Set SNR, dB | Mode | Bytes | Median share | Seconds | Mode bytes/min | Call bytes/min |',
           '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for p in cells:
        out += [f'| {p["profile"]} | {p["snr_db"]:+d} | {name} | {m["bytes"]} | {number(m["median_share"], 2)} | '
                f'{number(m["seconds"])} | {number(m["bytes_per_minute"], 0)} | {number(p["goodput_bytes_per_minute"], 0)} |'
                for name, m in p['link_modes'].items()]
    out += ['', '| Trial | Mode | Bytes | Share | Reached at, s | Seconds | Mode bytes/min | Call bytes/min |',
            '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for r in record['trials']:
        out += [f'| {r["trial"]} | {name} | {m["bytes"]} | {number(m["share"], 2)} | {number(m["first_seconds"])} | '
                f'{number(m["seconds"])} | {number(m["bytes_per_minute"], 0)} | {number(r["bytes_per_minute"], 0)} |'
                for name, m in (r.get('link_modes') or {}).items()]
    return out


def markdown(record, plan):
    s, cal = plan['selection'], record['calibration']
    source = plan['endpoints'][0].get('source_receipt') or {}
    systems = sorted({f'{e["platform"]}, Python {e["python"].split()[0]}'
                      for e in (t.get('environment') for t in record['trials']) if e})
    if not systems and plan.get('platform'):
        # Plans written before trials recorded their environment named the planning host.
        systems = [f'{plan["platform"]["system"]}, Python {plan["platform"]["python"]}']
    if isinstance(source.get('source'), dict):
        inner = source['source']
        source = dict(source_url=inner.get('banner') or inner.get('url'),
                      commit=inner.get('commit') or next((f['sha256'] for f in (inner.get('files') or {}).values()
                                                          if isinstance(f, dict)), ''))
    out = ['# Winlink HF modem screening record', '',
           f'Standard: Release 3 December 2026 ({record["standard"]}). Path: **{record["path"]}**. '
           f'Series: {record["series"]} (section {SERIES[record["series"]]["section"]}).', '',
           f'**Result: {record["verdict"]}.** This is a software screen. Acceptance also needs the validation on a '
           'hardware IONOS bench.', '']
    if record['only']:
        out += [f'This run was limited to {", ".join(record["only"])}. The other cells were never scheduled to run.', '']
    if record['bench_problem']:
        out += [f'**Nothing here is scored: {record["bench_problem"]}.**', '']
    for name, p in record['score']['path']['profiles'].items():
        out.append(f'- {name}: {p["verdict"]}, {p["qualifying_points"]} qualifying of {p["required"]} needed'
                   + (f', {p["open_points"]} still open' if p['open_points'] else ''))
    head = ['| Profile | Set SNR, dB | Verified | Trials run | Bytes/min | Target | Point |',
            '| --- | --- | --- | --- | --- | --- | --- |']
    out += ['', '## Scored points', '', *head, *point_rows(record['score']['points'])]
    if record['score']['recorded']:
        out += ['', '## Recorded points, not scored', '', *head, *point_rows(record['score']['recorded'])]
    extra = record['supplementary']
    if extra.get('error') or extra['points'] or extra['thresholds']:
        out += supplementary_rows(record['supplementary'])
    w = record['occupied_bandwidth']
    out += ['', '## Occupied bandwidth', '',
            'No keyed bursts recorded.' if w['widest'] is None else
            f'Ceiling {w["ceiling_hz"]} Hz: {w["verdict"]}. Setting {w["setting_hz"]} Hz. This covers {w["scope"]}.', '',
            *(f'- Widest {what}: {b["width_hz"]:.0f} Hz, from {b["lower_hz"]:.0f} to {b["upper_hz"]:.0f} Hz, '
              f'{b["samples"]/RATE:.1f} s long, in {b["trial"]}'
              for what, b in (('burst of all', w['widest']), ('burst of 2 s or more', w['widest_steady'])) if b)]
    out += ['', '## Bench', '',
            f'- Modem: `{s["a"]}`, protocol `{s["protocol"]}`, setting {s["bandwidth_hz"]} Hz, two instances',
            f'- Build: `{source.get("source_url") or source.get("requested_ref") or "see plan.json"}` '
            f'`{source.get("verified_commit") or source.get("source_pin") or source.get("commit") or ""}`',
            f'- Host interface: {plan["endpoints"][0]["surface"]}, compression off'
            + ''.join(f', {k} {v}' for k, v in (plan.get('controls') or {}).items()),
            f'- System: {"; ".join(systems) or "no trial has run"}',
            f'- Harness: B2F peer to peer, hfmodem.winlink {plan["b2f"]["version"]}',
            f'- Channel: `{plan["backend"]}`, {json.dumps(plan["channel"].get("commit") or plan["channel"].get("filter", {}).get("id"))}',
            f'- Payloads: `{plan["payload_generator"]}`, root seed `{plan["root_seed"]}`, hashes per trial in plan.json',
            f'- Scoring: `winlink/standard.py`, SHA-256 `{record["scoring_sha256"]}`',
            f'- Harness files: SHA-256 of each in plan.json, plan `{record["plan_sha256"]}`', '',
            '```text', 'A host -> A modem TX -> channel A->B (fading, 300-3,300 Hz, noise) -> B modem RX -> B host',
            'B host -> B modem TX -> channel B->A (fading, 300-3,300 Hz, noise) -> A modem RX -> A host', '```']
    out += ['', '## Calibration', '']
    if cal is None:
        out.append('Not done.')
    else:
        errors = [p['snr_error_db'] for p in record['score']['points']+record['score']['recorded']
                  if p['trials'] and p['snr_error_db'] is not None]
        if errors:
            out += [f'Largest gap between a cell\'s set SNR and the mean SNR its own trials were given: '
                    f'{max(errors, key=abs):+.2f} dB.', '']
        out += [f'Both directions replayed through the channel: {"yes" if cal["routing"]["passed"] else "NO"}.', '',
                '| Profile | Set, dB | Sender | Direction | Dialled | Measured | Error | Std. error | Within 1 dB |',
                '| --- | --- | --- | --- | --- | --- | --- | --- | --- |']
        for p in cal['points']:
            for who, d, r in ((s if cal['by_role'] else 'either', d, r) for s in ('AB' if cal['by_role'] else 'A')
                              for d, r in p['senders'][s].items()):
                out.append(f'| {p["profile"]} | {p["snr_db"]:+d} | {who} | {d} | {r["dialled_db"]:.1f} | {r["measured_db"]:.2f} | '
                           f'{r["error_db"]:+.2f} | {r["standard_error_db"]:.2f} | {"yes" if within(p["senders"]["B" if who == "B" else "A"]) else "NO"} |')
    out += ['', '## Trials', '',
            'Measured SNR is for that trial alone, so a deep or shallow fade moves it away from the set value.', '',
            '| Trial | Sender | Set | Measured A->B | Measured B->A | Acquired, s | Elapsed, s | Charged, s | Bytes | '
            'Outcome | Close | Channel index |', '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for r in record['trials']:
        if r['status'] != 'scored':
            why = r.get('problem') or '; '.join(a['reason'] or '' for a in r['attempts']) or 'not run'
            out.append(f'| {r["trial"]} | {r["sender"]} | {r["snr_db"]:+d} | | | | | | | {r["status"]}: {why} | | {r["replicate"]} |')
            continue
        m = r['measured_snr_db']
        out.append(f'| {r["trial"]} | {r["sender"]} | {r["snr_db"]:+d} | {number(m["A->B"])} | {number(m["B->A"])} | '
                   f'{number(r["acquisition_seconds"])} | {number(r["elapsed_seconds"])} | {number(r["charged_seconds"])} | '
                   f'{r["verified_bytes"]} | {r["outcome"]} | {r["teardown"]["status"]} | {r["replicate"]} |')
    refused = [(r['trial'], d, a) for r in record['trials'] for d, a in (r.get('snr_attribution') or {}).items()]
    if refused:
        out += ['', '## Receive SNR refusals', '',
                'Offsets are against calibration: the keyed level it measured for that station in that role, and the '
                'noise it measured at the same dial. Keyed offset less noise offset plus calibration error is the miss.',
                '']
        out += [f'- {name}, {d}: {a["measured_snr_db"]:.1f} dB measured against {a["set_snr_db"]:+d} dB set. '
                f'Station {a["station"]} keyed {a["keyed_offset_db"]:+.2f} dB from its calibrated level; noise was '
                f'{a["noise_offset_db"]:+.2f} dB from calibration (tolerance {a["noise_tolerance_db"]:.2f} dB); '
                f'calibration read {a["calibration_error_db"]:+.2f} dB. {CAUSES[a["cause"]]}' for name, d, a in refused]
    out += link_mode_rows(record)
    extra = [(r['trial'], a) for r in record['trials'] for a in r['attempts'] if not a['valid']]
    out += ['', '## Attempts not counted', '']
    out += [f'- {name}, attempt {a["attempt"]}: {a["reason"]}'
            + (f' (after {a["reached_seconds"]:.0f} s)' if a['reached_seconds'] else '') for name, a in extra] or ['None.']
    if record['integration']:
        out += ['', '## Integration checks', '', '| Scenario | Result | Detail |', '| --- | --- | --- |']
        out += [f'| {c["scenario"]} | {c["verdict"]} | {c["detail"]} |' for c in record['integration']['checks']]
    out += ['', '## Differences from the standard\'s peer-to-peer bench', '']
    out += [f'- {d}' for d in (*DIFFERENCES, LEVELS[fixed_drive(plan['endpoints'][0])])]
    out += ['', '## Evidence hfinterop cannot supply', '']
    out += [f'- Section {r["section"]}, {r["requirement"]}: {r["evidence_needed"]}.' for r in REQUIREMENTS
            if r['coverage'] == OUTSIDE or r['evidence_needed']]
    return '\n'.join(out)+'\n'


def write(store, out=None):
    record = build(store)
    plan = store.plan(check=False)
    base = Path(out) if out else store.root/f'report-{following(p.name[7:] for p in store.root.glob("report-[0-9]*")):03d}'
    base.mkdir(parents=True, exist_ok=False)
    (base/'record.json').write_text(json.dumps(record, indent=1, sort_keys=True)+'\n')
    (base/'SCREENING-RECORD.md').write_text(markdown(record, plan))
    fields = ('trial', 'profile', 'snr_db', 'role', 'sender', 'replicate', 'payload_bytes', 'payload_sha256',
              'deadline_seconds', 'status', 'outcome', 'verified_bytes', 'acquisition_seconds', 'elapsed_seconds',
              'charged_seconds')
    with (base/'trials.csv').open('x', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow([*fields, 'measured_snr_a_to_b_db', 'measured_snr_b_to_a_db', 'attempts'])
        for r in record['trials']:
            m = r.get('measured_snr_db') or {}
            writer.writerow([*(r.get(f) for f in fields), m.get('A->B'), m.get('B->A'), len(r['attempts'])])
    return base, record
