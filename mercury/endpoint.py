# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""The common sample clock and byte feeder over Mercury's isolated owner."""
from pathlib import Path
import numpy as np
from ardop.sources import environment
from interop_kit import write_receipt
from single_impl.ipc import Process
from throughput_workload import NativeCredit


def covered(shape, modes):
    return any(all(shape[k]==m['shape'][k] for k in ('mode','prefix','nav','pattern','geometry')) and
               1<=shape['frames']<=m['shape']['frames'] for m in modes)


class Endpoint:
    sample_quantum=6
    host_pipe=False

    def __init__(self, descriptor, cell, side, root, emit):
        self.descriptor,self.cell,self.side,self.emit=descriptor,cell,side,emit
        self.now=0;self.next_event=None;self.got=bytearray()
        self.connected_sample=self.disconnected_sample=self.terminal_type=None
        self.connected_report=self.negotiated_bandwidth=None
        self.first_delivery_sample=None;self.cleanup_result=None;self.cleanup_status='ok'
        self.call='N0CALL' if side=='A' else 'N1CALL'
        self.remote='N1CALL' if side=='A' else 'N0CALL'
        self.credit=NativeCredit();self.closed=False;self.sequence=0
        self.root=Path(root)/side;self.root.mkdir()
        worker=descriptor['worker']
        admissions=cell['resolved'].get('throughput_admissions')
        if admissions:self.modes=admissions[0 if side=='A' else 1]['modes']
        else:
            from mercury.qualification import validate
            self.modes=validate()[1]['admissions'][str(cell['bandwidth_hz'])]['modes']
        self.pipe=Process([descriptor['python'],'-I','-B',str(Path(__file__).with_name('sample_worker.py')),
            worker['artifact'],self.call,str(cell['bandwidth_hz']),'--calibrated'],
            self.root/'adapter.log',env=environment(self.root),cwd=self.root,timeout=60)
        self.process=self.pipe.process
        try:
            ready,_=self.pipe.read()
            if ready!=dict(ready=True,candidate=True,throughput_eligible=False):
                raise ValueError('Mercury worker greeting differs')
        except BaseException:
            self.close();raise

    def events(self, events):
        for event in events:
            if 'native_tx' in event:
                shape=event['native_tx']
                if not covered(shape,self.modes):raise ValueError(f'uncovered native TX shape: {shape}')
                self.emit(dict(event='NATIVE-TX',sample=self.now,endpoint=self.side,shape=shape))
            text=event.get('native_tnc')
            if text:
                self.emit(dict(event=text,sample=self.now,endpoint=self.side,sequence=self.sequence))
                self.sequence+=1
                if text.startswith('CONNECTED '):
                    expected=(self.call,self.remote) if self.cell['caller']==self.side else (self.remote,self.call)
                    fields=text.split()
                    if fields!=['CONNECTED',*expected,str(self.cell['bandwidth_hz'])] or self.connected_sample is not None:
                        raise ValueError('native connected calls/bandwidth differ')
                    self.connected_sample=self.now
                    self.connected_report=text;self.negotiated_bandwidth=int(fields[-1])
                if text=='DISCONNECTED':self.disconnected_sample=self.now
                if text.startswith('ABORT'):self.terminal_type='protocol-abort'
                if 'ARQTIMEOUT' in text or 'ARQ TIMEOUT' in text:self.terminal_type='arq-timeout'
            if 'data_hex' in event:
                data=bytes.fromhex(event['data_hex'])
                if data and self.first_delivery_sample is None:self.first_delivery_sample=self.now
                self.got.extend(data)
                if len(self.got)>65536:raise ValueError('unbounded native delivery')
                self.emit(dict(event='DATA:'+data.hex(),sample=self.now,endpoint=self.side))

    def stage(self, stage, at, samples=None):
        self.now=at
        x=np.asarray(samples,dtype='<f8') if samples is not None else np.empty(0,dtype='<f8')
        events,_=self.pipe.request(dict(op='stage',stage=stage,sample=at,count=len(x)),x.tobytes())
        self.events(events)

    def command(self, command, at):
        self.now=at
        if command.startswith('SEND '):
            blob=bytes.fromhex(command[5:])
            for start in range(0,len(blob),256):
                self.pipe.request(dict(op='host',kind='send',hex=blob[start:start+256].hex()))
            return
        if command=='CONNECT':command=f'CONNECT {self.call} {self.remote}'
        if command not in (f'CONNECT {self.call} {self.remote}','DISCONNECT','ABORT'):
            raise ValueError('unsupported throughput command')
        self.emit(dict(event='HOST-INPUT',sample=at,endpoint=self.side,command=command))
        self.pipe.request(dict(op='host',kind='command',hex=(command+'\r').encode().hex()))

    def barrier(self, at):
        state,_=self.pipe.request(dict(op='barrier'))
        if state['sample']!=at:raise ValueError('native barrier stamp differs')
        self.next_event=state['next_sample']
        if self.next_event is not None and (self.next_event<=at or self.next_event%6):
            raise ValueError('invalid native deadline')

    def pull_tx(self, count, at):
        _,pcm=self.pipe.request(dict(op='tx',sample=at,count=count),size=count*8)
        return np.frombuffer(pcm,'<f8').copy()

    def snapshot(self, at):
        state,_=self.pipe.request(dict(op='flow'))
        if state['sample']!=at:raise ValueError('native flow stamp differs')
        if state['encoded_storage']>self.descriptor['worker']['native_heap_bound']:
            raise ValueError('native storage bound exceeded')
        state['encoded_storage']+=self.descriptor['worker']['native_static_bytes']
        state['copy_accounting_complete']=True
        state['throughput_eligible']=True
        return self.credit.observe(state)

    def offer(self, blob, offset, at):
        self.now=at
        reply,_=self.pipe.request(dict(op='offer',sample=at,hex=blob.hex()))
        self.events(reply['events'])
        return reply['admission']

    def close(self):
        if self.closed:return self.cleanup_result
        self.closed=True;self.cleanup_result=self.pipe.close()
        self.cleanup_status='failed' if (self.cleanup_result.get('error') or
            self.cleanup_result.get('live_processes') or self.cleanup_result.get('returncode')!=0) else 'ok'
        write_receipt(self.root/'cleanup.json',self.cleanup_result)
        return self.cleanup_result
