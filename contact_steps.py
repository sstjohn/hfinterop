# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""A connected-mode contact, with one transmission lost or the speed changed while data flows.

  plan   resolve pairs, fix the scenarios and seed, write RUN/plan.json
  run    run every scenario not yet run, then write RUN/result-NNN.json and RUN/summary.txt
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets
import sys

import numpy as np

import channel_access
from channel_access import Spans
from interop_channel import RATE, Channel, ChannelSpec, Script

PLAN = 'hfinterop.contact-steps-plan/1'
SCHEMA = 'hfinterop.contact-steps/1'
TIMING = dict(link_s=120, transfer_s=600, idle_s=2, idle_cap_s=60, close_s=60, after_close_s=5, wall_s=3600)
CHANNEL = dict(model='awgn/1', snr_db=30., receive_gain=.25, headroom_profile='fixed-rx-quarter/1')
DATA_BYTES = 2048
GROUP = 'contact-steps/1'
DIRECTIONS = ('A->B', 'B->A')
PHASES = ('any', 'connect', 'data', 'ack', 'close')
LOSSES = (dict(phase='connect', side='A', ordinal=1), dict(phase='connect', side='B', ordinal=1),
          dict(phase='data', side='A', ordinal=1), dict(phase='ack', side='B', ordinal=1),
          dict(phase='close', side='A', ordinal=1), dict(phase='any', side='B', ordinal=3))
SNR_STEPS = (dict(from_db=30., to_db=10.), dict(from_db=10., to_db=30.))
# Keyings recorded after a lost one, per side.
FOLLOWING = 6
FAULTS = ('adapter-error', 'station-fault')
BUFFER = re.compile(r'(?:CMD:?\s*)?BUFFER (\d+)')
# The bandwidth command each adapter forwards to its modem's host interface; {hz} is the narrowest other setting.
SPEED = {kit: 'BW{hz}' for kit in ('opennms', 'speedbird')} | {
    kit: 'ARQBW {hz}MAX' for kit in ('ardopcf', 'ardopb', 'm0lte', 'besra', 'ardop2-tnc', 'besra-burst')}
# Adapters whose host commands are a closed set without one.
CLOSED = {'kestrel': 'CONNECT, SEND, DISCONNECT and ABORT', 'signum': 'CONNECT, SEND, OVER, BREAKIN and DISCONNECT',
          'mercury': 'CONNECT, DISCONNECT and ABORT', 'freedata': 'START and DRAIN', 'ion': 'CONNECT and DISCONNECT'}
# Host lines that report a speed, bandwidth, level or mode, recorded verbatim with their times. ARDOP's TX lines
# name each frame's type, and so its mode.
REPORTS = re.compile(r'(?:CMD:?\s*)?(?:BITRATE|BW ?\d|ARQBW|CONNECTED)\b.*|(?:CMD )?STATUS .*\bBW\b.*'
                     r'|TX(?:BEGIN)? [0-9A-Fa-f]{2}\b.*|.*Bitrate \{.*|PACTOR-STATE .*|NATIVE-TX(?:-SHAPE)? .*')


def code_sha256():
    return {name: hashlib.sha256((Path(__file__).parent/name).read_bytes()).hexdigest()
            for name in ('contact_steps.py', 'channel_access.py')}


def digest(value):
    return channel_access.digest(value)


def horizon(timing):
    t = timing
    return round((t['link_s']+2*t['transfer_s']+t['idle_cap_s']+t['close_s']+t['after_close_s']+60)*RATE)


def spec(plan, direction):
    c = plan['channel']
    return ChannelSpec(model=c['model'], root_seed_hex=plan['root_seed'], realization_group=GROUP, replicate=0,
                       direction=direction, snr_db=c['snr_db'], receive_gain=c['receive_gain'],
                       headroom_profile=c['headroom_profile'], horizon_samples=horizon(plan['timing']))


