# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded device-free IPC; only PCM connects independently isolated workers."""
import json
import os
from pathlib import Path
import struct
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def main():
    from interop_kit import CAPS, lower_priority
    os.environ.update(dict.fromkeys((*CAPS,'NUMBA_NUM_THREADS','RAYON_NUM_THREADS'),'1'))
    try:lower_priority()
    except OSError:pass
    # Preserve a private protocol descriptor; even native printf goes to logs.
    output=os.fdopen(os.dup(1),'wb',buffering=0);os.dup2(2,1);sys.stdout=sys.stderr
    from ardop.isolation import install_linux, audit
    install_linux();audit()
    import numpy as np
    kit,source,artifact,call,bw=sys.argv[1:]
    if kit=='mercury':from mercury.native import Native
    elif kit=='freedata':from freedata.native import Native
    else:raise ValueError('unknown kit')
    native=Native(Path(source),Path(artifact),call,int(bw))
    def reply(events,pcm=None):
        blob=json.dumps(events,separators=(',',':')).encode()
        if len(blob)>1048576:raise RuntimeError('event limit exceeded')
        output.write(struct.pack('<I',len(blob))+blob)
        if pcm is not None:output.write(np.asarray(pcm,dtype='<f8').tobytes())
    reply(dict(ready=True,kit=kit,clock_contract='paced-diagnostic/1',flow=native.flow()))
    while True:
        line=sys.stdin.buffer.readline(131073)
        if not line:break
        if len(line)>131072:raise ValueError('oversize request')
        req=json.loads(line);op=req['op']
        if op=='step':
            data=sys.stdin.buffer.read(3840)
            if len(data)!=3840:raise EOFError('short PCM partition')
            pcm,events=native.step(np.frombuffer(data,dtype='<f8'))
            reply(events,pcm)
        elif op=='command':native.command(bytes.fromhex(req['hex']));reply(native.poll())
        elif op=='send':reply(native.send(bytes.fromhex(req['hex']),req.get('target')))
        elif op=='native-host' and kit=='mercury':
            command=bytes.fromhex(req['hex'])
            native.lib.tnc_host_command(command)
            reply(native.poll())
        elif op=='isolation':
            import ctypes as C
            libc=C.CDLL(None,use_errno=True)
            sockets=[]
            for family in (1,2,10):
                fd=libc.socket(family,1,0);sockets.append(dict(family=family,denied=fd<0,errno=C.get_errno()))
                if fd>=0:os.close(fd)
            fd=libc.open(b'/dev/zero',0);device=dict(denied=fd<0,errno=C.get_errno())
            if fd>=0:os.close(fd)
            inherited=[]
            for p in Path('/proc/self/fd').iterdir():
                try:inherited.append(dict(fd=int(p.name),target=os.readlink(p)))
                except OSError:pass
            reply(dict(sockets=sockets,device=device,descriptors=inherited))
        elif op=='vectors' and kit=='freedata':
            from freedata.reference import vectors
            reply(vectors(native.ctx))
        elif op=='receive-vector' and kit=='freedata':
            from freedata.reference import receive_probe
            reply(receive_probe(native,req['mode_id'],silence=req['silence'],reference=req['reference']))
        elif op=='poll':reply(native.poll())
        elif op=='flow':reply(native.flow())
        elif op=='quit':break
        else:raise ValueError('unknown request')
    native.close();output.close()
    os._exit(0)  # Native background timers cannot outlive the endpoint process.

if __name__=='__main__':main()
