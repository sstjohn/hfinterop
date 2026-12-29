# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Data2G endpoint for the common SampleClock, Feeder and PrefixCheck."""
from pathlib import Path
import numpy as np
from ardop.sources import environment
from interop_kit import write_receipt
from single_impl.ipc import Process
from throughput_workload import HIGH,NativeCredit,stated_tx,UncoveredTxShape


class Endpoint:
    sample_quantum=1
    host_pipe=False
    def __init__(self,descriptor,cell,side,root,emit):
        self.descriptor,self.cell,self.side,self.emit=descriptor,cell,side,emit
        self.now=0;self.next_event=None;self.got=bytearray();self.credit=NativeCredit()
        self.connected_sample=self.disconnected_sample=self.first_delivery_sample=None
        self.connected_report=self.terminal_type=self.negotiated_bandwidth=None
        self.cleanup_result=None;self.cleanup_status='ok';self.closed=False;self.shapes=None;self.outgoing=bytearray()
        if descriptor['worker'].get('kind')=='data2g-sample-ipc':
            from data2g.qualification import endpoint
            if endpoint()!=descriptor:raise ValueError('Data2G descriptor changed')
            self.shapes=stated_tx('data2g',cell,side)['evidence']['tx_shapes']
        self.call='N0CALL' if side=='A' else 'N1CALL';self.remote='N1CALL' if side=='A' else 'N0CALL'
        self.root=Path(root)/side;self.root.mkdir()
        self.pipe=Process([descriptor['python'],'-I','-B',str(Path(__file__).with_name('worker.py')),
            descriptor['worker']['artifact'],self.call,str(cell['bandwidth_hz']),
            *(['--calibrated'] if descriptor['worker'].get('calibrated',True) else [])],
            self.root/'adapter.log',env=environment(self.root),cwd=self.root,timeout=90)
        self.process=self.pipe.process
        try:
            ready,_=self.pipe.read()
            if ready!=dict(ready=True,kit='data2g',candidate=True,throughput_eligible=False):raise ValueError('Data2G greeting differs')
        except BaseException:self.close();raise

    def events(self,rows):
        for row in rows:
            if row['sample']!=self.now:raise ValueError('stale Data2G event')
            if row.get('event')=='NATIVE-TX-SHAPE' and self.shapes is not None:
                from data2g.tx import covered
                if not covered(row['shape'],self.shapes):raise UncoveredTxShape('Data2G',row['shape'])
            self.emit(dict(endpoint=self.side,**row))
            line=row.get('line','')
            if line.startswith('CONNECTED '):
                parts=line.split()
                if len(parts)!=4 or set(parts[1:3])!={self.call,self.remote}:raise ValueError('Data2G peer mismatch')
                self.connected_sample=self.now;self.connected_report=line;self.negotiated_bandwidth=int(parts[3])
            elif line.startswith('DISCONNECTED'):
                self.disconnected_sample=self.now
                if self.connected_sample is None or any(w in line for w in ('LINK_LOST','TIMEOUT','refused')):
                    self.terminal_type='arq-timeout'
            if 'data_hex' in row:
                data=bytes.fromhex(row['data_hex']);self.got.extend(data)
                if data and self.first_delivery_sample is None:self.first_delivery_sample=self.now
                if len(self.got)>65536:raise ValueError('Data2G receive buffer exceeded')

    def stage(self,stage,at,samples=None):
        self.now=at;x=np.asarray(samples,'<f8') if samples is not None else np.empty(0,'<f8')
        if stage=='HOST':self.feed(at)
        rows,_=self.pipe.request(dict(op='stage',stage=stage,sample=at,count=len(x)),x.tobytes());self.events(rows)

    def feed(self,at):
        # A contact cell's sent bytes enter the native queue through the offers a throughput feeder makes.
        while self.outgoing:
            accepted=self.offer(bytes(self.outgoing[:256]),0,at)['accepted']
            if not accepted:break
            del self.outgoing[:accepted]

    def command(self,command,at):
        self.now=at
        if command.startswith('SEND '):
            self.outgoing.extend(bytes.fromhex(command[5:]))
            if len(self.outgoing)>65536:raise ValueError('Data2G host send buffer exceeded')
            return
        rows,_=self.pipe.request(dict(op='control',command=command,remote=self.remote,sample=at));self.events(rows)
        self.emit(dict(event='HOST-INPUT',sample=at,endpoint=self.side,command=command))

    def barrier(self,at):
        state,_=self.pipe.request(dict(op='barrier'))
        if state['sample']!=at or state['next_sample']<=at:raise ValueError('invalid Data2G barrier')
        self.next_event=state['next_sample']

    def pull_tx(self,count,at):
        _,pcm=self.pipe.request(dict(op='tx',count=count,sample=at),size=count*8)
        return np.frombuffer(pcm,'<f8').copy()

    def snapshot(self,at):
        state,_=self.pipe.request(dict(op='flow'))
        if state['sample']!=at:raise ValueError('stale Data2G flow')
        state=self.credit.observe(state)
        state['native_free']=max(0,min(HIGH-state['host_pending'],65536-state['host_pending']-state['native_arq']))
        return state|dict(encoded_storage=2*1024**3)

    def offer(self,blob,offset,at):
        if at!=self.now:raise ValueError('stale Data2G offer')
        if not 0<len(blob)<=256:raise ValueError('Data2G offer size differs')
        if len(blob)>self.snapshot(at)['native_free']:return dict(accepted=0,host_ack_sample=at,admission_sample=None)
        return self.pipe.request(dict(op='offer',hex=blob.hex(),sample=at))[0]

    def close(self):
        if self.closed:return self.cleanup_result
        self.closed=True;self.cleanup_result=self.pipe.close()
        self.cleanup_status='failed' if (self.cleanup_result.get('error') or self.cleanup_result.get('live_processes') or
            self.cleanup_result.get('returncode')!=0) else 'ok'
        write_receipt(self.root/'cleanup.json',self.cleanup_result);return self.cleanup_result