class Bench:
    """Both directions of the bench channel, each transmitter through a Script that loses or fades its keyings
    before its channel. Noise is added after the Script, so a lost keying leaves the receiver noise alone."""
    def __init__(self, plan):
        self.ab, self.ba = Channel(spec(plan, 'A->B')), Channel(spec(plan, 'B->A'))
        self.scripts = dict(A=Script(), B=Script())
        self.clipped = {'A->B': 0, 'B->A': 0}

    def advance(self, a, b):
        heard_b = self.ab.process(self.scripts['A'].process(a))
        heard_a = self.ba.process(self.scripts['B'].process(b))
        for name, heard in (('A->B', heard_b), ('B->A', heard_a)):
            self.clipped[name] += int(np.count_nonzero(~np.isfinite(heard) | (abs(heard) >= 1)))
        return heard_a, heard_b

    def summary(self):
        return {name: dict(snr_db=c.spec.snr_db, samples=c.at, noise_key=c.noise_key, heard_clipped=self.clipped[name],
                           linear_valid=c.receipt()['linear_valid'] and not self.clipped[name],
                           script=self.scripts[name[0]].receipt())
                for name, c in (('A->B', self.ab), ('B->A', self.ba))}


class Contact(channel_access.Stations):
    """The stations on the sample clock, with delivered bytes kept and compared as they arrive."""
    def __init__(self, cell, bench, directory, **kw):
        self.expected = dict(A=bytearray(), B=bytearray())
        self.delivered = dict(A=[(0, 0)], B=[(0, 0)])
        self.corrupt = dict(A=None, B=None)
        super().__init__(cell, bench, directory, **kw)

    def check(self):
        for side, end in self.ends.items():
            got = bytes(end.got)
            if len(got) != self.delivered[side][-1][1]:
                self.delivered[side].append((self.now, len(got)))
            if self.corrupt[side] is None and not bytes(self.expected[side]).startswith(got):
                self.corrupt[side] = self.now
            up = end.connected_sample is not None and end.disconnected_sample is None
            if up and not self.up[side] and self.linked[side] is None:
                self.linked[side] = self.now
            if self.up[side] and not up:
                self.dropped[side] = self.now
            self.up[side] = up

    def complete(self, side):
        return bytes(self.ends[side].got) == bytes(self.expected[side])

    def offer(self, sender, blob):
        receiver = 'B' if sender == 'A' else 'A'
        self.expected[receiver].extend(blob)
        chunk = self.cell['resolved']['native_controls']['host_chunk_bytes']
        if self.clock.finished:
            self.clock.step(self.now+self.clock.quantum)
        for start in range(0, len(blob), chunk):
            piece = blob[start:start+chunk]
            self.commands.append(dict(sample=self.now, endpoint=sender, command=f'SEND ({len(piece)} bytes)'))
            self.clock.command(sender, 'SEND '+piece.hex(), self.now)
        return self.now

    def pending(self, side):
        """Bytes the station's host last reported queued, or None if it never reported any."""
        return next((int(m[1]) for e in reversed(self.status) if e['endpoint'] == side
                     and (m := BUFFER.fullmatch(e['line']))), None)

    def last_delivery(self):
        return max(at for side in 'AB' for at, _ in self.delivered[side])

    def delivered_at(self, side, sample):
        return max((n for at, n in self.delivered[side] if at <= sample), default=0)


class Loss:
    """One planned loss, armed on its side's Script when its phase begins and withdrawn if that phase ends first."""
    ARMS = dict(any='start', connect='connect', data='data-A->B', ack='data-A->B', close='close')

    def __init__(self, selector, scripts):
        self.selector, self.script = selector, scripts[selector['side']]
        self.phase, self.rule = self.ARMS[selector['phase']], None

    def begin(self, phase, at):
        if phase == self.phase:
            self.script.lose(at, self.selector['ordinal'])
            self.rule = self.script.losses[-1]

    def end(self, phase):
        if phase == self.phase and self.keying() is None and self.rule in self.script.losses:
            self.script.losses.remove(self.rule)

    def keying(self):
        return next((k for k in self.script.keyings if k['lost']), None)


def contact_cell(plan, entry):
    return dict(protocol=entry['protocol'], a=entry['kits'][0], b=entry['kits'][1], caller='A',
                bandwidth_hz=entry['bandwidth_hz'], surface='adapter-default', self_control=entry['kits'][0] == entry['kits'][1],
                channel=dict(root_seed_hex=plan['root_seed']), replicate=0,
                resolved=dict(endpoints=entry['descriptors'],
                              native_controls=dict(registered=True, compression='OFF', busy_policy='native-default',
                                                   host_chunk_bytes=256),
                              workload=dict(journal_bytes=2*1024**3),
                              deadlines=dict(wall_seconds=plan['timing']['wall_s'])))


