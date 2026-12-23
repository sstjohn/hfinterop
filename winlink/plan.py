# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fix cells, senders, seeds and payload hashes before the first call."""
import hashlib
import json
from pathlib import Path
import platform
import re

import interop_sweep
from interop_sweep import digest
from interop_kit import sha256
from winlink.apps import PAYLOAD_ID, attachment
from winlink.calibrate import cell_name
from winlink.standard import PATHS, RELEASE, SERIES, matrix
from winlink.stations import BURST, DEFAULT_CALL, feeding, fixed_drive

HERE = Path(__file__).resolve().parent
CLEAN_BYTES = 4096
CLEAN_DEADLINE = 600
PILOT_BASE = 5*10**6
READERS = ('checks.py', 'cli.py', 'integration.py', 'report.py', 'requirements.py')


def harness_identity():
    files = [*(p for p in sorted(HERE.glob('*.py')) if p.name not in READERS), HERE/'ionos_box/src/main.rs']
    own = {p.relative_to(HERE.parent).as_posix(): sha256(p) for p in files}
    return interop_sweep.harness_identity() | own


def b2f_identity():
    import hfmodem
    import hfmodem.winlink as winlink
    root = Path(winlink.__file__).resolve().parent
    return dict(package='hfmodem.winlink', version=hfmodem.__version__,
                files={p.name: sha256(p) for p in sorted(root.glob('*.py'))})


def channel_identity(backend):
    if backend == 'ionos':
        from winlink.ionos import identity
    else:
        from winlink.channel import identity
    return identity()


def resolve_modem(protocol, kit):
    from sweep_backends import resolve
    descriptor = resolve(protocol, kit, 'adapter-default')
    if descriptor['status'] != 'ready':
        raise ValueError(f'{kit}: {descriptor["reason"]}')
    if (descriptor.get('worker') or {}).get('clock_contract') != 'staged-sample/1':
        raise ValueError(f'{kit}: the screen needs a staged sample-clock adapter')
    flow = feeding(protocol, kit, descriptor)
    if flow['status'] != 'ready':
        raise ValueError(f'{kit}: {flow["reason"]}')
    return descriptor


def trial_rows(root_seed, path, series, *, sweep=False, only=None):
    rows, index = [], 0
    deadline, size = PATHS[path]['deadline_seconds'], PATHS[path]['payload_bytes']
    for profile, snr, count, role in matrix(path, series, sweep=sweep):
        for number in range(count):
            index += 1
            if only and f'{profile}:{snr}' not in only:
                continue
            name = f'{cell_name(profile, snr)}-{number+1:02d}'
            sender = 'AB'[number % 2]
            rows.append(dict(trial=name, profile=profile, snr_db=snr, number=number+1, role=role, sender=sender,
                             payload_bytes=size, deadline_seconds=deadline, replicate=index, noise=True,
                             payload_sha256=hashlib.sha256(attachment(root_seed, name, sender, size)).hexdigest()))
    return rows


def pilot_rows(root_seed, trials):
    rows = []
    for t in trials:
        name = 'pilot-'+cell_name(t['profile'], t['snr_db'])
        if name not in {r['trial'] for r in rows}:
            rows.append(dict(t, trial=name, number=1, role='pilot', sender='A', replicate=PILOT_BASE+len(rows),
                             payload_sha256=hashlib.sha256(attachment(root_seed, name, 'A', t['payload_bytes'])).hexdigest()))
    return rows


def clean_rows(root_seed, size=CLEAN_BYTES):
    return [dict(trial='clean-'+side, profile='WGN', snr_db=0, number=1, role='clean', sender=side,
                 payload_bytes=size, deadline_seconds=CLEAN_DEADLINE, replicate=0, noise=False,
                 trim_db=[0., 0.],
                 payload_sha256=hashlib.sha256(attachment(root_seed, 'clean-'+side, side, size)).hexdigest())
            for side in 'AB']


def build(protocol, kit, bandwidth_hz, path, *, root_seed, series='screen', backend='bench',
          sweep=False, only=None, wall_seconds=21600, keep_audio=False, call=None):
    if not re.fullmatch('[0-9a-f]{32}', root_seed):
        raise ValueError('the root seed is 32 lowercase hexadecimal digits')
    if path not in PATHS or series not in SERIES or backend not in ('bench', 'ionos'):
        raise ValueError('unknown path, series or channel')
    descriptor = resolve_modem(protocol, kit)
    if bandwidth_hz not in descriptor['bandwidths_hz']:
        raise ValueError(f'{kit} offers {descriptor["bandwidths_hz"]} Hz')
    cells = [dict(profile=p, snr_db=s, trials=n, role=r) for p, s, n, r in matrix(path, series, sweep=sweep)]
    if only:
        unknown = set(only)-{f'{c["profile"]}:{c["snr_db"]}' for c in cells}
        if unknown:
            raise ValueError(f'cells outside this path: {sorted(unknown)}')
    if call is not None:
        from ardop.contracts import BURST_CALLS
        if protocol != BURST or call not in BURST_CALLS:
            raise ValueError('only ARDOP Burst has a choice of call')
    clean = PATHS[path]['payload_bytes'] if fixed_drive(descriptor) else CLEAN_BYTES
    trials = trial_rows(root_seed, path, series, sweep=sweep, only=only)
    body = dict(schema='hfinterop.winlink-plan/1', standard=RELEASE, path=path, series=series, sweep=sweep,
                backend=backend, root_seed=root_seed,
                selection=dict(protocol=protocol, a=kit, b=kit, bandwidth_hz=bandwidth_hz),
                endpoints=[descriptor, descriptor], payload_generator=PAYLOAD_ID,
                cells=cells, only=sorted(only) if only else None,
                clean=clean_rows(root_seed, clean), controls=dict(call=call or DEFAULT_CALL) if protocol == BURST else {}, trials=trials,
                pilots=pilot_rows(root_seed, trials) if fixed_drive(descriptor) else [],
                wall_seconds=wall_seconds, keep_audio=keep_audio, channel=channel_identity(backend),
                harness_sha256=harness_identity(), b2f=b2f_identity(),
                platform=dict(system=platform.platform(), machine=platform.machine(), python=platform.python_version()))
    body = json.loads(json.dumps(body))
    return body | dict(plan_sha256=digest(body))


def verify(plan):
    body = {k: v for k, v in plan.items() if k != 'plan_sha256'}
    if digest(body) != plan.get('plan_sha256'):
        raise ValueError('the plan was changed after it was written')
    if plan['harness_sha256'] != harness_identity():
        raise ValueError('hfinterop changed since this plan was written; start a new run')
    if plan['b2f'] != json.loads(json.dumps(b2f_identity())):
        raise ValueError('the mail code (hfmodem.winlink) changed since this plan was written; start a new run')
    if plan['channel'] != json.loads(json.dumps(channel_identity(plan['backend']))):
        raise ValueError('the channel changed since this plan was written; start a new run')
    return plan
