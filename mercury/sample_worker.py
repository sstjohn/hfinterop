# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Isolated candidate worker; explicit staged requests, no wall pacing."""
import json
import os
import resource
from pathlib import Path
import struct
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    from interop_kit import CAPS
    os.environ.update(dict.fromkeys((*CAPS, 'NUMBA_NUM_THREADS', 'RAYON_NUM_THREADS'), '1'))
    if os.getpriority(os.PRIO_PROCESS, 0) < 19:
        raise RuntimeError('nice 19 required')
    resource.setrlimit(resource.RLIMIT_FSIZE,(256*1024**2,256*1024**2))
    output = os.fdopen(os.dup(1), 'wb', buffering=0)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    from ardop.isolation import install_linux, audit
    install_linux(); audit()
    import numpy as np
    from mercury.sample_owner import Owner
    artifact, call, bw, *options = sys.argv[1:]
    if options not in ([],['--calibrated']):raise ValueError('unknown worker option')
    native = Owner(Path(artifact), call, int(bw),calibrated=bool(options))

    def reply(value, pcm=b''):
        data = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
        if len(data) > 1048576:
            raise ValueError('oversize reply')
        output.write(struct.pack('<I', len(data))+data+pcm)

    def exact(n):
        # A short pipe read is not end of a PCM partition.
        chunks = bytearray()
        while len(chunks) < n:
            part = sys.stdin.buffer.read(n-len(chunks))
            if not part: raise EOFError('short PCM partition')
            chunks.extend(part)
        return bytes(chunks)

    reply(dict(ready=True, candidate=True, throughput_eligible=False))
    while True:
        line = sys.stdin.buffer.readline(16385)
        if not line: break
        if len(line) > 16384: raise ValueError('oversize request')
        request = json.loads(line)
        op = request['op']
        if op == 'stage':
            count = request.get('count', 0)
            if not 0 <= count <= 480 or count % 6: raise ValueError('invalid PCM count')
            if request['stage'] != 'RX' and count: raise ValueError('PCM outside RX stage')
            bus = np.frombuffer(exact(count*8), '<f8') if request['stage']=='RX' else None
            reply(native.stage(request['sample'], request['stage'], bus))
        elif op == 'host':
            native.queue(request['kind'], bytes.fromhex(request['hex'])); reply([])
        elif op == 'offer':
            admission, events = native.offer(bytes.fromhex(request['hex']), request['sample'])
            reply(dict(admission=admission, events=events))
        elif op == 'barrier': reply(native.barrier())
        elif op == 'flow': reply(native.flow())
        elif op == 'tx':
            pcm = native.pull(request['sample'], request['count'])
            reply([], np.asarray(pcm, dtype='<f8').tobytes())
        elif op == 'quit': break
        else: raise ValueError('unknown sample-owner operation')
    output.close()
    os._exit(0)


if __name__ == '__main__': main()