def scenario(plan, entry, case, directory, *, make_endpoint=None, make_feeder=None, revalidate=None):
    """Connect, data A to B then B to A, close; the case's step on the way. Returns the row."""
    from interop_sweep import payload, warm_seconds
    if revalidate is None:
        from sweep_backends import revalidate
    if make_endpoint is None:
        from winlink.stations import endpoint_for as make_endpoint
    timing = plan['timing']
    seconds = lambda name: round(timing[name]*RATE)
    directory = Path(directory)
    directory.mkdir(parents=True)
    step = case['step']
    row = dict(schema=SCHEMA, plan_sha256=plan['plan_sha256'], pair=entry['pair'], id=case['id'], step=dict(step),
               outcome='ok', detail=None)
    bench = contact = None
    phases, transfers, applied, idle = [], [], {}, None
    try:
        bench = Bench(plan)
        cell = contact_cell(plan, entry)
        revalidate(cell)
        contact = s = Contact(cell, bench, directory, wall_s=timing['wall_s'], make_endpoint=make_endpoint,
                              make_feeder=make_feeder)
        losses = [Loss(step['lose'], bench.scripts)] if step['kind'] == 'lose' else []
        if step['kind'] == 'snr' and step['from_db'] != plan['channel']['snr_db']:
            for script in bench.scripts.values():
                script.fade(0, step['from_db']-plan['channel']['snr_db'])

        def begin(name):
            if s.clock.finished:
                s.clock.step(s.now+s.clock.quantum)
            phases.append(dict(phase=name, start=s.now, end=None))
            for loss in losses:
                loss.begin(name, s.now)

        def finish():
            phases[-1]['end'] = s.now
            for loss in losses:
                loss.end(phases[-1]['phase'])

        down = lambda: any(v is not None for v in s.dropped.values())
        s.advance(round(warm_seconds(entry['protocol'])*RATE))
        for loss in losses:
            loss.begin('start', s.now)
        begin('connect')
        call = s.command('A', 'CONNECT')
        linked = s.advance(call+seconds('link_s'), lambda: all(s.up.values()) or down())
        finish()
        if not linked or down():
            raise Ended('no-link', f'the stations did not link within {timing["link_s"]} s of the call')
        for generation, direction in enumerate(DIRECTIONS):
            sender, receiver = direction[0], direction[-1]
            begin(f'data-{direction}')
            offered = s.now
            transfer = dict(direction=direction, sender=sender, receiver=receiver, offered=offered, completed=None)
            transfers.append(transfer)
            s.offer(sender, payload(sender, plan['data_bytes'], generation))
            done = lambda: s.complete(receiver) or down() or s.corrupt[receiver] is not None
            deadline = offered+seconds('transfer_s')
            if direction == 'A->B' and step['kind'] in ('host', 'snr'):
                # The rate before the step is the bytes between B's first two deliveries, so it fires at the second.
                arrivals = lambda: [at for at, n in s.delivered[receiver] if at > offered and n]
                s.advance(deadline, lambda: done() or len(arrivals()) >= 2)
                transfer['deliveries_before_step'] = arrivals()[:2]
                if len(arrivals()) >= 2 and not done():
                    applied = apply_step(s, bench, plan, step)
            s.advance(deadline, done)
            if s.complete(receiver):
                transfer['completed'] = s.now
            finish()
            if s.corrupt[receiver] is not None:
                raise Ended('integrity-failure', f'station {receiver} delivered bytes that differ from those offered, '
                                                 f'by sample {s.corrupt[receiver]}')
            if down():
                side, at = min(((k, v) for k, v in s.dropped.items() if v is not None), key=lambda kv: kv[1])
                raise Ended('link-lost', f'station {side} reported the link down at sample {at}')
            if not s.complete(receiver):
                raise Ended('timeout', f'{direction} was not delivered within {timing["transfer_s"]} s')
        # The close starts once neither host has bytes queued and nothing has been delivered for idle_s, so the
        # DISCONNECT follows the data rather than racing its last acknowledgements.
        begin('idle')
        settled = lambda: (all(s.pending(side) in (None, 0) for side in 'AB')
                           and s.now-s.last_delivery() >= seconds('idle_s'))
        reached = s.advance(s.now+seconds('idle_cap_s'), lambda: settled() or down())
        finish()
        idle = dict(seconds=round((phases[-1]['end']-phases[-1]['start'])/RATE, 4), settled=reached and not down(),
                    buffers_reported={side: s.pending(side) is not None for side in 'AB'})
        if down():
            side, at = min(((k, v) for k, v in s.dropped.items() if v is not None), key=lambda kv: kv[1])
            raise Ended('link-lost', f'station {side} reported the link down at sample {at}')
        begin('close')
        closed = lambda: all(e.disconnected_sample is not None for e in s.ends.values())
        s.command('A', 'DISCONNECT')
        closed_ok = s.advance(s.now+seconds('close_s'), closed)
        finish()
        if not closed_ok:
            raise Ended('close-timeout', f'the stations did not both report the link down within {timing["close_s"]} s')
        s.advance(s.now+seconds('after_close_s'))
    except Ended as end:
        row.update(outcome=end.args[0], detail=end.args[1])
    except Exception as error:
        detail = f'{type(error).__name__}: {error}'
        if contact is None:
            row.update(outcome='adapter-error', detail=detail)
        elif str(error).startswith('FAULT'):
            row.update(outcome='refused', detail=detail)
        else:
            row.update(outcome='station-fault', detail=detail)
    finally:
        workers = contact.close() if contact is not None else {}
    row['idle_before_close'] = idle
    return json.loads(json.dumps(measure(row, plan, entry, bench, contact, phases, transfers, applied, workers),
                                 default=lambda o: o.item()))


