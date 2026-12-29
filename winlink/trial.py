# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""One trial: fresh stations, one call, one attachment."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RATE = 48000


def cell_for(plan, trial):
    kits = plan['selection']
    return dict(protocol=kits['protocol'], a=kits['a'], b=kits['b'], caller=trial['sender'],
                bandwidth_hz=kits['bandwidth_hz'], surface='adapter-default',
                self_control=kits['a'] == kits['b'],
                channel=dict(root_seed_hex=plan['root_seed']), replicate=trial.get('replicate', 0),
                resolved=dict(endpoints=plan['endpoints'],
                              native_controls=dict(plan.get('controls') or {}, registered=True, compression='OFF',
                                                   busy_policy='native-default', host_chunk_bytes=256),
                              workload=dict(journal_bytes=2*1024**3),
                              deadlines=dict(wall_seconds=plan['wall_seconds'])))


def horizon(deadline_seconds):
    return (deadline_seconds+200)*RATE


def apps_for(plan, trial, data):
    from winlink.apps import MailApp, mail_message
    from winlink.session import CALLS, other
    sender, receiver = trial['sender'], other(trial['sender'])
    message = mail_message(CALLS[sender], CALLS[receiver], seed=plan['root_seed'], trial=trial['trial'],
                           side=sender, data=data)
    return {sender: MailApp(sender, call=CALLS[sender], remote=CALLS[receiver], calling=True, outbox=[message]),
            receiver: MailApp(receiver, call=CALLS[receiver], remote=CALLS[sender], calling=False,
                              expect={message.mid: [hashlib.sha256(data).hexdigest()]})}


def close(session, sender):
    try:
        return session.hang_up(sender)
    except KeyboardInterrupt:
        return dict(status='interrupted', clean=False)
    except Exception as error:
        return dict(status='fault', clean=False, detail=f'{type(error).__name__}: {error}')


def run(plan, trial, directory):
    from winlink.apps import attachment
    from winlink.channel import bench
    from interop_channel import environment
    from winlink.session import HarnessFault, Session, other
    from sweep_backends import revalidate
    from interop_sweep import warm_seconds
    directory = Path(directory)
    row = dict(schema='hfinterop.winlink-trial/1', trial=trial, plan_sha256=plan['plan_sha256'],
               infrastructure='ok', valid=False, environment=environment())
    began = time.monotonic()
    sender, receiver = trial['sender'], other(trial['sender'])
    data = attachment(plan['root_seed'], trial['trial'], sender, trial['payload_bytes'])
    if hashlib.sha256(data).hexdigest() != trial['payload_sha256']:
        return row | dict(infrastructure='preflight', detail='payload generator differs from the plan')
    cell = cell_for(plan, trial)
    try:
        revalidate(cell)
    except (ValueError, RuntimeError, OSError) as error:
        return row | dict(infrastructure='preflight', detail=str(error))
    channel = bench(trial['profile'], trial['snr_db'], seed=plan['root_seed'], replicate=trial['replicate'],
                    horizon=horizon(trial['deadline_seconds']), trim_db=tuple(trial['trim_db']),
                    noise=trial['noise'], backend=plan['backend'])
    session = None
    try:
        session = Session(cell, channel, directory, keep_audio=plan['keep_audio'], wall_seconds=plan['wall_seconds'])
        session.advance(warm_seconds(cell['protocol'])*RATE)
        apps = apps_for(plan, trial, data)
        facts = session.call(sender, apps, deadline=trial['deadline_seconds']*RATE)
        row['call'] = facts
        done = facts['verified_samples'][receiver]
        up = facts['connected_samples']
        row.update(
            outcome=facts['reason'], valid=True,
            elapsed_samples=done-facts['call_sample'] if done is not None else None,
            verified_bytes=apps[receiver].verified_bytes if done is not None else 0,
            acquisition_seconds=(max(up.values())-facts['call_sample'])/RATE if None not in up.values() else None,
            completion_seconds=(done-facts['call_sample'])/RATE if done is not None else None,
            applications={s: a.receipt() for s, a in apps.items()},
            feeders={s: f.receipt() for s, f in session.feeders.items()})
        row['teardown'] = dict(status='not-tried', clean=False)
        if facts['reason'] == 'station-fault':
            row.update(detail=facts['detail'])
        else:
            row['teardown'] = close(session, sender)
    except HarnessFault as error:
        row.update(infrastructure='bench-fault', detail=str(error))
    except KeyboardInterrupt:
        if not row['valid']:
            row.update(infrastructure='cancelled', detail='operator interruption')
    except Exception as error:
        row.update(infrastructure='adapter-error', detail=f'{type(error).__name__}: {error}')
    finally:
        if session is not None:
            row['reached_seconds'] = session.now/RATE
            session.close()
    if session is not None:
        row.update(session.receipt())
        row['clipped'] = [d for d, c in row['channels'].items() if not c['linear_valid']]
    if (row['infrastructure'] != 'ok' or row.get('clipped')) and 'call' in row:
        # A bench fault, not the modems, ended or spoiled the call.
        row['call']['delivery_diagnosis'] = None
        row['stations_ended_cleanly'] = all(w['ok'] for w in row['workers'].values())
    row['wall_seconds'] = time.monotonic()-began
    from interop_sweep import artifact_inventory
    row['artifacts'] = artifact_inventory(directory)
    return row


def main():
    from interop_kit import CAPS, lower_priority, validate_kestrel_imports
    validate_kestrel_imports()
    for cap in (*CAPS, 'NUMBA_NUM_THREADS', 'RAYON_NUM_THREADS'):
        os.environ[cap] = '1'
    lower_priority()
    from winlink.session import stoppable
    from interop_sweep import exclusive_json
    control = Path(sys.argv[1])
    request = json.loads((control/'input.json').read_text())
    evidence = control/'evidence'
    evidence.mkdir()
    with stoppable():
        exclusive_json(control/'result.json', run(request['plan'], request['trial'], evidence))
    from winlink.runner import Store
    Store(control.parents[2]).finished(control)


if __name__ == '__main__':
    main()
