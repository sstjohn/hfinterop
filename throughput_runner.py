# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Absolute sample-zero workload deadline on the existing staged channel clock."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import stat
import time
import numpy as np
from interop_ipc import HostSuspended, clock_offset, watchdog
from interop_channel import Duplex, ChannelSpec, spec_from_dict
from interop_sweep import RATE, canonical, artifact_inventory
from sweep_backends import revalidate
from sweep_runner import ProcessEndpoint, ArdopEndpoint, SampleClock, ProtocolEnd, base_row, effective_snr, transmit_findings
from throughput_workload import Payload, PrefixCheck, Feeder, NativeCredit
from throughput_demand import facts as demand_facts, defect as demand_defect
from throughput_cpu import endpoint_owner, endpoint_receipt, endpoint_cpu_fields
from throughput_standard import received_snr


def journal_log_bytes(directory, cache=None):
    """Current sizes of the same one-directory-deep logs as Path.glob('*/*.log')."""
    if cache is None:
        cache = {}
    def entries(path, directories=False):
        try:
            st = os.stat(path)
            if not stat.S_ISDIR(st.st_mode):
                cache.pop(path, None)
                return ()
            stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
            previous = cache.get(path)
            if previous is not None and previous[0] == stamp:
                return previous[1]
            scan = os.scandir(path)
        except OSError:
            cache.pop(path, None)
            return ()
        with scan:
            paths = []
            for entry in scan:
                if directories:
                    try:
                        if not (entry.is_symlink() or entry.is_dir()):
                            continue
                    except OSError:
                        continue
                elif not entry.name.endswith('.log'):
                    continue
                paths.append(entry.path)
        if directories:
            for removed in cache.keys() - set(paths) - {path}:
                del cache[removed]
        cache[path] = stamp, tuple(paths)
        return cache[path][1]
    # Directory changes invalidate membership; sizes stay fresh at every stage.
    children = entries(os.fspath(directory), directories=True)
    total = sum(os.stat(path).st_size for child in children
                for path in entries(child))
    return total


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
    def request(self, req, samples=None, size=0):
        reply, pcm = super().request(req, samples, size)
        if getattr(self, 'reserved_offer_bytes', 0):
            remaining = self.reserved_offer_bytes - sum(r['bytes'] for r in self.reserved_admissions)
            for item in reply.get('host_admissions', []):
                if item['kind'] == 'data' and item['bytes'] and remaining:
                    count = min(item['bytes'], remaining)
                    self.reserved_admissions.append(dict(bytes=count, sample=item['at']))
                    remaining -= count
        return reply, pcm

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
        settled_before = sum(r['bytes'] for r in getattr(self, 'reserved_admissions', []))
        self.command('SEND '+blob.hex(),at)
        after=self.snapshot(at)
        if self.native_record_combined():
            previous = getattr(self, 'queued_offer', None)
            if previous is not None:
                stamp, count, admitted_before = previous
                if stamp != at or before['admitted'] != admitted_before:
                    raise ValueError('combined native batch changed before settlement')
            else:
                count, admitted_before = 0, before['admitted']
            if after['admitted'] != admitted_before:
                raise ValueError('combined native batch admitted before barrier')
            self.queued_offer = (at, count+len(blob), admitted_before)
            return dict(accepted=0,queued=True,host_ack_sample=at,admission_sample=None)
        settled = sum(r['bytes'] for r in getattr(self, 'reserved_admissions', [])) - settled_before
        admitted = after['admitted'] - before['admitted'] - settled
        if not admitted and after.get('host_reserved', 0) - before.get('host_reserved', 0) == len(blob):
            if not hasattr(self, 'reserved_admissions'):
                self.reserved_admissions = []
            self.reserved_offer_bytes = getattr(self, 'reserved_offer_bytes', 0) + len(blob)
            return dict(accepted=0, reserved=True, host_ack_sample=at, admission_sample=None)
        if admitted!=len(blob):raise ValueError('ambiguous native parser admission')
        return dict(accepted=len(blob),host_ack_sample=at,admission_sample=at)

    def drain_admissions(self, at):
        rows = getattr(self, 'reserved_admissions', [])
        self.reserved_admissions = []
        self.reserved_offer_bytes = getattr(self, 'reserved_offer_bytes', 0) - sum(r['bytes'] for r in rows)
        if self.reserved_offer_bytes < 0:
            raise ValueError('native admissions exceed reserved offers')
        return rows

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
    if descriptor['worker'].get('throughput', {}).get('endpoint') == 'signum-local/1':
        from signum.endpoint import Endpoint
        return Endpoint
    if descriptor['worker']['kind']=='data2g-sample-ipc':
        from data2g.endpoint import Endpoint
        return Endpoint
    if descriptor['worker']['kind']=='aether-sample-ipc':
        from aether.endpoint import Endpoint
        return Endpoint
    if descriptor['worker']['kind']=='ion-sample-ipc':
        from ion.endpoint import Endpoint
        return Endpoint
    if descriptor['worker']['kind']=='freedata-sample-ipc':
        from freedata.endpoint import Endpoint
        return Endpoint
    if descriptor['worker']['kind']=='mercury-sample-ipc':
        from mercury.endpoint import Endpoint
        return Endpoint
    if descriptor['worker'].get('protocol') == 'pactor':
        from shrike.endpoint import Endpoint
        return Endpoint
    return FlowArdop if descriptor['worker']['kind']=='ardop-pipe' else FlowProcess


