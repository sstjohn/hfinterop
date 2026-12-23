# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pending-item bound witness; never issues a full storage admission.

Standalone mode executes unchanged worker class definitions and the qualified
library, without scheduling, isolation, IPC or process-cleanup claims. Use
--worker-process where scheduling is available to repeat through the installed
private pipe.
"""
import argparse
import ast
from enum import IntEnum
import json
from pathlib import Path
import shutil
import sys

import numpy as np

from ardop.audio import Convert
from ardop.host import Commands, Data, PENDING_LIMIT, PENDING_ITEM_CHARGE, pending_charge
from ardop.isolation import forbidden_command
from ardop.contracts import BLOCK
from ardop.limits import COMMAND_BYTES
from ardop.pep import is_pep
from ardop_admit import HERE, files
from interop_kit import sha256, write_receipt


def worker_classes():
    # Standalone mode may run where scheduling is unavailable; compile the unchanged classes only.
    path = HERE.parent/'ardop/worker.py'
    tree = ast.parse(path.read_text())
    nodes = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name in ('Stage', 'BoundaryWorker')]
    if [n.name for n in nodes] != ['Stage', 'BoundaryWorker']:
        raise ValueError('worker class layout differs')
    scope = dict(IntEnum=IntEnum, np=np, Convert=Convert, Commands=Commands, Data=Data,
                 forbidden_command=forbidden_command, PENDING_LIMIT=PENDING_LIMIT,
                 pending_charge=pending_charge, BLOCK=BLOCK, is_pep=is_pep, COMMAND_BYTES=COMMAND_BYTES)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    return scope['BoundaryWorker']


def pending_lower_bound(worker):
    # Count distinct owned containers only; shared strings and integers add zero.
    return sys.getsizeof(worker.pending) + sum(sys.getsizeof(p) for p in worker.pending)


def exercise(request, inspect=lambda: {}):
    events, sequence = [], 0

    def call(req, raw=b''):
        reply, _ = request(req, raw)
        events.extend(reply['events'])
        return reply

    for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
        call(dict(op='stage', stage=stage, at=0, n=0))
    for command in ('MYCALL N0AAA', 'PROTOCOLMODE ARQ', 'ARQBW 200FORCED', 'ARQCALL N0BBB 5'):
        call(dict(op='host', at=0, host=[dict(at=0, seq=sequence, kind='command',
                                           hex=(command+'\r').encode().hex())]))
        sequence += 1
    call(dict(op='stage', stage='TIMERS', at=0))
    start = call(dict(op='sync', at=0))
    if not start['next_boundary'] or start['next_boundary'] <= 4 or 'TX 35' not in events:
        raise ValueError('normal native connection request did not enter its wait')
    call(dict(op='pull', n=4))
    for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
        call(dict(op='stage', stage=stage, at=4, n=4 if stage == 'RX' else 0),
             bytes(32) if stage == 'RX' else b'')
    checkpoints = []
    capacity = PENDING_LIMIT // PENDING_ITEM_CHARGE
    for count in range(1, capacity + 2):
        try:
            reply = call(dict(op='host', at=4, host=[dict(at=4, seq=sequence, kind='data', hex='0000')]))
        except RuntimeError as exc:
            if str(exc) != 'pending native host admission exceeds bound':
                raise
            if count != capacity + 1:
                raise ValueError('pending limit rejected before its derived item bound') from exc
            return dict(pending_bound_observed=True, rejected_offer=count,
                        pending_item_charge=PENDING_ITEM_CHARGE, pending_limit=PENDING_LIMIT,
                        events=events, checkpoints=checkpoints, failed_gates=[],
                        scope='empty frames during a normal native connection wait; pending bound only')
        sequence += 1
        if reply['ack'] != dict(op='host', at=4, seq=sequence-1):
            raise ValueError('missing host acknowledgement')
        if (reply['pending_host'] != count or reply['flow']['host_memory_reserved'] != count*PENDING_ITEM_CHARGE
                or reply['flow']['host_reserved'] != 0
                or reply['flow']['admitted'] != 0 or reply['host_admissions']
                or reply['next_boundary'] != start['next_boundary']):
            raise ValueError('empty frame pending accounting differs')
        if count in (1, capacity//2, capacity):
            checkpoints.append(dict(offers=count, sample=reply['at'], pending_host=reply['pending_host'],
                                    flow=reply['flow'], next_boundary=reply['next_boundary'], **inspect()))
    raise ValueError('pending item limit was not enforced')


def run(out, *, worker_process=False):
    from ardop.sources import validate, environment
    record = validate('ardopcf')
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    worker_path = HERE.parent/'ardop/worker.py'
    bound = files(worker_path, HERE.parent/'ardop/host.py', HERE.parent/'ardop/ardopcf/bridge.c',
                  HERE.parent/'ardop/native.py', HERE.parent/'ardop/ipc.py', Path(__file__))
    for path, expected in bound.items():
        target = out/'tooling'/Path(path).relative_to(HERE.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        if sha256(target) != expected:
            raise ValueError('source changed during archival')
    cleanup = None
    if worker_process:
        from ardop.ipc import Process
        from ardop.isolation import wrap
        process = Process(wrap(record['launch'], out), out/'worker.log', env=environment(out), cwd=out)
        try:
            def request(req, raw):
                try:
                    return process.request(req, raw, size=req['n']*8 if req['op'] == 'pull' else 0)
                except EOFError:
                    log = (out/'worker.log').read_text()
                    if (process.cleanup_status != 'ok' or process.p.returncode != 1
                            or not log.rstrip().endswith('RuntimeError: pending native host admission exceeds bound')):
                        raise
                    raise RuntimeError('pending native host admission exceeds bound') from None
            result = exercise(request)

        finally:
            process.close()
            cleanup = process.cleanup_result
    else:
        from ardop.native import ArdopB
        station = ArdopB(next(iter(record['artifacts'])))
        worker = worker_classes()(station, 'ardopcf')
        result = exercise(worker.request, lambda: dict(
            owned_container_bytes_lower_bound=pending_lower_bound(worker),
            pending_limit_counted_bytes=worker.pending_bytes))
    if files(*(Path(p) for p in bound)) != bound:
        raise ValueError('source changed during probe')
    result.update(schema='hfinterop.ardop-parser-storage-probe/2', admission=False,
                  execution='installed-worker-private-pipe' if worker_process else 'standalone-unchanged-worker-classes',
                  binding=record['binding'], artifacts=record['artifacts'], tooling=bound, cleanup=cleanup,
                  storage_bound_proved=False,
                  inference='Each pending item consumes a fixed object charge plus payload/command length. '
                            'The check precedes append and reservation uses the same ledger. '
                            'This does not prove the remaining IPC or aggregate storage bounds.')
    write_receipt(out/'assessment.json', result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--worker-process', action='store_true')
    args = parser.parse_args(argv)
    result = run(args.out, worker_process=args.worker_process)
    print(json.dumps(dict(pending_bound_observed=result['pending_bound_observed'],
                          assessment=str(args.out/'assessment.json'))))
    return 0



if __name__ == '__main__':
    sys.exit(main())
