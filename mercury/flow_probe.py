# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native common-feeder admission/held-queue witness; not TX qualification."""
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
from ardop.sources import environment
from interop_kit import write_receipt
from mercury.staged_build import validate_candidate
from single_impl.ipc import Process
from throughput_workload import Feeder, HIGH, Payload


def probe(directory, bandwidth):
    base, candidate = validate_candidate()
    out = Path(directory); out.mkdir(parents=True, exist_ok=False)
    events = []
    trace = hashlib.sha256()
    pipe = Process([base['python'], '-I', '-B', str(Path(__file__).with_name('sample_worker.py')),
                    candidate['artifact'], 'W9AAA', str(bandwidth)],
                   out/'worker.log', env=environment(out), cwd=out, timeout=60)
    result = None
    try:
        ready, _ = pipe.read()
        if ready != dict(ready=True, candidate=True, throughput_eligible=False):
            raise RuntimeError('candidate greeting differs')

        def request(value, pcm=b'', size=0):
            answer, audio = pipe.request(value, pcm, size)
            trace.update(json.dumps(dict(request=value, answer=answer,
                pcm_sha256=hashlib.sha256(audio).hexdigest()), sort_keys=True).encode()+b'\n')
            return answer, audio

        class Endpoint:
            def snapshot(self, at):
                state = request(dict(op='flow'))[0]
                if state['sample'] != at:
                    raise ValueError('native snapshot sample differs')
                return state

            def offer(self, blob, offset, at):
                reply = request(dict(op='offer', sample=at, hex=blob.hex()))[0]
                events.extend(reply['events'])
                return reply['admission']

        feeder = Feeder(Payload('A', 1048576), Endpoint(), events.append, native_bound=65536)
        at = 0
        held = []
        for boundary in range(12):
            for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                request(dict(op='stage', sample=at, stage=stage,
                             count=count if stage == 'RX' and boundary else 0),
                        np.zeros(count, dtype='<f8').tobytes() if stage == 'RX' and boundary else b'')
            # Boundary zero applies the ordinary initialization commands.
            if boundary:
                feeder.stage(at, deadline=48000)
            for stage in ('HOST', 'TIMERS'):
                request(dict(op='stage', sample=at, stage=stage))
            state = request(dict(op='flow'))[0]
            if request(dict(op='flow'))[0] != state:
                raise RuntimeError('flow observation changed native state')
            if boundary:
                if (state['host_pending'] != HIGH or state['admitted'] != HIGH
                        or state['bus_pending'] or state['python_reserved']
                        or state['native_arq'] or state['retired']):
                    raise RuntimeError('unconnected native queue did not retain the common high limit')
                held.append(state)
            barrier = request(dict(op='barrier'))[0]
            if boundary == 11: break
            due = barrier['next_sample']
            count = min(480, due-at if due is not None else 480)
            if count <= 0 or count % 6:
                raise RuntimeError('invalid native sample deadline')
            request(dict(op='tx', sample=at, count=count), size=count*8)
            at += count
        result = dict(schema='hfinterop.mercury-flow-probe/1', bandwidth=bandwidth,
                      candidate_binding=candidate['binding'], transcript=trace.hexdigest(),
                      held=held, feeder=feeder.receipt(), throughput_qualified=False,
                      scope='inline-native-admission-and-stopped-retirement')
        return result
    finally:
        write_receipt(out/'events.json', events)
        cleanup = pipe.close()
        write_receipt(out/'cleanup.json', cleanup)
        if cleanup.get('error') or cleanup.get('live_processes') or cleanup.get('returncode') != 0:
            raise RuntimeError('flow worker cleanup failed')
        if result is not None: write_receipt(out/'result.json', result)


if __name__ == '__main__':
    if len(sys.argv) != 2: raise SystemExit('usage: python -m mercury.flow_probe OUTPUT')
    out = Path(sys.argv[1]); out.mkdir(exist_ok=False)
    rows = []
    for bandwidth in (500, 2300, 2750):
        first = probe(out/f'{bandwidth}-first', bandwidth)
        second = probe(out/f'{bandwidth}-second', bandwidth)
        if first != second: raise RuntimeError('native flow replay differs')
        rows.append(first)
    write_receipt(out/'flow-twice.json', rows)