class Ended(Exception):
    pass


def apply_step(s, bench, plan, step):
    if step['kind'] == 'snr':
        for script in bench.scripts.values():
            script.fade(s.now, step['to_db']-plan['channel']['snr_db'])
        # The fade acts on the transmitters; receivers hear it after the channel's fixed delay.
        return dict(sample=s.now, heard_sample=s.now+bench.ab.spec.first_path_delay_samples)
    if s.clock.finished:
        s.clock.step(s.now+s.clock.quantum)
    at = s.now
    for end in s.ends.values():
        for owner in (end, getattr(end, 'native', None)):
            if owner is not None:
                owner.bandwidth_commanded = True
    for side in step['sides']:
        s.command(side, step['command'])
    return dict(sample=at)


def keyings_after(spans, sample, count=FOLLOWING):
    return [span for span in sorted(spans) if span[0] >= sample][:count]


def phase_at(phases, sample):
    return next((p['phase'] for p in phases if p['start'] <= sample and (p['end'] is None or sample < p['end'])), 'idle')


def rate(contact, side, start, end):
    if end is None or end <= start:
        return None
    return round(8*(contact.delivered_at(side, end)-contact.delivered_at(side, start))/((end-start)/RATE), 3)


def measure(row, plan, entry, bench, contact, phases, transfers, applied, workers):
    now = contact.now if contact is not None else 0
    origin = next((p['start'] for p in phases if p['phase'] == 'connect'), 0)
    t = lambda sample: None if sample is None else round((sample-origin)/RATE, 4)
    span_s = lambda span: [t(span[0]), t(span[1])]
    spans = {k: v.all(now) for k, v in contact.spans.items()} if contact is not None else dict(A=[], B=[])
    status = contact.status if contact is not None else []
    step = row['step']
    out = dict(origin='call', simulated_s=round((now-origin)/RATE, 4),
               phases=[dict(phase=p['phase'], start_s=t(p['start']), end_s=t(p['end'])) for p in phases],
               keyings_s={k: [span_s(x) for x in v] for k, v in spans.items()},
               transfers=[transfer(x, plan, contact, now, t) for x in transfers],
               linked_s={k: t(v) for k, v in contact.linked.items()} if contact is not None else None,
               dropped_s={k: t(v) for k, v in contact.dropped.items()} if contact is not None else None,
               status=[dict(t_s=t(e['sample']), endpoint=e['endpoint'], kind=e['kind'], line=e['line']) for e in status],
               commands=[dict(t_s=t(c['sample']), endpoint=c['endpoint'], command=c['command']) for c in
                         (contact.commands if contact is not None else [])],
               channels=bench.summary() if bench is not None else None, workers=workers)
    idle = next((p for p in phases if p['phase'] == 'idle'), None)
    if idle is not None and row['idle_before_close'] is not None:
        inside = {k: [(max(a, idle['start']), min(b, idle['end'])) for a, b in v if b > idle['start'] and a < idle['end']]
                  for k, v in spans.items()}
        row['idle_before_close']['keyings'] = {k: dict(count=len(v), seconds=round(sum(b-a for a, b in v)/RATE, 4))
                                               for k, v in inside.items()}
    if step['kind'] == 'lose':
        out['step'] = dict(step, **lost(step, bench, spans, phases, t, row))
    elif step['kind'] in ('host', 'snr'):
        out['step'] = dict(step, **changed(step, plan, contact, transfers, applied, status, spans, t, row))
    else:
        out['step'] = dict(step, outcome='control')
    out['speed_reports'] = {k: [dict(t_s=t(e['sample']), line=e['line']) for e in status
                                if e['endpoint'] == k and REPORTS.fullmatch(e['line'])] for k in 'AB'}
    row.update(out)
    return row


