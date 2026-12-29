# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded, explicitly paced PCM self-pairs; never a throughput measurement."""
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import time
import numpy as np
from interop_channel import ChannelSpec, Duplex, spec_dict
from interop_ipc import cancellation, defer_termination
from ardop.sources import environment
from single_impl.ipc import Process
from single_impl.sources import validate
from single_impl.contracts import KITS, applicability, capability, admission

CALLS={'A':'W9AAA','B':'W9BBB'}

class Endpoint:
    def __init__(self,record,label,directory,bandwidth):
        self.label=label;self.events=[];self.got=bytearray();self.connected=False;self.ever_connected=False
        self.txhash=hashlib.sha256();self.rxhash=hashlib.sha256();self.active=0;self.flows=[]
        root=directory/label;root.mkdir();env=environment(root)
        env.update(NUMBA_NUM_THREADS='1',RAYON_NUM_THREADS='1')
        self.process=Process([*record['launch'],CALLS[label],str(bandwidth)],root/'worker.log',env=env,cwd=root,timeout=30)
        try:self.ready=self.process.read()[0]
        except BaseException:self.process.close();raise
    def handle(self,events,at):
        for event in events:
            self.events.append(dict(sample=at,**event))
            line=event.get('native_tnc','')
            if line.startswith('CONNECTED '):self.connected=True;self.ever_connected=True
            if line=='DISCONNECTED':self.connected=False
            native=event.get('native_event',{})
            # Raw ARQ has transient message sessions. Local outbound NEW is
            # only submission; inbound creation and outbound INFO_SENT follow
            # native peer handshake processing, not harness delivery.
            inbound=native.get('arq-transfer-inbound',{})
            outbound=native.get('arq-transfer-outbound',{})
            if inbound.get('state')=='NEW' or outbound.get('state') in ('INFO_SENT','BURST_SENT'):
                self.ever_connected=True
            if 'data_hex' in event:self.got.extend(bytes.fromhex(event['data_hex']))
    def command(self,text,at=0):
        reply,_=self.process.request(dict(op='command',hex=text.encode().hex()));self.handle(reply,at)
    def step(self,heard,at):
        raw=np.asarray(heard,dtype='<f8').tobytes();self.rxhash.update(raw)
        reply,pcm=self.process.request(dict(op='step'),raw,3840);self.handle(reply,at)
        out=np.frombuffer(pcm,dtype='<f8').copy()
        if not np.isfinite(out).all():raise RuntimeError('nonfinite native PCM')
        self.txhash.update(pcm);self.active+=int(np.count_nonzero(out))
        return out
    def flow(self,at):
        value=self.process.request(dict(op='flow'))[0];self.flows.append(dict(sample=at,**value));return value
    def evidence(self):
        return dict(events=self.events,received_hex=self.got.hex(),ever_connected=self.ever_connected,
                    bus_tx_sha256=self.txhash.hexdigest(),bus_rx_sha256=self.rxhash.hexdigest(),
                    active_samples=self.active,flow=self.flows,cleanup=self.process.cleanup_result)


def flow_summary(kit,flows,events):
    offers=[e['host_offer'] for e in events if 'host_offer' in e]
    def total(predicate):return sum(r.get('offered_bytes',0) for r in offers if predicate(r))
    def minimum(key):
        values=[r[key] for r in flows if r.get(key) is not None]
        return min(values) if values else None
    components=('host_pending','native_inflight') if kit=='mercury' else ('command_bytes','arq_object_bytes')
    pending=[sum(r.get(k,0) or 0 for k in components) for r in flows]
    return dict(offered_bytes=total(lambda r:True),host_ack_bytes=total(lambda r:r.get('host_ack') is True),
                native_admitted_bytes=total(lambda r:r.get('native_admitted') is True),
                native_admission_unknown_bytes=total(lambda r:r.get('host_ack') is True and r.get('native_admitted') is None),
                rejected_bytes=total(lambda r:r.get('host_ack') is False or r.get('native_admitted') is False),
                observed_pending_peak_bytes=max(pending,default=None),observed_components=list(components),
                host_free_min_bytes=minimum('host_free'),host_free_min_objects=minimum('host_free_objects'),
                samples=len(flows),atomic_aggregate=False,complete_storage_bound=False,
                limitations=('Bus/bridge bytes and carousel storage are not in the observed sum.' if kit=='mercury' else
                             'Command and ARQ references may overlap; object slots are not byte credit.'))


