# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fixed native audio cadence, bounded inline host admission and causal PCM."""
import json
from pathlib import Path
import numpy as np
from single_impl.audio import Convert,COEFFICIENTS
from throughput_workload import HIGH,NativeCredit


def calibrated_burst(x):
    x=np.asarray(x,'<f8')
    # WHY: Data2G HF runs at 8 kHz; the shared channel runs at 48 kHz, so retain the shared causal FIR and its tail.
    converter=Convert();bus=converter.up(np.r_[x,np.zeros((len(COEFFICIENTS)+5)//6)])
    active=np.count_nonzero(bus)
    if not active or not np.isfinite(bus).all():raise ValueError('invalid native Data2G keydown')
    gain=.12/np.sqrt(np.dot(bus,bus)/active)
    if np.max(np.abs(bus*gain))>=1:raise ValueError('Data2G calibrated keydown clips')
    return bus*gain,float(gain)


class Owner:
    def __init__(self,native,calibrated=True,trace=None):
        self.native,self.calibrated,self.trace=native,calibrated,trace
        self.credit=NativeCredit()
        self.now=0;self.tick=0;self.stage_index=-1;self.rx=[];self.rx_count=0
        self.down,self.up=Convert(),Convert();self.tx=np.zeros(480);self.tx_pos=0;self.gain=1.;self.rows=[]
        self.native_pcm=self.native_events=None
        if trace:
            path=Path(trace.name)
            self.native_pcm=path.with_suffix('.f64le').open('wb')
            self.native_events=path.with_suffix('.jsonl').open('w')

    def log(self,line):
        if self.trace:self.trace.write(line+'\n');self.trace.flush()

    def events(self):
        rows=self.rows;self.rows=[];return rows

    def drain(self):
        rows=self.native.events();self.log('D '+str(self.now)+' -')
        if self.native_events:self.native_events.write(json.dumps(rows,separators=(',',':'))+'\n');self.native_events.flush()
        self.rows.extend(dict(sample=self.now,**r) for r in rows)

    def stage(self,stage,at,x):
        stages=('COMPLETE','TX-COMPLETE','RX','HOST','TIMERS')
        index=stages.index(stage)
        if at<self.now or at>self.tick+480:raise ValueError('nonmonotone Data2G stage')
        if at!=self.now:self.stage_index=-1
        if index!=self.stage_index+1:raise ValueError('repeated or reordered Data2G stage')
        self.now=at;self.stage_index=index
        x=np.asarray(x,'<f8')
        if not np.isfinite(x).all():raise ValueError('nonfinite Data2G RX')
        if stage=='RX':
            self.rx.extend(x);self.rx_count+=len(x)
            if self.rx_count>480:raise ValueError('Data2G RX cadence exceeded')
        elif len(x):raise ValueError('PCM outside Data2G RX stage')
        if stage=='TIMERS' and at==self.tick+480:
            if self.rx_count!=480 or self.tx_pos!=480:raise ValueError('incomplete Data2G native interval')
            heard=self.down.down(np.asarray(self.rx));self.rx=[];self.rx_count=0
            self.log('S '+str(at)+' '+heard.tobytes().hex())
            y,burst=self.native.step(heard)
            if self.native_pcm:self.native_pcm.write(y.tobytes());self.native_pcm.flush()
            if burst is not None:
                _,self.gain=calibrated_burst(burst) if self.calibrated else (None,1.)
                self.rows.append(dict(event='NATIVE-KEYDOWN',sample=at,native_samples=len(burst),gain=self.gain))
            self.tx=self.up.up(y*self.gain);self.tx_pos=0;self.tick=at
            if not np.isfinite(self.tx).all() or self.calibrated and np.max(np.abs(self.tx))>=1:
                raise ValueError('invalid Data2G TX')
            self.drain()
        elif stage=='TIMERS':self.drain()

    def command(self,command,remote,at):
        if at!=self.now or self.stage_index!=2:raise ValueError('Data2G command outside HOST boundary')
        if command not in ('CONNECT','DISCONNECT'):raise ValueError('unsupported Data2G command')
        line=f'CONNECT {"N0CALL" if remote=="N1CALL" else "N1CALL"} {remote}' if command=='CONNECT' else command
        self.log('C '+str(at)+' '+line.encode().hex())
        self.native.check(self.native.lib.d2_command(self.native.ptr,line.encode(),at));self.drain()

    def flow(self):
        state=self.credit.observe(self.native.flow())
        return state|dict(sample=self.now,next_sample=self.tick+480,
            native_free=max(0,min(HIGH-state['host_pending'],65536-state['host_pending']-state['native_arq'])))

    def offer(self,blob,at):
        if at!=self.now or self.stage_index not in (2,3):raise ValueError('Data2G offer outside HOST boundary')
        if not 0<len(blob)<=256:raise ValueError('Data2G offer size differs')
        before=self.flow()
        if len(blob)>before['native_free']:return dict(accepted=0,host_ack_sample=at,admission_sample=None)
        self.log('O '+str(at)+' '+blob.hex())
        self.native.check(self.native.lib.d2_offer(self.native.ptr,blob,len(blob)))
        if self.flow()['admitted']-before['admitted']!=len(blob):raise ValueError('Data2G admission counter differs')
        return dict(accepted=len(blob),host_ack_sample=at,admission_sample=at)

    def pull(self,count,at):
        if at!=self.now or self.stage_index!=4 or not 0<count<=480-self.tx_pos:
            raise ValueError('Data2G playback outside sample interval')
        out=self.tx[self.tx_pos:self.tx_pos+count].copy();self.tx_pos+=count;return out
