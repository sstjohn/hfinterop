# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Mail exchange, dead path and busy channel checks."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RATE = 48000
SNR = 20
SCENARIOS = ('mail', 'cut-body', 'cut-ack', 'busy')
BYTES = 4096
CALL_SECONDS = 900
RELEASE_SECONDS = 900
BUSY_SECONDS = 30
CLEAR_SECONDS = 120
OWNER = {'mail': 'mail-exchange', 'cut-body': 'ptt-timeout', 'cut-ack': 'ptt-timeout', 'busy': 'busy'}


def check(name, requirement, verdict, detail, **facts):
    return dict(scenario=name, requirement=requirement, verdict=verdict, detail=detail, facts=facts)


def outcome(good):
    return 'pass' if good else 'fail'


class Bench:
    def __init__(self, plan, scenario, directory):
        from winlink.apps import attachment, mail_message
        from winlink.channel import bench
        from winlink.session import CALLS, Session
        from interop_sweep import warm_seconds
        from winlink.trial import cell_for
        self.calls = CALLS
        horizon = (4*CALL_SECONDS+2*RELEASE_SECONDS+600)*RATE
        self.pair = bench('WGN', SNR, seed=plan['root_seed'], replicate=10**7+SCENARIOS.index(scenario),
                          horizon=horizon, backend=plan['backend'])
        self.session = Session(cell_for(plan, dict(sender='A')), self.pair, directory, wall_seconds=plan['wall_seconds'])
        self.data = {s: attachment(plan['root_seed'], 'integration-'+scenario, s, BYTES) for s in 'AB'}
        self.mail = {s: mail_message(CALLS[s], CALLS['B' if s == 'A' else 'A'], seed=plan['root_seed'],
                                     trial='integration-'+scenario, side=s, data=self.data[s]) for s in 'AB'}
        self.session.advance(warm_seconds(plan['selection']['protocol'])*RATE)

    def apps(self, senders, stores=None):
        from winlink.apps import MailApp
        out = {}
        for side in 'AB':
            peer = 'B' if side == 'A' else 'A'
            out[side] = MailApp(side, call=self.calls[side], remote=self.calls[peer], calling=side == 'A',
                                outbox=[self.mail[side]] if side in senders else (),
                                expect={self.mail[peer].mid: [hashlib.sha256(self.data[peer]).hexdigest()]}
                                if peer in senders else {}, store=(stores or {}).get(side))
        return out

    def cut(self):
        self.pair.mute.update(A=True, B=True)
        self.session.note('PATH-DEAD')
        return self.session.now

    def wait_release(self, since):
        s = self.session
        limit = since+RELEASE_SECONDS*RATE
        s.phase = 'close'
        while s.now < limit and any(s.linked.values()):
            s.step(limit)
        dropped = not any(s.linked.values())
        s.advance(s.now+30*RATE)
        for b in s.bursts.values():
            b.flush()
        last = max(b.last_active or 0 for b in s.bursts.values())
        return dict(dropped=dropped, drop_seconds={k: None if v is None or v < since else (v-since)/RATE
                                                   for k, v in s.dropped.items()},
                    last_keyed_seconds=max(0., (last-since)/RATE), quiet_seconds=(s.now-last)/RATE)

    def restore(self):
        self.pair.mute.update(A=False, B=False)
        self.session.note('PATH-RESTORED')


def mail(b):
    apps = b.apps('AB')
    facts = b.session.call('A', apps, deadline=CALL_SECONDS*RATE)
    good = facts['reason'] == 'complete' and all(apps[s].verified for s in 'AB')
    closed = b.session.hang_up('A')
    end = b.session.now-5*RATE
    b.session.bursts['A'].flush(), b.session.bursts['B'].flush()
    stray = max(x.last_active or 0 for x in b.session.bursts.values()) > end
    return [check('mail', 'mail-exchange', outcome(good), 'Both messages arrived whole, one each way, in one session.'
                  if good else f'Ended with {facts["reason"]}.', call=facts,
                  applications={s: a.receipt() for s, a in apps.items()}),
            check('mail', 'mail-exchange', outcome(closed['clean'] and not stray),
                  f'Disconnect: {closed["status"]}' + (', then quiet.' if not stray else ', but a station kept keying.'),
                  close=closed)]


