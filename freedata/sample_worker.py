# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Isolated staged FreeDATA IPC, with bounded native process allocation."""
import json
import os
from pathlib import Path
import resource
import struct
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


def main():
    from interop_kit import CAPS
    os.environ.update(dict.fromkeys((*CAPS,'NUMBA_NUM_THREADS','RAYON_NUM_THREADS'),'1'))
    if os.getpriority(os.PRIO_PROCESS,0)<19: os.nice(19-os.getpriority(os.PRIO_PROCESS,0))
    resource.setrlimit(resource.RLIMIT_AS,(2*1024**3,2*1024**3))
    resource.setrlimit(resource.RLIMIT_FSIZE,(256*1024**2,256*1024**2))
    threading_stack = 2*1024*1024
    import threading
    threading.stack_size(threading_stack)
    output=os.fdopen(os.dup(1),'wb',buffering=0);os.dup2(2,1);sys.stdout=sys.stderr
    from ardop.isolation import install_linux, audit
    install_linux();audit()
    import numpy as np
    from freedata.sample_owner import Owner
    source,artifact,call,bw,seed,*options=sys.argv[1:]
    if options not in ([],['--calibrated']):raise ValueError('invalid worker option')
    owner=Owner(Path(source),Path(artifact),call,int(bw),int(seed),calibrated=bool(options))
    def reply(value,pcm=None):
        raw=json.dumps(value,separators=(',',':')).encode()
        if len(raw)>1048576:raise ValueError('event limit exceeded')
        output.write(struct.pack('<I',len(raw))+raw)
        if pcm is not None:output.write(np.asarray(pcm,'<f8').tobytes())
    reply(dict(ready=True,kit='freedata',clock_contract='staged-sample/1',candidate=True))
    try:
        while True:
            line=sys.stdin.buffer.readline(131073)
            if not line:break
            if len(line)>131072:raise ValueError('request limit exceeded')
            req=json.loads(line);op=req['op']
            if op=='stage':
                count=req.get('count',0)
                if not 0<=count<=480:raise ValueError('PCM partition bound exceeded')
                raw=sys.stdin.buffer.read(count*8)
                if len(raw)!=count*8:raise EOFError('short native RX partition')
                reply(owner.stage(req['stage'],req['sample'],np.frombuffer(raw,'<f8')))
            elif op=='offer':
                if req['sample']!=owner.sample or owner.stage_index!=2:raise ValueError('offer outside HOST boundary')
                n=owner.offer(bytes.fromhex(req['hex']))
                reply(dict(accepted=0,reserved=bool(n),host_ack_sample=owner.sample,admission_sample=None))
            elif op=='control':owner.control(req['command'],req.get('remote'));reply({})
            elif op=='tx':reply({},owner.pull(req['count'],req['sample']))
            elif op=='barrier':reply(owner.barrier())
            elif op=='flow':reply(owner.flow())
            elif op=='admissions':reply(owner.drain_admissions())
            elif op=='vectors':
                from freedata.reference import vectors
                reply(vectors(owner.native.ctx))
            elif op=='demand':
                from freedata.round_demand import measure
                reply(measure(owner.native.ctx))
            elif op=='tx-fixtures':
                from freedata.tx import fixtures
                reply(fixtures(owner.native.ctx,Path(req['directory'])))
            elif op=='quit':break
            else:raise ValueError('unknown request')
    finally:owner.close();output.close()

if __name__=='__main__':main()
