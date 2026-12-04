# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Absolute sample-zero workload deadline on the existing staged channel clock."""
from contextlib import ExitStack
import json
from pathlib import Path
import time
import numpy as np
from interop_channel import Duplex, ChannelSpec, spec_from_dict
from interop_sweep import RATE, canonical, artifact_inventory
from sweep_backends import revalidate
from sweep_runner import ProcessEndpoint, ArdopEndpoint, SampleClock, ProtocolEnd, base_row
from throughput_workload import Payload, PrefixCheck, Feeder, NativeCredit


class FlowCredit:
    def credit(self, state):
        if not hasattr(self, '_native_credit'):
            self._native_credit = NativeCredit()
        return self._native_credit.observe(state)


class FlowProcess(FlowCredit, ProcessEndpoint):
    def snapshot(self,at):
        self.request(f'FLOW {at}',at=at)
        lines=[e.split() for e in self.response_events if e.startswith('FLOW ')]
        if len(lines)!=1 or len(lines[0])!=7:raise ValueError('native aggregate flow observation unavailable')
        state=dict(zip(('sample','host_pending','native_arq','native_free','admitted','encoded_storage'),map(int,lines[0][1:])))
        if state['encoded_storage']>67108864:raise ValueError('native encoded storage bound')
        return self.credit(state)

    def offer(self,blob,offset,at):
        before=self.snapshot(at)['admitted']
        self.command('SEND '+blob.hex(),at)
        admitted=self.snapshot(at)['admitted']-before
        # This parser seam consumes each input inline; any delayed/ambiguous
        # transport admission is rejected rather than assigning a past stamp.
        if admitted!=len(blob):raise ValueError('native parser did not admit complete host chunk inline')
        return dict(accepted=admitted,host_ack_sample=at,admission_sample=at)


class FlowArdop(FlowCredit, ArdopEndpoint):
    def snapshot(self,at):
        self.now=at
        reply,_=self.request(dict(op='flow',at=at))
        if not reply.get('flow'):raise ValueError('native aggregate flow observation unavailable')
        if reply['flow'].get('encoded_storage',0)>67108864:raise ValueError('native encoded storage bound')
        return self.credit(reply['flow'])

    def offer(self,blob,offset,at):
        before=self.snapshot(at)
        if not self.native.process or before['native_free']<len(blob):
            return dict(accepted=0,host_ack_sample=at,admission_sample=None)
        self.command('SEND '+blob.hex(),at)
        after=self.snapshot(at)
        if self.native_record_combined():
            self.queued_offer = (at, len(blob), before['admitted'])
            return dict(accepted=0,queued=True,host_ack_sample=at,admission_sample=None)
        if after['admitted']-before['admitted']!=len(blob):raise ValueError('ambiguous native parser admission')
        return dict(accepted=len(blob),host_ack_sample=at,admission_sample=at)

    def native_record_combined(self):
        return self.cell['resolved']['endpoints'][0 if self.side == 'A' else 1]['worker'].get('native_wait', {}).get('kind') == 'combined-sample-step/1'

    def settle_offer(self, at):
        stamp, count, before = self.queued_offer
        after = self.snapshot(at)
        if stamp != at or after['admitted']-before != count:
            raise ValueError('combined native admission incomplete at sample barrier')
        self.queued_offer = None
        return dict(accepted=count, admission_sample=at)


def endpoint_class(descriptor):
    return FlowArdop if descriptor['worker']['kind']=='ardop-pipe' else FlowProcess


