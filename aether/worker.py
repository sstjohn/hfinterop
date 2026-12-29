# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Isolated candidate worker. Qualification is a separate, explicit operation."""
import ctypes as C
import json
import os
from pathlib import Path
import struct
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


class Flow(C.Structure):
    _fields_=[(k,C.c_uint64) for k in ('sample','host_pending','native_arq','admitted','state','next_sample','tx_samples')]


class Native:
    def __init__(self,artifact,call,bw,calibrated):
        self.lib=C.CDLL(str(artifact));lib=self.lib
        for name,args,result in (
            ('aether_new',[C.c_char_p,C.c_size_t,C.c_int],C.c_void_p),
            ('aether_stage',[C.c_void_p,C.c_int,C.c_uint64,C.POINTER(C.c_float),C.c_size_t],None),
            ('aether_command',[C.c_void_p,C.c_int,C.c_char_p],None),
            ('aether_offer',[C.c_void_p,C.c_char_p,C.c_size_t],C.c_size_t),
            ('aether_flow',[C.c_void_p,C.POINTER(Flow)],None),
            ('aether_pull',[C.c_void_p,C.POINTER(C.c_float),C.c_size_t],None),
            ('aether_events',[C.c_void_p,C.POINTER(C.c_ubyte),C.c_size_t],C.c_size_t),
            ('aether_free',[C.c_void_p],None)):
            f=getattr(lib,name);f.argtypes=args;f.restype=result
        self.ptr=lib.aether_new(call.encode(),bw,int(calibrated))

    def flow(self):
        f=Flow();self.lib.aether_flow(self.ptr,C.byref(f))
        return {name:getattr(f,name) for name,_ in f._fields_}

    def events(self):
        raw=(C.c_ubyte*1048576)();n=self.lib.aether_events(self.ptr,raw,len(raw))
        return json.loads(bytes(raw[:n]))


def main():
    from interop_kit import CAPS,lower_priority
    import portable
    os.environ.update(dict.fromkeys(CAPS,'1'))
    lower_priority()
    limits=portable.limit_self(memory=2*1024**3,file_size=256*1024**2)
    output=os.fdopen(os.dup(1),'wb',buffering=0);os.dup2(2,1);sys.stdout=sys.stderr
    from ardop.isolation import install_linux,audit
    install_linux();audit()
    import numpy as np
    for key in list(os.environ):
        if key.startswith('AETHER_'):del os.environ[key]
    artifact,call,bw,*options=sys.argv[1:]
    native=Native(artifact,call,int(bw),options==['--calibrated'])
    def reply(value,pcm=None):
        blob=json.dumps(value,separators=(',',':')).encode()
        if len(blob)>1048576:raise ValueError('Aether event limit')
        output.write(struct.pack('<I',len(blob))+blob)
        if pcm is not None:output.write(np.asarray(pcm,'<f8').tobytes())
    reply(dict(ready=True,kit='aether',candidate=True,throughput_eligible=False,**limits))
    try:
        while True:
            line=sys.stdin.buffer.readline(131073)
            if not line:break
            if len(line)>131072:raise ValueError('Aether request limit')
            req=json.loads(line);op=req['op']
            if op=='stage':
                count=req.get('count',0)
                if not 0<=count<=480:raise ValueError('Aether RX partition bound')
                raw=sys.stdin.buffer.read(count*8)
                if len(raw)!=count*8:raise EOFError('short Aether PCM')
                x=np.asarray(np.frombuffer(raw,'<f8'),dtype='<f4')
                if not np.isfinite(x).all():raise ValueError('nonfinite Aether RX')
                index=('COMPLETE','TX-COMPLETE','RX','HOST','TIMERS').index(req['stage'])
                native.lib.aether_stage(native.ptr,index,req['sample'],x.ctypes.data_as(C.POINTER(C.c_float)),count)
                reply(native.events())
            elif op=='flow':reply(native.flow())
            elif op=='offer':
                if req['sample']!=native.flow()['sample']:raise ValueError('stale native Aether offer')
                data=bytes.fromhex(req['hex']);n=native.lib.aether_offer(native.ptr,data,len(data))
                reply(dict(accepted=n,host_ack_sample=req['sample'],admission_sample=req['sample'] if n else None))
            elif op=='control':
                if req['command'] not in ('CONNECT','DISCONNECT'):raise ValueError('unsupported Aether control')
                native.lib.aether_command(native.ptr,0 if req['command']=='CONNECT' else 1,req.get('remote','').encode())
                reply(native.events())
            elif op=='isolation':
                from aether.isolation import probe
                reply(probe())
            elif op=='barrier':reply(native.flow())
            elif op=='tx':
                if req['sample']!=native.flow()['sample']:raise ValueError('stale native Aether TX pull')
                count=req['count']
                if not 0<count<=480:raise ValueError('Aether TX partition bound')
                x=np.zeros(count,dtype='<f4');native.lib.aether_pull(native.ptr,x.ctypes.data_as(C.POINTER(C.c_float)),count)
                reply({},x)
            else:raise ValueError('unsupported Aether request')
    finally:native.lib.aether_free(native.ptr);output.close()

if __name__=='__main__':main()