def interrupted(b, name):
    from hfmodem.winlink.store import InboxStore
    s, mid = b.session, b.mail['A'].mid
    first = b.apps('A')
    receiver = first['B']

    def reached():
        if name == 'cut-ack':
            return receiver.verified
        held = receiver.session.in_flight
        return held is not None and held[1] >= .4*held[2]
    facts = s.call('A', first, deadline=CALL_SECONDS*RATE, stop=reached)
    if facts['reason'] != 'stopped':
        return [check(name, 'reconnect', 'not-shown', f'The first call never reached the cut: {facts["reason"]}.',
                      call=facts, applications={k: a.receipt() for k, a in first.items()})]
    partial = receiver.session.partial_block
    release = b.wait_release(b.cut())
    rows = [check(name, 'ptt-timeout', outcome(release['dropped'] and release['quiet_seconds'] >= 20),
                  f'Both stations dropped the dead link by themselves; the last keying ended {release["last_keyed_seconds"]:.0f} s after the path died.'
                  if release['dropped'] else f'A station still held the dead link after {RELEASE_SECONDS} s.', release=release)]
    b.restore()
    if not release['dropped']:
        rows.append(check(name, 'relisten', 'fail', 'No second call was tried because the link never dropped.'))
        return rows
    store = InboxStore()
    store.mids = {m.mid for m in receiver.session.inbox}
    if partial:
        store.partials = {mid: partial}
    second = b.apps('A', dict(B=store))
    if name == 'cut-ack':
        second['B'].expect = {}
    again = s.call('A', second, deadline=CALL_SECONDS*RATE)
    up = None not in again['connected_samples'].values()
    rows.append(check(name, 'relisten', outcome(up), 'The same stations took a second call with no host command between.'
                      if up else f'The second call did not connect: {again["reason"]}.', call=again))
    copies = [m for app in (receiver, second['B']) for m in app.session.inbox if m.mid == mid]
    whole = len(copies) == 1 and copies[0].attachments[0].data == b.data['A']
    offered = second['A'].session.proposals
    resumed = offered[0].offset if offered else None
    good = whole and again['reason'] == 'complete'
    if name == 'cut-ack':
        refused = bool(offered) and offered[0].status == 'duplicate'
        good = good and refused
        detail = ('The message was offered again and declined as already held; one copy, intact.' if good else
                  f'{len(copies)} copies held, second session ended with {again["reason"]}.')
    else:
        detail = (f'The message arrived once and intact, resumed from byte {resumed} of its compressed form.' if good else
                  f'{len(copies)} copies held, second session ended with {again["reason"]}.')
    rows.append(check(name, 'reconnect', outcome(good), detail, copies=len(copies), resumed_offset=resumed,
                      partial_bytes=len(partial), applications={k: a.receipt() for k, a in second.items()}))
    s.hang_up('A')
    return rows


def quiet_delay(transmit, call_sample):
    import numpy as np
    keyed = np.flatnonzero(transmit[call_sample:])
    return float(keyed[0]/RATE) if len(keyed) else None


def reported_busy(directory, since):
    last = None
    for line in (Path(directory)/'events.jsonl').read_text().splitlines():
        e = json.loads(line)
        if e.get('endpoint') != 'A' or e.get('sample', 0) > since:
            continue
        found = re.fullmatch(r'(?:EVENT \["modem_busy", \[|(?:CMD )?BUSY )(true|false|on|off|1|0)\b.*', e.get('event', ''), re.I)
        if found:
            last = found[1].lower() in ('true', 'on', '1')
    return last