def observe(cell,directory,validation):
    directory=Path(directory);row=base_row(cell,validation)
    row['schema']='hfinterop.throughput-observation/2' if cell['channel']['schema']=='hfinterop.channel/2' else 'hfinterop.throughput-observation/1'
    r=cell['resolved'];w=r['workload'];deadline=r['observation_samples'];bounds=r['deadlines']
    row.update(workload=w,comparison=r['comparison'],workload_limited=False)
    if cell['capability']['status']!='ready':
        return row|dict(infrastructure_status='not-applicable',reason=cell['capability']['reason'])
    try:revalidate(cell)
    except (ValueError,RuntimeError,OSError) as exc:
        return row|dict(infrastructure_status='preflight-mismatch',reason=str(exc))
    started=time.monotonic();phase='initialization';ends={};clock=None;frozen=False;offered=None;feeder=None
    direction=r['directions'][0];sender,receiver=direction[0],direction[-1]
    checker=PrefixCheck(Payload(sender,w['payload_bytes']))
    channel=Duplex(spec_from_dict(cell['channel']),spec_from_dict(cell['reverse_channel']) if cell['reverse_channel'] else None,staged=True)
    with ExitStack() as stack:
        journal=stack.enter_context((directory/'events.jsonl').open('xb',buffering=65536))
        streams={k:stack.enter_context((directory/(k+'.f64le')).open('xb')) for k in ('tx-a','tx-b','rx-a','rx-b')}
        event_bytes=0
        def emit(e):
            nonlocal event_bytes
            blob=canonical(e)+b'\n';event_bytes+=len(blob)
            if len(blob)>1048576 or event_bytes>w['journal_bytes']:raise ValueError('reserved journal bound exceeded')
            journal.write(blob)
            if e.get('event','').startswith(('TX ','TXBEGIN ','TXFAMILY ')) and not r['comparison']['blocked_reasons']:
                side=0 if e['endpoint']=='A' else 1
                modes=r['throughput_admissions'][side]['modes']
                if not any(e['event'] in m.get('native_events',[]) for m in modes):raise ValueError('uncovered native TX mode invalidates admission')
        def check():
            if not frozen:
                for side,e in ends.items():
                    if len(e.got)>65536:raise ValueError('receive checking buffer exceeds 64 KiB')
                    if e.got:
                        if side!=receiver:raise ProtocolEnd('integrity-failure',clock.now,phase)
                        checker.accept(bytes(e.got),clock.now);e.got.clear()
                    if checker.integrity_failure:raise ProtocolEnd('integrity-failure',clock.now,phase)
                    if e.terminal_type:raise ProtocolEnd(e.terminal_type,clock.now,phase)
                    if phase!='initialization' and e.disconnected_sample is not None:
                        raise ProtocolEnd('unexpected-disconnect',clock.now,phase)
            else:
                for e in ends.values():e.got.clear()  # teardown never contributes bytes
            logs=sum(path.stat().st_size for path in directory.glob('*/*.log'))
            if logs+event_bytes>w['journal_bytes']:raise ValueError('combined journal reservation exceeded')
            if time.monotonic()-started>bounds['wall_seconds']-bounds['cleanup_seconds']:raise TimeoutError('session wall watchdog')
        def record(a,b,ha,hb,end):
            for stream,x in zip(streams.values(),(a,b,ha,hb)):stream.write(np.asarray(x,'<f8').tobytes())
        def advance(limit):
            while clock.now<limit:clock.step(limit)
        def wait(predicate,limit):
            while not predicate() and clock.now<limit:clock.step(limit)
            if not predicate():clock.finish()
            if not predicate():raise ProtocolEnd('administrative-deadline',clock.now,phase)
        try:
            for side,d in zip(('A','B'),r['endpoints']):
                ends[side]=endpoint_class(d)(d,cell,side,directory,emit);stack.callback(ends[side].close)
            clock=SampleClock(ends,channel,check=check,record=record)
            advance(min(RATE,deadline));phase='connect'
            request=clock.now;clock.command(cell['caller'],'CONNECT',request);row['connection_attempted']=True
            wait(lambda:all(e.connected_sample is not None for e in ends.values()),min(deadline,request+round(bounds['connect_seconds']*RATE)))
            connected=max(e.connected_sample for e in ends.values())
            row.update(connected=True,connected_samples={s:e.connected_sample for s,e in ends.items()},
                       connect_latency_samples=connected-request,connect_latency_unavailable_reason=None,
                       negotiated_bandwidth_hz=cell['bandwidth_hz'])
            phase='delivery-'+direction
            if clock.finished and clock.now<deadline:clock.step(min(deadline,clock.now+clock.quantum))
            offered=clock.now
            feeder=Feeder(checker.payload,ends[sender],emit,native_bound=65536)
            while clock.now<deadline:
                feeder.stage(clock.now,deadline=deadline)
                clock.finish()
                feeder.settle(clock.now)
                clock.step(min(deadline,clock.now+480))
            # RX and all native continuations exactly at T precede censoring;
            # there is no host offer at T. Freeze before DISCONNECT or cleanup.
            clock.finish();check()
            row.update(valid_protocol_observation=True,protocol_outcome='delivery' if checker.complete else 'administrative-deadline',
                       termination='delivery' if checker.complete else 'administrative-deadline',
                       terminal_sample=checker.completion_sample if checker.complete else deadline,
                       termination_stage=phase,coverage='exercised')
        except ProtocolEnd as exc:
            row.update(valid_protocol_observation=True,protocol_outcome=exc.kind,termination=exc.kind,
                       terminal_sample=exc.sample,termination_stage=exc.stage,coverage='exercised')
        except KeyboardInterrupt:
            row.update(infrastructure_status='cancelled',reason='operator interruption')
        except Exception as exc:
            row.update(infrastructure_status='ipc-watchdog' if isinstance(exc,TimeoutError) else 'adapter-error',reason=str(exc))
        finally:
            frozen=True;end=min(clock.now if clock else 0,deadline)
            if offered is not None:
                row['transfers']=[checker.metrics(offered,end,deadline,
                    feeder.first_admission if feeder else None,feeder.last_admission if feeder else None)|dict(direction=direction,generation=0)]
            row['useful_bits']=checker.correct*8
            row['workload_limited']=checker.complete
            row['feeder']=feeder.receipt() if feeder else None
            try:emit(dict(event='OBSERVATION-END',sample=end,termination=row['termination']))
            except ValueError as exc:row.update(valid_protocol_observation=False,infrastructure_status='journal-limit',reason=str(exc))
        if clock and row['infrastructure_status']=='ok':
            try:
                phase='close'
                if clock.finished:clock.step(min(r['capture_samples'],clock.now+clock.quantum))
                clock.command(cell['caller'],'DISCONNECT',clock.now)
                wait(lambda:all(e.disconnected_sample is not None for e in ends.values()),
                     min(r['capture_samples'],clock.now+round(bounds['close_seconds']*RATE)))
                row['close_status']='orderly'
            except ProtocolEnd as exc:row['close_status']=exc.kind
            except Exception as exc:row.update(close_status='infrastructure-failure',infrastructure_status='teardown-failure',reason=str(exc))
            try:
                phase='post-close'
                advance(min(r['capture_samples'],clock.now+round(w['post_close_seconds']*RATE)))
                clock.finish()
            except Exception as exc:row.update(close_status='infrastructure-failure',infrastructure_status='teardown-failure',reason=str(exc))
    # Existing endpoint owners retain exit/cleanup receipts; synthetic endpoints
    # have no process and are used only in peer-free tests.
    row['workers']={}
    from interop_ipc import worker_ok
    for side,e in ends.items():
        owner=e if hasattr(e,'process') else getattr(getattr(e,'native',None),'process',None)
        if owner is not None:
            process=owner.process if owner is e else owner.p
            worker=dict(owner.cleanup_result or {})|dict(returncode=process.returncode,cleanup_status=e.cleanup_status)
            row['workers'][side]=worker
            if not worker_ok(worker):row.update(infrastructure_status='adapter-crash',valid_protocol_observation=False)
    row['cleanup_status']='ok' if all(e.cleanup_status=='ok' for e in ends.values()) else 'failed'
    row['channels']={'A->B':channel.ab.receipt(),'B->A':channel.ba.receipt()}
    if not all(c['linear_valid'] for c in row['channels'].values()):row.update(infrastructure_status='invalid-channel',valid_protocol_observation=False)
    row.update(simulated_samples=clock.now if clock else 0,elapsed_wall_seconds=time.monotonic()-started,
               sample_counts={k:(directory/(k+'.f64le')).stat().st_size//8 for k in streams},artifacts=artifact_inventory(directory))
    return row