def scenario_witnesses(scenario,endpoints):
    pressure=[];reconnected=[]
    for label,ep in endpoints.items():
        state=0
        for event in ep.events:
            offer=event.get('host_offer',{})
            if (offer.get('reason_code') in ('native-bus-full','message-session-busy')
                and (offer.get('native_admitted') is False or offer.get('host_ack') is False)):
                pressure.append(dict(endpoint=label,event=event))
            line=event.get('native_tnc','')
            if line.startswith('CONNECTED ') and state in (0,2):state+=1
            elif line=='DISCONNECTED' and state==1:state=2
        for flow in ep.flows:
            if flow.get('host_free')==0:pressure.append(dict(endpoint=label,flow=flow))
        if state==3:reconnected.append(label)
    passed=(bool(pressure) if scenario=='backpressure' else
            set(reconnected)==set(CALLS) if scenario=='idle-close-reconnect' else True)
    return dict(pressure=pressure,reconnected=reconnected,
                reason_code=None if passed else ('pressure-unobserved' if scenario=='backpressure' else 'reconnection-unobserved')) | {'pass':passed}


def run(kit,bandwidth,out,*,channel='clean',caller='A',direction='A->B',seconds=90,payload_bytes=32,
        scenario='baseline-bidi',candidate=False,peer_bandwidth=None):
    if kit in ('ion','data2g','aether'):raise ValueError(f'{kit} uses the staged common throughput runner; see {kit}.campaign')
    if kit not in KITS or bandwidth not in KITS[kit]['settings']:raise ValueError('unsupported kit/setting')
    peer_bandwidth=bandwidth if peer_bandwidth is None else peer_bandwidth
    if peer_bandwidth not in KITS[kit]['settings']:raise ValueError('unsupported peer setting')
    if caller not in CALLS or direction not in ('A->B','B->A'):raise ValueError('invalid caller/direction')
    if not 1<=seconds<=600 or not 1<=payload_bytes<=65536:raise ValueError('bounded run required')
    if kit=='freedata' and caller!=direction.split('->')[0]:raise ValueError('message-session-caller-is-sender')
    if channel not in ('identity','clean','awgn','fading'):raise ValueError('unknown channel')
    if scenario not in ('baseline-bidi','bulk','wrong-target','listen-off','directional-blackout','loss','backpressure','host-fragmentation','idle-close-reconnect','sizes-turns'):
        raise ValueError('unknown scenario')
    if kit=='freedata' and scenario in ('listen-off','host-fragmentation','idle-close-reconnect','sizes-turns'):
        raise ValueError('message-session-operation-unsupported')
    record=validate(kit,enabled=not candidate)
    out=Path(out);out.mkdir(parents=True,exist_ok=False)
    spec=ChannelSpec(model={'identity':'identity/1','clean':'awgn/1','awgn':'awgn/1','fading':'watterson-moderate/1'}[channel],
                     noise_enabled=channel in ('awgn','fading'),snr_db=30,root_seed_hex='03403403403403403403403403403403',
                     realization_group='single-implementation-smoke/1',horizon_samples=seconds*48000,
                     blackouts=((2*48000,8*48000),) if scenario in ('loss','directional-blackout') else ())
    duplex=Duplex(spec,replace(spec,blackouts=()) if scenario=='directional-blackout' else None)
    endpoints={};payload=bytes((i*73+29)%256 for i in range(payload_bytes))
    reverse='B->A' if direction=='A->B' else 'A->B'
    phases=[(direction,payload)]
    if scenario=='baseline-bidi':phases.append((reverse,payload[::-1]))
    if scenario=='sizes-turns':phases=[(direction if i%2==0 else reverse,bytes((j*73+i+29)%256 for j in range(n))) for i,n in enumerate((1,17,256,1024))]
    if scenario=='idle-close-reconnect':phases.append((reverse,payload[::-1]))
    expected={label:b''.join(data for d,data in phases if d.split('->')[1]==label) for label in CALLS}
    phase=0;sender,receiver=phases[0][0].split('->');current=phases[0][1]
    sent=0;offered_total=0;sent_once=False;error=None;start=None;late=0;max_lag=0
    offsets={'A':0,'B':0};reconnect_at=None;waiting_disconnect=False
    with cancellation(),ExitStack() as cleanup:
        try:
            for label in ('A','B'):
                with defer_termination():
                    ep=Endpoint(record,label,out,bandwidth if label=='A' else peer_bandwidth);endpoints[label]=ep;cleanup.callback(ep.process.close)
            if kit=='mercury':
                if scenario=='listen-off':endpoints['B' if caller=='A' else 'A'].command('LISTEN OFF\r')
                target='W9ZZZ' if scenario=='wrong-target' else CALLS['B' if caller=='A' else 'A']
                command=f'CONNECT {CALLS[caller]} {target}\r'
                if scenario=='host-fragmentation':
                    for part in (command[:3],command[3:11],command[11:]):endpoints[caller].command(part)
                else:endpoints[caller].command(command)
            start=time.monotonic();deadline=start+seconds
            for index in range(seconds*100):
                at=index*480
                remaining=start+index*.01-time.monotonic()
                if remaining>0:time.sleep(remaining)
                else:
                    lag=-remaining;max_lag=max(max_lag,lag)
                    if lag>.02:late+=1
                if time.monotonic()>deadline:break
                if waiting_disconnect and not any(e.connected for e in endpoints.values()):
                    waiting_disconnect=False;reconnect_at=at+10*48000
                if reconnect_at is not None and at>=reconnect_at:
                    endpoints[caller].command(f'CONNECT {CALLS[caller]} {CALLS["B" if caller=="A" else "A"]}\r',at)
                    reconnect_at=None
                ready=(all(e.connected for e in endpoints.values()) and reconnect_at is None and not waiting_disconnect) if kit=='mercury' else index>=100
                if ready and sent<len(current) and (kit=='mercury' or not sent_once):
                    # Native stream offers stay at or below 256 bytes. Whole
                    # objects retain raw ARQ semantics and never consume /1 credit.
                    attempts=64 if scenario=='backpressure' and kit=='mercury' else 1
                    for _ in range(attempts):
                        chunk=(1,31,7,256)[sent%4] if scenario=='host-fragmentation' else 256
                        blob=current[sent:sent+chunk] if kit=='mercury' else current
                        if not blob:break
                        target='W9ZZZ-0' if scenario=='wrong-target' else CALLS[receiver]+'-0'
                        endpoints[sender].flow(at)
                        reply,_=endpoints[sender].process.request(dict(op='send',hex=blob.hex(),target=target))
                        endpoints[sender].events.append(dict(sample=at,host_offer=reply))
                        endpoints[sender].flow(at)
                        if reply.get('native_admitted') or reply.get('host_ack'):
                            sent+=len(blob);offered_total+=len(blob);sent_once=True
                            if scenario=='backpressure' and kit=='freedata':
                                probe,_=endpoints[sender].process.request(dict(op='send',hex=blob.hex(),target=target))
                                endpoints[sender].events.append(dict(sample=at,host_offer=probe,pressure_probe=True))
                        else:break
                heard=duplex.receive();tx=[endpoints[label].step(rx,at) for label,rx in zip(('A','B'),heard)];duplex.transmit(*tx)
                if index%100==0:
                    for ep in endpoints.values():ep.flow(at)
                received=bytes(endpoints[receiver].got)[offsets[receiver]:]
                if received==current:
                    offsets[receiver]+=len(current);phase+=1
                    if phase==len(phases):break
                    sender,receiver=phases[phase][0].split('->');current=phases[phase][1];sent=0;sent_once=False
                    if scenario=='idle-close-reconnect':
                        endpoints[caller].command('DISCONNECT\r',at)
                        waiting_disconnect=True
        except (RuntimeError,ValueError,OSError,EOFError,TimeoutError) as exc:error=f'{type(exc).__name__}: {exc}'
    delivered=b''.join(bytes(e.got) for e in endpoints.values())
    negative=scenario in ('wrong-target','listen-off')
    cleanup_error=any(e.process.cleanup_result.get('error') or e.process.cleanup_result.get('live_processes') or e.process.cleanup_result.get('returncode')!=0 for e in endpoints.values())
    if cleanup_error and not error:error='worker-cleanup-failed'
    witnesses=scenario_witnesses(scenario,endpoints)
    if error:status='error'
    elif negative:status='pass' if not delivered and not any(e.ever_connected for e in endpoints.values()) and any(e.active for e in endpoints.values()) else 'fail'
    else:status='pass' if witnesses['pass'] and all(label in endpoints and bytes(endpoints[label].got)==value for label,value in expected.items()) else 'fail'
    result=dict(schema='hfinterop.single-self-pair/1',kit=kit,protocol=KITS[kit]['protocol'],implementation=KITS[kit]['implementation'],surface=KITS[kit]['surface'],
                bandwidth_hz=bandwidth,peer_bandwidth_hz=peer_bandwidth,negotiation='native minimum advertised/local ceiling',caller=caller,direction=direction,scenario=scenario,channel=spec_dict(spec),
                **applicability(kit,kit),clock=capability(kit),throughput=admission(kit),status=status,error=error,scenario_witnesses=witnesses,
                payload_sha256=hashlib.sha256(payload).hexdigest(),payload_bytes=sum(len(data) for _,data in phases),offered_bytes=offered_total,
                traffic=[dict(direction=d,bytes=len(data),sha256=hashlib.sha256(data).hexdigest()) for d,data in phases],
                fidelity_binding=record['binding'],candidate_diagnostic=candidate,
                pacing=dict(wall_seconds=time.monotonic()-start if start else None,late_partitions=late,max_lag_seconds=max_lag),
                endpoints={k:v.evidence() for k,v in endpoints.items()},
                host_flow_observations={k:flow_summary(kit,v.flows,v.events) for k,v in endpoints.items()})
    (out/'result.json').write_text(json.dumps(result,indent=2)+'\n')
    return result