def busy(b, foreign, quiet):
    s = b.session
    if quiet is None or quiet >= BUSY_SECONDS/2:
        return [check('busy', 'busy', 'not-shown', f'This station takes {quiet} s to key a call on a quiet channel, '
                      f'too close to the {BUSY_SECONDS} s hold.', quiet_seconds=quiet)]

    def play(at, count):
        return foreign[np_indices(at, count, len(foreign))]
    b.pair.overlay['A'] = play
    s.advance(s.now+5*RATE)
    before = s.bursts['A'].last_active
    apps = b.apps('A')
    held = s.now
    s.journal.flush()
    told = reported_busy(s.directory, held)
    facts = s.call('A', apps, deadline=CALL_SECONDS*RATE,
                   stop=lambda: s.bursts['A'].last_active != before or s.now >= held+BUSY_SECONDS*RATE)
    keyed = s.bursts['A'].last_active != before
    if keyed:
        waited = (s.bursts['A'].start if s.bursts['A'].start is not None else s.bursts['A'].rows[-1]['start_sample'])-held
        b.pair.overlay['A'] = None
        text = f'The modem keyed {waited/RATE:.1f} s after the call was ordered, with another signal on the channel. '
        if told:
            return [check('busy', 'busy', 'not-shown', text+'It had reported the channel busy, which leaves holding the '
                          'call to the mail program. This check drives the modem without one.', call=facts,
                          seconds=waited/RATE, reported_busy=told)]
        return [check('busy', 'busy', 'fail', text+'It had not reported the channel busy either. Check that the adapter '
                      'runs the modem\'s busy detector.', call=facts, seconds=waited/RATE, reported_busy=told)]
    if facts['reason'] != 'stopped':
        b.pair.overlay['A'] = None
        return [check('busy', 'busy', 'not-shown', f'The modem never keyed, but it gave the call up with {facts["reason"]} '
                      'before the channel cleared. A later call would need the mail program.', call=facts, reported_busy=told)]
    b.pair.overlay['A'] = None
    clear = s.now
    while s.bursts['A'].last_active == before and s.now < clear+CLEAR_SECONDS*RATE:
        s.step(clear+CLEAR_SECONDS*RATE)
    went = s.bursts['A'].last_active != before
    s.bursts['A'].flush()
    return [check('busy', 'busy', 'pass' if went else 'not-shown',
                  f'No keying for {BUSY_SECONDS} s of a busy channel; the call went out {(s.bursts["A"].rows[0]["start_sample"]-clear)/RATE:.1f} s after it cleared.'
                  if went else f'No keying on the busy channel, and none in {CLEAR_SECONDS} s after it cleared.', call=facts,
                  quiet_seconds=quiet, reported_busy=told)]


def np_indices(at, count, size):
    import numpy as np
    return np.arange(at, at+count) % size


def stopped(row, name, detail, at):
    row.update(valid=True, infrastructure='ok', checks=[*(c for c in row['checks'] if c['verdict'] == 'fail'),
               check(name, OWNER[name], 'fail', f'A station program stopped {at/RATE:.0f} s in: {detail}', error=detail)])


def scenario(plan, name, directory, foreign=None, quiet=None):
    from winlink.session import STOPPED, HarnessFault, host_trouble
    row = dict(schema='hfinterop.winlink-integration/1', scenario=name, plan_sha256=plan['plan_sha256'], valid=False,
               code_sha256=code(), infrastructure='ok', checks=[])
    b = None
    try:
        b = Bench(plan, name, directory)
        row['checks'] = mail(b) if name == 'mail' else busy(b, foreign, quiet) if name == 'busy' else interrupted(b, name)
        row['valid'] = True
    except KeyboardInterrupt:
        row.update(infrastructure='cancelled', detail='operator interruption')
    except HarnessFault as error:
        row.update(infrastructure='bench-fault', detail=str(error))
    except Exception as error:
        detail = f'{type(error).__name__}: {error}'
        if STOPPED:
            row.update(infrastructure='cancelled', detail='operator interruption')
        elif b is None or b.session.facts is None or host_trouble(error):
            row.update(infrastructure='adapter-error', detail=detail)
        elif killed := b.session.killed():
            row.update(infrastructure='bench-fault', detail=f'station {killed} was ended from outside')
        else:
            stopped(row, name, detail, b.session.now)
    finally:
        if b is not None:
            b.session.close()
        if row['valid']:
            fault = next((c['facts'].get('call', {}) for c in row['checks']
                          if c['facts'].get('call', {}).get('reason') == 'station-fault'), None)
            if fault:
                stopped(row, name, fault['detail'], b.session.now)
    if b is not None:
        row.update(b.session.receipt())
        clipped = [d for d, c in row['channels'].items() if not c['linear_valid']]
        if row['valid'] and clipped:
            row.update(valid=False, infrastructure='bench-fault', detail='the bench clipped '+' and '.join(clipped))
    if row['infrastructure'] != 'ok':
        for check in row.get('checks', ()):
            if 'delivery_diagnosis' in check['facts'].get('call', {}):
                check['facts']['call']['delivery_diagnosis'] = None
    from interop_sweep import artifact_inventory
    row['artifacts'] = artifact_inventory(Path(directory))
    return row