def transfer(x, plan, contact, now, t):
    receiver = x['receiver']
    end = x['completed'] if x['completed'] is not None else now
    deliveries = [[t(at), n] for at, n in contact.delivered[receiver] if x['offered'] <= at <= end and n]
    return dict(direction=x['direction'], offered_s=t(x['offered']), completed_s=t(x['completed']),
                bytes=plan['data_bytes'], delivered=contact.delivered_at(receiver, end)-contact.delivered_at(receiver, x['offered']),
                byte_identical=contact.corrupt[receiver] is None, deliveries_s=deliveries,
                seconds=None if x['completed'] is None else round((x['completed']-x['offered'])/RATE, 4))


def lost(step, bench, spans, phases, t, row):
    side = step['lose']['side']
    other = 'B' if side == 'A' else 'A'
    keying = next((k for k in bench.scripts[side].keyings if k['lost']), None) if bench is not None else None
    if keying is None:
        return dict(outcome='not-reached', reason=f'station {side} sent no keying matching the selector'
                    + ('' if row['outcome'] == 'ok' else f' before the contact ended {row["outcome"]}'))
    span = next((x for x in spans[side] if x[0] == keying['start']), (keying['start'], keying['end']+1))
    end = span[1]
    following = {k: keyings_after(spans[k], end) for k in 'AB'}
    first = min((x[0] for x in following['A']+following['B']), default=None)
    resumed = next((k for k in 'AB' if following[k] and following[k][0][0] == first), None)
    before_reply = [x for x in following[side] if not following[other] or x[0] < following[other][0][0]]
    delay = bench.ab.spec.first_path_delay_samples
    return dict(outcome='lost', phase=phase_at(phases, keying['start']),
                keying=dict(start_s=t(span[0]), end_s=t(span[1]), seconds=round((span[1]-span[0])/RATE, 4),
                            start_sample=int(span[0]), end_sample=int(span[1]),
                            silent_at_receiver_samples=[int(span[0])+delay, int(span[1])+delay],
                            ordinal_from_side=1+sum(x[0] < span[0] for x in spans[side])),
                next_keyings_s={k: [[t(a), t(b)] for a, b in v] for k, v in following.items()},
                silence_s=None if first is None else round((first-end)/RATE, 4), resumed_by=resumed,
                waited_s={k: None if not following[k] else round((following[k][0][0]-end)/RATE, 4) for k in 'AB'},
                repeats_before_reply=len(before_reply),
                result=row['outcome'] if row['outcome'] != 'ok' else 'completed')


def changed(step, plan, contact, transfers, applied, status, spans, t, row):
    first = next((x for x in transfers if x['direction'] == 'A->B'), None)
    if not applied:
        if first is None:
            why = f'the contact ended {row["outcome"]} before the A->B transfer'
        elif first['completed'] is not None:
            why = 'the A->B transfer completed before the step'
        elif (count := sum(at > first['offered'] and n > 0 for at, n in contact.delivered['B'])) < 2:
            why = (f'station B delivered A->B data {("never", "once")[count]}'
                   + (f' within {plan["timing"]["transfer_s"]} s' if row['outcome'] == 'ok' else f' before the contact ended {row["outcome"]}'))
        else:
            why = f'the contact ended {row["outcome"]} before the step'
        return dict(outcome='not-reached', reason=why)
    at = applied.get('heard_sample', applied['sample'])
    end = first['completed'] if first['completed'] is not None else contact.now
    resumed = min((a for a, _ in spans['A'] if a >= applied['sample']), default=None)
    resumed = resumed if resumed is not None and resumed < end else None
    out = dict(outcome='applied', at_s=t(applied['sample']), heard_at_s=t(at) if 'heard_sample' in applied else None,
               before_window_s=[t(x) for x in first['deliveries_before_step']], after_window_s=[t(resumed), t(end)],
               bit_rate_before=rate(contact, 'B', *first['deliveries_before_step']),
               bit_rate_after=None if resumed is None else rate(contact, 'B', resumed, end),
               result=row['outcome'] if row['outcome'] != 'ok' else 'completed')
    if step['kind'] == 'host':
        out['bandwidth_changes'] = {side: [dict(t_s=t(c['at']), report=c['report']) for owner in (end, getattr(end, 'native', None))
                                           for c in getattr(owner, 'bandwidth_changes', ())]
                                    for side, end in contact.ends.items()}
        replies = [e for e in status if e['sample'] >= applied['sample'] and e['endpoint'] in step['sides']]
        refused = [e for e in replies if e['kind'] == 'refusal']
        out['host_replies'] = [dict(t_s=t(e['sample']), endpoint=e['endpoint'], kind=e['kind'], line=e['line']) for e in replies[:8]]
        if refused:
            out['outcome'] = 'refused'
    return out


