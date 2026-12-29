# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Isolated synchronous native owner, driven only by shared sample stages."""
import ctypes as C
import json
import os
from pathlib import Path
import struct
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


class Native:
    def __init__(self,artifact,call,bandwidth):
        self.lib=C.CDLL(str(artifact));lib=self.lib
        for name,args,result in (
            ('new',[C.c_char_p,C.c_int],C.c_void_p),('free',[C.c_void_p],None),('error',[],C.c_char_p),
            ('command',[C.c_void_p,C.c_char_p,C.c_uint64],C.c_int),
            ('offer',[C.c_void_p,C.c_char_p,C.c_size_t],C.c_int),
            ('step',[C.c_void_p,C.POINTER(C.c_double),C.POINTER(C.c_double),C.c_size_t],C.c_int),
            ('flow',[C.c_void_p,C.POINTER(C.c_uint64)],C.c_int),
            ('events',[C.c_void_p,C.c_char_p,C.c_size_t],C.c_int),
            ('burst_size',[C.c_void_p],C.c_size_t),
            ('burst',[C.c_void_p,C.POINTER(C.c_double),C.c_size_t],C.c_int)):
            f=getattr(lib,'d2_'+name);f.argtypes=args;f.restype=result
        self.ptr=lib.d2_new(call.encode(),(500,1200,2300).index(bandwidth))
        if not self.ptr:raise RuntimeError(lib.d2_error().decode())

    def check(self,value):
        if value:raise RuntimeError(self.lib.d2_error().decode())

    def flow(self):
        row=(C.c_uint64*3)();self.check(self.lib.d2_flow(self.ptr,row))
        return dict(zip(('host_pending','native_arq','admitted'),row))

    def events(self):
        buf=C.create_string_buffer(131072);self.check(self.lib.d2_events(self.ptr,buf,len(buf)))
        return json.loads(buf.value)

    def step(self,x):
        import numpy as np
        x=np.ascontiguousarray(x,dtype='<f8');y=np.zeros(len(x),'<f8')
        self.check(self.lib.d2_step(self.ptr,x.ctypes.data_as(C.POINTER(C.c_double)),
            y.ctypes.data_as(C.POINTER(C.c_double)),len(x)))
        n=self.lib.d2_burst_size(self.ptr);burst=None
        if n:
            if n>8000*180:raise ValueError('native keydown bound')
            burst=np.empty(n,'<f8');self.check(self.lib.d2_burst(self.ptr,burst.ctypes.data_as(C.POINTER(C.c_double)),n))
        return y,burst


def main():
    from interop_kit import CAPS
    os.environ.update(dict.fromkeys(CAPS,'1'))
    for k in list(os.environ):
        if k.startswith('DATA2G_'):del os.environ[k]
    os.environ.update(DATA2G_COMPRESS='0',DATA2G_THREADS='1')
    import portable
    limits=portable.limit_self(memory=2*1024**3,file_size=256*1024**2)
    output=os.fdopen(os.dup(1),'wb',buffering=0);os.dup2(2,1);sys.stdout=sys.stderr
    from ardop.isolation import install_linux,audit
    install_linux();audit()
    import numpy as np
    from data2g.owner import Owner
    artifact,call,bandwidth,*options=sys.argv[1:]
    native=Native(artifact,call,int(bandwidth))
    trace=Path('native.wire').open('w')
    owner=Owner(native,calibrated=options==['--calibrated'],trace=trace)
    def reply(value,pcm=None):
        raw=json.dumps(value,separators=(',',':')).encode()
        if len(raw)>1048576:raise ValueError('Data2G reply bound')
        output.write(struct.pack('<I',len(raw))+raw)
        if pcm is not None:output.write(np.asarray(pcm,'<f8').tobytes())
    reply(dict(ready=True,kit='data2g',candidate=True,throughput_eligible=False,**limits))
    try:
        while True:
            line=sys.stdin.buffer.readline(131073)
            if not line:break
            if len(line)>131072:raise ValueError('Data2G request bound')
            req=json.loads(line);op=req['op']
            if op=='stage':
                n=req.get('count',0)
                if not 0<=n<=480:raise ValueError('Data2G partition bound')
                raw=sys.stdin.buffer.read(n*8)
                if len(raw)!=n*8:raise EOFError('short Data2G PCM')
                owner.stage(req['stage'],req['sample'],np.frombuffer(raw,'<f8'));reply(owner.events())
            elif op=='flow' or op=='barrier':reply(owner.flow())
            elif op=='offer':reply(owner.offer(bytes.fromhex(req['hex']),req['sample']))
            elif op=='control':
                owner.command(req['command'],req['remote'],req['sample']);reply(owner.events())
            elif op=='tx':reply({},owner.pull(req['count'],req['sample']))
            else:raise ValueError('unsupported Data2G operation')
    finally:
        trace.close()
        for stream in (owner.native_pcm,owner.native_events):
            if stream:stream.close()
        native.lib.d2_free(native.ptr);output.close()

if __name__=='__main__':main()
