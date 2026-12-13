# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Common clock endpoint; message readiness is never a fabricated connection."""
from pathlib import Path
import hashlib
import numpy as np
from ardop.sources import environment
from interop_kit import write_receipt
from single_impl.ipc import Process
from throughput_workload import NativeCredit


class Endpoint:
    sample_quantum=1
    host_pipe=False
    message_sessions=True

    def __init__(self,descriptor,cell,side,root,emit):
        self.descriptor,self.cell,self.side,self.emit=descriptor,cell,side,emit
        self.now=0;self.next_event=None;self.got=bytearray();self.credit=NativeCredit()
        self.connected_sample=self.disconnected_sample=self.terminal_type=None
        self.connected_report=self.negotiated_bandwidth=self.first_delivery_sample=None
        self.cleanup_result=None;self.cleanup_status='ok';self.closed=False;self.draining=False
        self.call='N0CALL' if side=='A' else 'N1CALL';self.remote='N1CALL-0' if side=='A' else 'N0CALL-0'
        self.root=Path(root)/side;self.root.mkdir()
        worker=descriptor['worker'];base=descriptor['source_receipt']
        seed=int.from_bytes(hashlib.sha256((str(cell['channel']['root_seed_hex'])+str(cell['channel']['replicate'])+side).encode()).digest()[:4],'big')
        self.pipe=Process([base['python'],'-I','-B',str(Path(__file__).with_name('sample_worker.py')),
            base['source'],base['artifact'],self.call,str(cell['bandwidth_hz']),str(seed),'--calibrated'],
            self.root/'adapter.log',env=environment(self.root),cwd=self.root,timeout=60)
        self.process=self.pipe.process
        try:
            ready,_=self.pipe.read()
            if ready!=dict(ready=True,kit='freedata',clock_contract='staged-sample/1',candidate=True):
                raise ValueError('FreeDATA worker greeting differs')
        except BaseException:self.close();raise

    def events(self,events):
        for event in events:
            sample=event.pop('sample',self.now)
            if sample!=self.now:raise ValueError('native event sample differs')
            self.emit(dict(endpoint=self.side,sample=sample,**event))
            if event.get('event')=='MESSAGE-FAILED':self.terminal_type='protocol-abort'
            if event.get('event')=='NATIVE-TX':
                shape=event['shape'];modes=self.cell['resolved']['throughput_admissions'][0 if self.side=='A' else 1]['modes']
                if not any(m['native_mode']==shape['mode'] and shape['repeats']==m['repeats'] and
                           shape['repeat_delay']==m['repeat_delay'] and shape['payload_bytes']<=m['maximum_payload'] for m in modes):
                    raise ValueError('uncovered native FreeDATA TX shape')
            native=event.get('native_event',{})
            for direction in ('inbound','outbound'):
                state=native.get('arq-transfer-'+direction,{})
                if not state:continue
                # INFO or later proves an over-air session exchange; no CONNECT
                # acknowledgement is invented for this message API.
                if state.get('state') in ('INFO_SENT','BURST_SENT','INFO_ACK_SENT','BURST_REPLY_SENT','ENDED') and self.connected_sample is None:
                    self.connected_sample=self.now;self.connected_report=state
                if state.get('success') is False:self.terminal_type='arq-timeout'
            if 'data_hex' in event:
                data=bytes.fromhex(event['data_hex']);self.got.extend(data)
                if data and self.first_delivery_sample is None:self.first_delivery_sample=self.now
                if len(self.got)>65536:raise ValueError('native receive storage exceeded')

    def stage(self,stage,at,samples=None):
        self.now=at;x=np.asarray(samples,'<f8') if samples is not None else np.empty(0,'<f8')
        events,_=self.pipe.request(dict(op='stage',stage=stage,sample=at,count=len(x)),x.tobytes())
        self.events(events)
        # Local idleness can precede another reserved incoming message. The
        # common runner stamps final closure only once the whole pair drains.

    def command(self,command,at):
        self.now=at
        if command=='START':self.pipe.request(dict(op='control',command='START',remote=self.remote))
        elif command=='DRAIN':
            self.draining=True;self.pipe.request(dict(op='control',command='DRAIN'))
        else:raise ValueError('unsupported raw message command')
        self.emit(dict(event='HOST-INPUT',sample=at,endpoint=self.side,command=command))

    def barrier(self,at):
        state,_=self.pipe.request(dict(op='barrier'))
        if state['sample']!=at:raise ValueError('stale native barrier')
        self.next_event=state['next_sample']

    def pull_tx(self,count,at):
        _,pcm=self.pipe.request(dict(op='tx',sample=at,count=count),size=count*8)
        return np.frombuffer(pcm,'<f8').copy()

    def snapshot(self,at):
        state,_=self.pipe.request(dict(op='flow'))
        if state['sample']!=at:raise ValueError('stale native flow')
        return self.credit.observe(state)

    def offer(self,blob,offset,at):
        reply,_=self.pipe.request(dict(op='offer',sample=at,hex=blob.hex()))
        return reply

    def drain_admissions(self,at):
        rows,_=self.pipe.request(dict(op='admissions'))
        return rows

    def close(self):
        if self.closed:return self.cleanup_result
        self.closed=True;self.cleanup_result=self.pipe.close()
        self.cleanup_status='failed' if (self.cleanup_result.get('error') or self.cleanup_result.get('live_processes') or
                                        self.cleanup_result.get('returncode')!=0) else 'ok'
        write_receipt(self.root/'cleanup.json',self.cleanup_result)
        return self.cleanup_result