# Plan.

def resolve(protocol, kits):
    from sweep_backends import resolve as backend
    from modem_report import bandwidth, host_interface
    descriptors, interfaces = [], []
    for kit in kits:
        d = backend(protocol, kit, 'adapter-default')
        if d['status'] != 'ready':
            return dict(applicable=False, reason=f'{kit}: {d["reason"]}')
        if (d.get('worker') or {}).get('clock_contract') != 'staged-sample/1':
            return dict(applicable=False, reason=f'{kit}: its adapter does not run on the staged sample clock')
        descriptors.append(d)
        interfaces.append(host_interface(kit))
    common = sorted(set(descriptors[0]['bandwidths_hz']) & set(descriptors[1]['bandwidths_hz']))
    if not common:
        return dict(applicable=False, reason='the kits share no bandwidth setting')
    return dict(applicable=True, reason=None, descriptors=descriptors, bandwidth_hz=bandwidth(common), bandwidths_hz=common,
                host_interfaces=[i for i, _ in interfaces], host_reasons=[r for _, r in interfaces])


def speed_command(entry):
    """The host-commanded step, or why it does not apply."""
    for kit, (interface, why) in zip(entry['kits'], zip(entry['host_interfaces'], entry['host_reasons'])):
        if kit in CLOSED:
            return None, f'{kit}: its adapter takes only {CLOSED[kit]}'
        if interface is None:
            return None, f'{kit}: {why}'
        if kit not in SPEED:
            return None, f'{kit}: its host interface has no speed or bandwidth command'
    [template] = {SPEED[kit] for kit in entry['kits']}
    others = [hz for hz in entry['bandwidths_hz'] if hz != entry['bandwidth_hz']]
    if not others:
        return None, f'the kits share only the {entry["bandwidth_hz"]} Hz setting'
    return template.format(hz=min(others)), None


def cases(entry, losses, snr_steps):
    rows = [dict(id='control', step=dict(kind='control'))]
    for selector in losses:
        rows.append(dict(id=f'lose-{selector["phase"]}-{selector["side"]}{selector["ordinal"]}',
                         step=dict(kind='lose', lose=dict(selector))))
    command, why = speed_command(entry)
    for side in 'AB':
        rows.append(dict(id=f'speed-host-{side}', step=dict(kind='host', sides=[side], command=command),
                         applicable=command is not None, reason=why))
    for s in snr_steps:
        rows.append(dict(id=f'snr-{s["from_db"]:g}-to-{s["to_db"]:g}dB', step=dict(kind='snr', **s)))
    for r in rows:
        r.setdefault('applicable', True)
        r.setdefault('reason', None)
    return rows


def selector(value):
    """FROM:ORDINAL or PHASE:FROM:ORDINAL, as --lose takes it."""
    parts = value.split(':')
    if len(parts) == 2:
        parts.insert(0, 'any')
    if len(parts) != 3 or parts[0] not in PHASES or parts[1] not in ('A', 'B') or not parts[2].isdigit() or int(parts[2]) < 1:
        raise ValueError(f'a lost keying is [PHASE:]SIDE:ORDINAL, PHASE one of {", ".join(PHASES)}, SIDE A or B, '
                         'ORDINAL from 1')
    phase, side, ordinal = parts[0], parts[1], int(parts[2])
    if phase == 'data' and side != 'A' or phase == 'ack' and side != 'B':
        raise ValueError('data keyings come from A and ACK keyings from B, in the A->B transfer')
    return dict(phase=phase, side=side, ordinal=ordinal)