def code():
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def current(store, name):
    return next(((p, r) for p, r in store.attempts(name, 'integration')
                 if r and r['valid'] and r.get('code_sha256') == code()), (None, None))


def usable(store, plan, name):
    from interop_sweep import artifact_inventory
    tried = store.attempts(name, 'integration')
    path, row = current(store, name)
    if problem := store.audit(name, 'integration'):
        return None, problem
    if row is None and any(r and r['valid'] for _, r in tried):
        return None, 'the checks changed since it ran; run them again'
    if row is None:
        return None, (tried[-1][1] or {}).get('detail', 'interrupted') if tried else None
    if row['plan_sha256'] != plan['plan_sha256']:
        return None, 'the result belongs to another plan'
    if artifact_inventory(path/'evidence') != row['artifacts']:
        return None, 'evidence files changed after the run'
    return row, None


def collect(store, plan):
    checks = []
    for name in SCENARIOS:
        row, problem = usable(store, plan, name)
        if row is not None:
            checks += row['checks']
        elif problem:
            checks.append(check(name, OWNER[name], 'not-shown', f'No usable result: {problem}.'))
    return checks


def run(store, plan, *, scenarios=None, workers=1, report=print):
    from winlink.runner import alone, execute, prepare
    names = list(scenarios or SCENARIOS)
    if set(names)-set(SCENARIOS):
        raise ValueError(f'scenarios are {", ".join(SCENARIOS)}')
    with alone(store):
        prepare(store, plan, workers=min(workers, 2), report=report, calibrate=False)
        todo = [dict(trial=n, scenario=n) for n in names
                if current(store, n)[1] is None and not store.audit(n, 'integration')]
        execute(store, plan, todo, workers=workers, report=report, kind='integration')
    checks = collect(store, plan)
    for c in checks:
        report(f'{c["scenario"]}: {c["verdict"]}. {c["detail"]}')
    done = {c['scenario'] for c in checks}
    return 0 if set(names) <= done and all(c['verdict'] == 'pass' for c in checks) else 1


def main():
    from interop_kit import CAPS, lower_priority, validate_kestrel_imports
    validate_kestrel_imports()
    for cap in (*CAPS, 'NUMBA_NUM_THREADS', 'RAYON_NUM_THREADS'):
        os.environ[cap] = '1'
    lower_priority()
    from winlink.session import stoppable
    from interop_sweep import exclusive_json
    from winlink.runner import Store, transmit_audio
    control = Path(sys.argv[1])
    request = json.loads((control/'input.json').read_text())
    evidence = control/'evidence'
    evidence.mkdir()
    name, foreign, quiet, began = request['trial']['scenario'], None, None, time.monotonic()
    store = Store(control.parents[2])
    if name == 'busy':
        import numpy as np
        foreign = transmit_audio(store, request['plan'])['B']['B'][::-1].copy()*.25
        clean, row = store.selected('clean-A')
        quiet = quiet_delay(np.fromfile(clean/'evidence'/'tx-a.f64le', '<f8'), row['call']['call_sample'])
    with stoppable():
        row = scenario(request['plan'], name, evidence, foreign, quiet)
        exclusive_json(control/'result.json', row | dict(wall_seconds=time.monotonic()-began))
    store.finished(control)


if __name__ == '__main__':
    main()