def finish_message_drain(endpoints, states, at):
    """A raw-message pair closes only after every reservation/session retires."""
    if not all(s['sample']==at and s.get('drained',False)
               and not s['host_pending'] and not s['native_arq'] for s in states.values()):
        return False
    if any(e.terminal_type for e in endpoints.values()):return False
    for endpoint in endpoints.values():
        if endpoint.disconnected_sample is None:endpoint.disconnected_sample=at
    return True


def observe(cell,directory,validation):
    directory=Path(directory);row=base_row(cell,validation)
    row.update(endpoint_cpu_fields({}))
    row['bench_cpu_seconds']=None
    row['schema']='hfinterop.throughput-observation/2' if cell['channel']['schema']=='hfinterop.channel/2' else 'hfinterop.throughput-observation/1'
    r=cell['resolved'];w=r['workload'];deadline=r['observation_samples'];bounds=r['deadlines']
    row.update(workload=w,comparison=r['comparison'],workload_limited=False)
    from throughput_metrics import spectrum_reference
    row['spectrum']=spectrum_reference(cell)
    admissions=r.get('throughput_admissions',[])
    row['native_round_demand']=demand_facts(admissions)
    defect=demand_defect(admissions, r['endpoints'], cell['bandwidth_hz'], cell['protocol'], r['native_controls']['compression'])
    if defect and (defect[0]=='host-queue-demand-exceeded' or cell['capability']['status']=='ready'):
        return row|dict(infrastructure_status='harness-defect',reason_code=defect[0],reason=defect[1],
                        valid_protocol_observation=False)
    if cell['capability']['status']!='ready':
        return row|dict(infrastructure_status='not-applicable',reason=cell['capability']['reason'])
    try:revalidate(cell)
    except (ValueError,RuntimeError,OSError) as exc:
        return row|dict(infrastructure_status='preflight-mismatch',reason=str(exc))
    started,checked=time.monotonic(),clock_offset();phase='initialization';ends={};clock=None;frozen=False;offered=None;feeder=None;observed=None;stray=None
    direction=r['directions'][0];sender,receiver=direction[0],direction[-1]
    checker=PrefixCheck(Payload(sender,w['payload_bytes']))
    channel=Duplex(spec_from_dict(cell['channel']),spec_from_dict(cell['reverse_channel']) if cell['reverse_channel'] else None,staged=True)
    seam=None
    if 'audio_faults' in cell or 'realtime' in r or 'front_end' in cell:
        from realtime import Seam
        seam=Seam(cell)
    with ExitStack() as stack:
        journal=stack.enter_context((directory/'events.jsonl').open('xb',buffering=65536))
        streams={k:stack.enter_context((directory/(k+'.f64le')).open('xb')) for k in ('tx-a','tx-b','rx-a','rx-b')}
        event_bytes=0
        fixed_logs=None
        log_cache={}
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
            nonlocal checked,stray
            if not frozen:
                for side,e in ends.items():
                    if len(e.got)>65536:raise ValueError('receive checking buffer exceeds 64 KiB')
                    if e.got:
                        if side!=receiver:
                            stray=side
                            raise ProtocolEnd('integrity-failure',clock.now,phase)
                        checker.accept(bytes(e.got),clock.now);e.got.clear()
                    if checker.integrity_failure:raise ProtocolEnd('integrity-failure',clock.now,phase)
                    if e.terminal_type:raise ProtocolEnd(e.terminal_type,clock.now,phase)
                    if phase!='initialization' and e.disconnected_sample is not None:
                        raise ProtocolEnd('unexpected-disconnect',clock.now,phase)
            else:
                for e in ends.values():
                    e.got.clear()  # teardown never contributes bytes
                    if phase=='close' and e.terminal_type:
                        raise ProtocolEnd(e.terminal_type,clock.now,phase)
            logs=(sum(os.stat(path).st_size for path in fixed_logs)
                  if fixed_logs is not None else journal_log_bytes(directory, log_cache))
            if logs+event_bytes>w['journal_bytes']:raise ValueError('combined journal reservation exceeded')
            if time.monotonic()-started>bounds['wall_seconds']-bounds['cleanup_seconds']:
                # Divergence over the last stage only: a late check is a slow stage, and an earlier jump did not cause this overrun.
                raise watchdog('session wall watchdog',checked)
            checked=clock_offset()
        def record(a,b,ha,hb,end):
            for stream,x in zip(streams.values(),(a,b,ha,hb)):stream.write(np.asarray(x,'<f8').tobytes())
        def advance(limit):
            while clock.now<limit:clock.step(limit)
        def wait(predicate,limit):
            while not predicate() and clock.now<limit:clock.step(limit)
            if not predicate():clock.finish()
            if not predicate():raise ProtocolEnd('administrative-deadline',clock.now,phase)
        def before_host(endpoint, at):
            if feeder is not None and not frozen and endpoint is ends[sender]:
                feeder.settle(at)
                feeder.stage(at,deadline=deadline)
        def after_round(endpoint, at):
            if feeder is not None and not frozen and endpoint is ends[sender]:
                feeder.settle(at)
        try:
            for side,d in zip(('A','B'),r['endpoints']):
                ends[side]=endpoint_class(d)(d,cell,side,directory,emit);stack.callback(ends[side].close)
            if all(getattr(e, 'fixed_journal_files', False) for e in ends.values()):
                # All log writers now exist, including the enclosing worker.
                # Only membership is fixed: sizes and watchdogs stay per-stage.
                fixed_logs=tuple(str(path) for path in directory.glob('*/*.log'))
            clock=SampleClock(ends,channel,check=check,record=record,
                              before_endpoint_host=before_host,after_round=after_round,seam=seam)
            advance(min(RATE,deadline));phase='connect'
            request=clock.now
            messages=all(getattr(e,'message_sessions',False) for e in ends.values())
            if messages:
                clock.command(sender,'START',request)
                row.update(session_semantics='successive-native-raw-messages/1',connection_attempted=True,
                           connect_latency_unavailable_reason='raw message sessions have no separate connect operation')
            else:
                clock.command(cell['caller'],'CONNECT',request);row['connection_attempted']=True
                wait(lambda:all(e.connected_sample is not None for e in ends.values()),min(deadline,request+round(bounds['connect_seconds']*RATE)))
                connected=max(e.connected_sample for e in ends.values())
                row.update(connected=True,connected_samples={s:e.connected_sample for s,e in ends.items()},
                           connect_latency_samples=connected-request,connect_latency_unavailable_reason=None,
                           negotiated_bandwidth_hz=cell['bandwidth_hz'])
            phase='delivery-'+direction
            if clock.finished and clock.now<deadline:clock.step(min(deadline,clock.now+clock.quantum))
            if cell['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4') and sender != cell['caller']:
                clock.command(cell['caller'], 'OVER', clock.now)
            offered=clock.now
            feeder=Feeder(checker.payload,ends[sender],getattr(ends[sender], 'emit_flow', emit),native_bound=65536)
            while clock.now<deadline:
                clock.finish()
                clock.step(min(deadline,clock.now+480))
            # RX and all native continuations exactly at T precede censoring;
            # there is no host offer at T. Freeze before DISCONNECT or cleanup.
            clock.finish();feeder.settle(clock.now);check()
            if messages:
                row.update(connected=all(e.connected_sample is not None for e in ends.values()),
                           connected_samples={s:e.connected_sample for s,e in ends.items()})
            row.update(valid_protocol_observation=True,protocol_outcome='delivery' if checker.complete else 'administrative-deadline',
                       termination='delivery' if checker.complete else 'administrative-deadline',
                       terminal_sample=checker.completion_sample if checker.complete else deadline,
                       termination_stage=phase,coverage='exercised')
        except ProtocolEnd as exc:
            row.update(valid_protocol_observation=True,protocol_outcome=exc.kind,termination=exc.kind,
                       terminal_sample=exc.sample,termination_stage=exc.stage,coverage='exercised')
            # A terminal held to the next common boundary still ends observation at its sample.
            observed=exc.sample
        except KeyboardInterrupt as exc:
            row.update(infrastructure_status='cancelled',reason='operator interruption',
                       cleanup_status=getattr(exc,'cleanup_status','ok'))
        except Exception as exc:
            row.update(infrastructure_status='host-suspended' if isinstance(exc,HostSuspended) else 'ipc-watchdog' if isinstance(exc,TimeoutError) else 'adapter-error',reason=str(exc),
                       cleanup_status=getattr(exc,'cleanup_status','ok'))
        finally:
            frozen=True;end=min(observed if observed is not None else clock.now if clock else 0,deadline)
            # Observation admissions stay frozen throughout teardown, including
            # after an early terminal whose sample is before the feeder deadline.
            if clock:clock.before_host=clock.after_host=lambda:None
            if len(ends)==2 and all(getattr(e,'message_sessions',False) for e in ends.values()):
                row.update(connected=all(e.connected_sample is not None for e in ends.values()),
                           connected_samples={s:e.connected_sample for s,e in ends.items()})
            if cell['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4'):
                expected_level = 'PACTOR-' + cell['protocol'][-1]
                levels = sorted(getattr(ends.get(receiver), 'delivered_levels', ()), key=str)
                row.update(pactor_states={side:e.pactor_state for side,e in ends.items()},
                           setting_identity=r['setting_identity'],negotiated_bandwidth_hz=None,
                           requested_level=expected_level,delivered_levels=levels,
                           requested_level_eligible=not checker.correct or expected_level in levels)
                if not row['requested_level_eligible'] and row['protocol_outcome'] in ('delivery','administrative-deadline'):
                    row.update(protocol_outcome='requested-level-not-delivered',termination='requested-level-not-delivered')
            if offered is not None:
                # The sender expects no bytes and the first one ends observation: misdelivery starts its stream.
                row['transfers']=[checker.metrics(offered,end,deadline,
                    feeder.first_admission if feeder else None,feeder.last_admission if feeder else None)|dict(direction=direction,generation=0,
                    delivery_diagnosis=checker.diagnosis(start=offered,end=end,misdelivered=None if stray is None else (stray,0),
                                                         closed=any(e.disconnected_sample is not None or e.terminal_type for e in ends.values())))]
            row['useful_bits']=checker.correct*8
            row['workload_limited']=checker.complete
            row['feeder']=feeder.receipt() if feeder else None
            try:emit(dict(event='OBSERVATION-END',sample=end,termination=row['termination']))
            except ValueError as exc:row.update(valid_protocol_observation=False,infrastructure_status='journal-limit',reason=str(exc))
        if clock and row['infrastructure_status']=='ok':
            try:
                def queues(label):
                    states={side:e.snapshot(clock.now) for side,e in ends.items()}
                    for side,state in states.items():
                        if state['sample']!=clock.now:raise ValueError('stale teardown flow observation')
                        if min(state['host_pending'],state['native_arq'])<0:raise ValueError('negative teardown queue')
                        emit(dict(event='TEARDOWN-FLOW',endpoint=side,boundary=label,**state))
                    return states
                cutoff=queues('observation-end')
                # A finished round, including a terminal HOST round, admits
                # DISCONNECT/DRAIN one host quantum later; its close deadline
                # shifts with request_sample. Advance frozen before close checks
                # so the observed terminal cannot preempt the close request.
                if clock.finished:clock.step(min(r['capture_samples'],clock.now+clock.quantum))
                phase='close'
                request=clock.now
                close_limit=min(r['capture_samples'],request+round(bounds['close_seconds']*RATE))
                row['close']=dict(admission_stopped_sample=end,request_sample=request,
                                  deadline_sample=close_limit,queues_at_cutoff=cutoff,
                                  completion_sample=None,late_completion=False)
                if all(getattr(e,'message_sessions',False) for e in ends.values()):
                    for side in ends:clock.command(side,'DRAIN',request)
                    # Check after both peers' TIMERS/barriers, never between
                    # endpoints. This also observes late drain during the tail.
                    def after_drain_host():
                        finish_message_drain(ends,queues('drain-barrier'),clock.now)
                    clock.after_host=after_drain_host
                else:
                    closer = sender if cell['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4') else cell['caller']
                    clock.command(closer,'DISCONNECT',request)
                wait(lambda:all(e.disconnected_sample is not None for e in ends.values()),close_limit)
                row['close_status']='orderly'
                if cell['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4'):
                    row['close_status'] = ('goodbye_acked' if ends[closer].pactor_state.get('goodbye_acked') else 'close-unconfirmed')
                    row['close']['scenario'] = 'acknowledged-close'
                    row['close']['native_states'] = {s:e.pactor_state for s,e in ends.items()}
            except ProtocolEnd as exc:row['close_status']=exc.kind
            except Exception as exc:row.update(close_status='infrastructure-failure',infrastructure_status='teardown-failure',reason=str(exc))
            row['close_deadline_status']=row['close_status']
            if 'close' in row and row['infrastructure_status']=='ok':
                try:
                    at_close=queues('close-wait-end')
                    row['close'].update(wait_end_sample=clock.now,queues_at_wait_end=at_close)
                    # A nonempty queue alone cannot excuse a failed close. Require
                    # native retirement during this wait and both peers still up.
                    pending=lambda states:sum(s['host_pending']+s['native_arq'] for s in states.values())
                    if (row['close_status']=='administrative-deadline'
                            and row['protocol_outcome']=='administrative-deadline'
                            and end==deadline and row['connected']
                            and all(e.disconnected_sample is None and not e.terminal_type for e in ends.values())
                            and 0<pending(at_close)<pending(cutoff)):
                        row['close_status']='draining-at-cutoff'
                except Exception as exc:row.update(close_status='infrastructure-failure',infrastructure_status='teardown-failure',reason=str(exc))
            try:
                phase='post-close'
                advance(min(r['capture_samples'],clock.now+round(w['post_close_seconds']*RATE)))
                clock.finish()
                if 'close' in row:
                    disconnected={side:e.disconnected_sample for side,e in ends.items()}
                    completion=max(disconnected.values()) if all(v is not None for v in disconnected.values()) else None
                    row['close'].update(disconnected_samples=disconnected,completion_sample=completion,
                        late_completion=completion is not None and completion>row['close']['deadline_sample'],
                        queues_at_capture_end=queues('capture-end'))
                    terminal={side:e.terminal_type for side,e in ends.items() if e.terminal_type}
                    row['close']['terminal_types']=terminal
                    if terminal and row['close_status'] in ('orderly','administrative-deadline','draining-at-cutoff'):
                        row['close_status']=next(iter(terminal.values()))
            except Exception as exc:row.update(close_status='infrastructure-failure',infrastructure_status='teardown-failure',reason=str(exc))
    row['workers']={}
    from interop_ipc import worker_ok
    for side,e in ends.items():
        owner,process=endpoint_owner(e)
        if owner is not None:
            worker=dict(owner.cleanup_result or {})|dict(returncode=process.returncode,cleanup_status=e.cleanup_status)
            row['workers'][side]=worker
            if not worker_ok(worker):row.update(infrastructure_status='adapter-crash',valid_protocol_observation=False)
    row['cleanup_status']='ok' if row['cleanup_status']=='ok' and all(e.cleanup_status=='ok' for e in ends.values()) else 'failed'
    levels={side:e.tx_levels for side,e in ends.items() if getattr(e,'tx_levels',None)}
    if levels:row.update(transmit_levels=effective_snr(levels,cell),transmit_findings=transmit_findings(levels))
    row.update(endpoint_cpu_fields({side:endpoint_receipt(ends.get(side),descriptor,cell[side.lower()])
                                   for side,descriptor in zip(('A','B'),r['endpoints'])}))
    if seam is not None:row.update(seam.receipt(ends,cell,row))
    row['channels']={'A->B':channel.ab.receipt(),'B->A':channel.ba.receipt()}
    row['received_snr']={d:received_snr(c) for d,c in row['channels'].items()}
    if not all(c['linear_valid'] for c in row['channels'].values()):row.update(infrastructure_status='invalid-channel',valid_protocol_observation=False)
    if row['infrastructure_status']!='ok':
        # A bench fault, not the modems, ended the delivery.
        for t in row.get('transfers',()):t['delivery_diagnosis']=None
    row.update(simulated_samples=clock.now if clock else 0,elapsed_wall_seconds=time.monotonic()-started,
               sample_counts={k:(directory/(k+'.f64le')).stat().st_size//8 for k in streams},artifacts=artifact_inventory(directory))
    return row