def build(pairs, *, seed, losses=LOSSES, snr_steps=SNR_STEPS, timing=TIMING, channel=CHANNEL, data_bytes=DATA_BYTES,
          resolver=resolve):
    if not re.fullmatch('[0-9a-f]{32}', seed):
        raise ValueError('the root seed is 32 lowercase hexadecimal digits')
    if set(timing) != set(TIMING) or not all(type(v) in (int, float) and v > 0 for v in timing.values()):
        raise ValueError(f'timing needs positive {", ".join(TIMING)}')
    if len({json.dumps(x, sort_keys=True) for x in losses}) != len(losses):
        raise ValueError('each lost keying once')
    for s in snr_steps:
        if set(s) != {'from_db', 'to_db'} or s['from_db'] == s['to_db']:
            raise ValueError('an SNR step is from_db and to_db, and they differ')
        if max(s['from_db'], s['to_db']) > channel['snr_db'] or min(s['from_db'], s['to_db']) < channel['snr_db']-60:
            raise ValueError(f'an SNR step lies within {channel["snr_db"]-60:g} to {channel["snr_db"]:g} dB, '
                             'the bench SNR, since steps fade the signal')
    entries = []
    for protocol, kits in pairs:
        entry = dict(pair=f'{protocol}:{"/".join(kits)}', protocol=protocol, kits=list(kits)) | resolver(protocol, kits)
        if entry['applicable']:
            entry['scenarios'] = cases(entry, losses, snr_steps)
        entries.append(entry)
    body = dict(schema=PLAN, root_seed=seed, code_sha256=code_sha256(), channel=dict(channel), timing=dict(timing),
                data_bytes=data_bytes, directions=list(DIRECTIONS), pairs=entries)
    body = json.loads(json.dumps(body))
    return body | dict(plan_sha256=digest(body))


def check(plan):
    if digest({k: v for k, v in plan.items() if k != 'plan_sha256'}) != plan.get('plan_sha256'):
        raise ValueError('the plan was changed after it was written')
    if plan.get('code_sha256') != code_sha256():
        raise ValueError('contact_steps.py or channel_access.py changed since this plan was written; plan again')
    return plan


# Run.

def run(root, *, only=None, report=print, **hooks):
    from interop_sweep import exclusive_json
    root = Path(root)
    plan = check(json.loads((root/'plan.json').read_text()))
    for entry in plan['pairs']:
        for case in entry.get('scenarios', []):
            if only and case['id'] not in only or not case['applicable']:
                continue
            base = root/folder(entry)/case['id']
            if channel_access.latest(base):
                continue
            attempt = base/f'{len(list(base.glob("[0-9]*"))):03d}'
            row = scenario(plan, entry, case, attempt, **hooks)
            exclusive_json(attempt/'result.json', row)
            report(f'{entry["pair"]} {case["id"]}: {row["outcome"]}, step {row["step"]["outcome"]}')
    result = collect(root, plan)
    exclusive_json(root/f'result-{len(list(root.glob("result-*.json"))):03d}.json', result)
    (root/'summary.txt').write_text(text(result))
    report(text(result).rstrip())
    rows = [r for p in result['pairs'] for r in p['scenarios']]
    return 1 if any(r['outcome'] in FAULTS for r in rows) else 0


def folder(entry):
    return entry['pair'].replace(':', '-').replace('/', '-')


def collect(root, plan):
    pairs = []
    for entry in plan['pairs']:
        out = dict(pair=entry['pair'], applicable=entry['applicable'], reason=entry['reason'], scenarios=[])
        for case in entry.get('scenarios', []):
            if not case['applicable']:
                out['scenarios'].append(dict(id=case['id'], step=dict(case['step'], outcome='not-applicable'),
                                             outcome='not-applicable', reason=case['reason']))
                continue
            row = channel_access.latest(Path(root)/folder(entry)/case['id'])
            if row is None or row['plan_sha256'] != plan['plan_sha256']:
                out['scenarios'].append(dict(id=case['id'], step=dict(case['step'], outcome='not-run'), outcome='not-run',
                                             reason='not run' if row is None else 'the result belongs to another plan'))
                continue
            out['scenarios'].append(row)
        pairs.append(out)
    counts = {}
    for p in pairs:
        for r in p['scenarios']:
            counts[r['outcome']] = counts.get(r['outcome'], 0)+1
    return dict(schema=SCHEMA, plan_sha256=plan['plan_sha256'], counts=counts, pairs=pairs)


