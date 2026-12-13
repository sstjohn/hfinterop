# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Isolated candidate worker. Qualification is a separate, explicit operation."""
import ctypes as C
import json
import os
from pathlib import Path
import resource
import struct
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


class Flow(C.Structure):
    _fields_=[(k,C.c_uint64) for k in ('sample','host_pending','native_arq','admitted','state','next_sample','tx_samples')]


class Native:
    def __init__(self,artifact,call,calibrated):
        self.lib=C.CDLL(str(artifact));lib=self.lib
        for name,args,result in (
            ('ion_new',[C.c_char_p,C.c_int],C.c_void_p),
            ('ion_stage',[C.c_void_p,C.c_int,C.c_uint64,C.POINTER(C.c_float),C.c_size_t],None),
            ('ion_command',[C.c_void_p,C.c_int,C.c_char_p],None),
            ('ion_offer',[C.c_void_p,C.c_char_p,C.c_size_t],C.c_size_t),
            ('ion_flow',[C.c_void_p,C.POINTER(Flow)],None),
            ('ion_pull',[C.c_void_p,C.POINTER(C.c_float),C.c_size_t],None),
            ('ion_received',[C.c_void_p,C.POINTER(C.c_ubyte),C.c_size_t],C.c_size_t),
            ('ion_journal',[C.c_void_p,C.POINTER(C.c_ubyte),C.c_size_t],C.c_size_t),
            ('ion_shapes',[C.POINTER(C.c_ubyte),C.c_size_t],C.c_size_t),
            ('ion_free',[C.c_void_p],None)):
            f=getattr(lib,name);f.argtypes=args;f.restype=result
        self.ptr=lib.ion_new(call.encode(),int(calibrated));self.previous_state=1

    def flow(self):
        f=Flow();self.lib.ion_flow(self.ptr,C.byref(f))
        return {name:getattr(f,name) for name,_ in f._fields_}

    def events(self):
        state=self.flow();out=[]
        if state['state']!=self.previous_state:
            out.append(dict(state=state['state'],sample=state['sample']));self.previous_state=state['state']
        journal=(C.c_ubyte*65536)();n=self.lib.ion_journal(self.ptr,journal,len(journal))
        for note in bytes(journal[:n]).decode().splitlines():
            out.append(dict(event='NATIVE-JOURNAL',sample=state['sample'],note=note))
        shapes=(C.c_ubyte*65536)();n=self.lib.ion_shapes(shapes,len(shapes))
        for shape in json.loads(bytes(shapes[:n])):
            out.append(dict(event='NATIVE-TX-SHAPE',sample=state['sample'],shape=shape))
        data=(C.c_ubyte*65536)();n=self.lib.ion_received(self.ptr,data,len(data))
        if n:out.append(dict(sample=state['sample'],data_hex=bytes(data[:n]).hex()))
        return out


def main():
    from interop_kit import CAPS
    os.environ.update(dict.fromkeys(CAPS,'1'))
    if os.getpriority(os.PRIO_PROCESS,0)<19:os.nice(19-os.getpriority(os.PRIO_PROCESS,0))
    resource.setrlimit(resource.RLIMIT_AS,(2*1024**3,2*1024**3))
    resource.setrlimit(resource.RLIMIT_FSIZE,(256*1024**2,256*1024**2))
    output=os.fdopen(os.dup(1),'wb',buffering=0);os.dup2(2,1);sys.stdout=sys.stderr
    from ardop.isolation import install_linux,audit
    install_linux();audit()
    import numpy as np
    for key in list(os.environ):
        if key.startswith('ION_'):del os.environ[key]
    artifact,call,*options=sys.argv[1:]
    native=Native(artifact,call,options==['--calibrated'])
    def reply(value,pcm=None):
        blob=json.dumps(value,separators=(',',':')).encode()
        if len(blob)>1048576:raise ValueError('Ion event limit')
        output.write(struct.pack('<I',len(blob))+blob)
        if pcm is not None:output.write(np.asarray(pcm,'<f8').tobytes())
    reply(dict(ready=True,kit='ion',candidate=True,throughput_eligible=False))
    try:
        while True:
            line=sys.stdin.buffer.readline(131073)
            if not line:break
            if len(line)>131072:raise ValueError('Ion request limit')
            req=json.loads(line);op=req['op']
            if op=='stage':
                count=req.get('count',0)
                if not 0<=count<=480:raise ValueError('Ion RX partition bound')
                raw=sys.stdin.buffer.read(count*8)
                if len(raw)!=count*8:raise EOFError('short Ion PCM')
                x=np.asarray(np.frombuffer(raw,'<f8'),dtype='<f4')
                if not np.isfinite(x).all():raise ValueError('nonfinite Ion RX')
                index=('COMPLETE','TX-COMPLETE','RX','HOST','TIMERS').index(req['stage'])
                native.lib.ion_stage(native.ptr,index,req['sample'],x.ctypes.data_as(C.POINTER(C.c_float)),count)
                reply(native.events())
            elif op=='flow':reply(native.flow())
            elif op=='offer':
                if req['sample']!=native.flow()['sample']:raise ValueError('stale native Ion offer')
                data=bytes.fromhex(req['hex']);n=native.lib.ion_offer(native.ptr,data,len(data))
                reply(dict(accepted=n,host_ack_sample=req['sample'],admission_sample=req['sample'] if n else None))
            elif op=='control':
                native.lib.ion_command(native.ptr,0 if req['command']=='CONNECT' else 1,req.get('remote','').encode())
                reply(native.events())
            elif op=='barrier':reply(native.flow())
            elif op=='tx':
                if req['sample']!=native.flow()['sample']:raise ValueError('stale native Ion TX pull')
                count=req['count']
                if not 0<count<=480:raise ValueError('Ion TX partition bound')
                x=np.zeros(count,dtype='<f4');native.lib.ion_pull(native.ptr,x.ctypes.data_as(C.POINTER(C.c_float)),count)
                reply({},x)
            else:raise ValueError('unsupported Ion request')
    finally:native.lib.ion_free(native.ptr);output.close()

if __name__=='__main__':main()