def describe(r):
    s = r['step']
    if s['kind'] == 'lose' and s['outcome'] == 'lost':
        k = s['keying']
        return (f'lost {s["lose"]["side"]} keying at {k["start_s"]:.2f} s ({k["seconds"]:.2f} s, {s["phase"]}), '
                f'{"nothing keyed after" if s["resumed_by"] is None else f"{s["resumed_by"]} keyed {s["silence_s"]:.2f} s later"}, '
                f'{s["repeats_before_reply"]} {s["lose"]["side"]} keyings before a reply')
    if s['kind'] in ('host', 'snr') and s['outcome'] in ('applied', 'refused'):
        fmt = lambda v: 'n/a' if v is None else f'{v:.0f}'
        return f'{s["outcome"]} at {s["at_s"]:.2f} s, {fmt(s["bit_rate_before"])} to {fmt(s["bit_rate_after"])} bit/s'
    return s['outcome']


def text(result):
    lines = []
    for p in result['pairs']:
        if not p['applicable']:
            lines.append(f'{p["pair"]}: inapplicable, {p["reason"]}')
            continue
        lines.append(p['pair'])
        for r in p['scenarios']:
            if r['outcome'] in ('not-run', 'not-applicable'):
                lines.append(f'  {r["id"]}: {r["outcome"]}, {r["reason"]}')
                continue
            lines.append(f'  {r["id"]}: {r["outcome"]}; {describe(r)}' + (f'. {r["detail"]}' if r.get('detail') else ''))
    return '\n'.join(lines)+'\n'


def pair(value):
    protocol, _, kits = value.partition(':')
    kits = kits.split('/')
    if not protocol or not all(kits) or len(kits) > 2:
        raise argparse.ArgumentTypeError('use PROTOCOL:KIT or PROTOCOL:KIT_A/KIT_B, for example vara:xara/opennms')
    return protocol, (kits*2)[:2]


def snr_step(value):
    try:
        a, b = (float(x) for x in value.split(':'))
    except ValueError:
        raise argparse.ArgumentTypeError('use FROM:TO in dB, for example 30:10')
    return dict(from_db=a, to_db=b)


def main(argv=None):
    p = argparse.ArgumentParser(prog='hfinterop contact-steps', description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('plan', help='write RUN/plan.json')
    q.add_argument('--pair', type=pair, action='append', required=True, metavar='PROTOCOL:KIT[/KIT]',
                   help='prepared kits, as sweeps name them; one kit pairs it with itself; repeat for more')
    q.add_argument('--lose', type=lambda v: selector(v), action='append', metavar='[PHASE:]SIDE:ORDINAL',
                   help='a keying to lose; repeatable. Default: ' + ', '.join(
                       f'{x["phase"]}:{x["side"]}:{x["ordinal"]}' for x in LOSSES))
    q.add_argument('--snr-step', type=snr_step, action='append', metavar='FROM:TO',
                   help='an SNR step in dB; repeatable. Default: ' + ', '.join(f'{s["from_db"]:g}:{s["to_db"]:g}' for s in SNR_STEPS))
    q.add_argument('--seed', help='32 hexadecimal digits; drawn and recorded when omitted')
    q.add_argument('--out', type=Path, required=True)
    q = sub.add_parser('run', help='run the scenarios not yet run, then write the result')
    q.add_argument('run', type=Path)
    q.add_argument('--scenario', action='append', metavar='ID', help='run only this scenario; repeat for more')
    args = p.parse_args(argv)
    try:
        if args.command == 'plan':
            if args.out.exists():
                p.error('--out must be a fresh directory')
            from interop_sweep import exclusive_json
            plan = build(args.pair, seed=args.seed or secrets.token_hex(16), losses=tuple(args.lose or LOSSES),
                         snr_steps=tuple(args.snr_step or SNR_STEPS))
            args.out.mkdir(parents=True)
            exclusive_json(args.out/'plan.json', plan)
            for e in plan['pairs']:
                print(f'{e["pair"]}: ' + (', '.join(c['id'] + ('' if c['applicable'] else ' (not applicable)')
                                                    for c in e['scenarios']) if e['applicable'] else f'inapplicable, {e["reason"]}'))
            print(json.dumps(dict(run=str(args.out), root_seed=plan['root_seed'], plan_sha256=plan['plan_sha256'])))
            return 0
        return run(args.run, only=args.scenario, report=lambda line: print(line, flush=True))
    except (ValueError, RuntimeError, OSError) as error:
        print(f'contact-steps: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
