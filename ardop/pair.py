# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Clean-PCM ARDOP pair driver."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import time
import numpy as np
from ardop.contracts import RATE, BLOCK, CABLE, capabilities, payload
from ardop.host import encode_data
from ardop.ipc import Process
from interop_ipc import cancellation, defer_termination
from interop_connection import ardop_connected_fields, is_connected_report
from ardop.sources import environment, validate,HERE
from ardop.results import result
from ardop.isolation import wrap

class Cable:
    """A separately owned exact delay in each direction; no impairment model."""
    def __init__(self,delay=CABLE-256): self.pending=np.zeros(delay)
    def exchange(self,samples):
        n=len(samples);joined=np.concatenate((self.pending,samples));out=joined[:n].copy();self.pending=joined[n:];return out

class Endpoint:
    # A bandwidth change the bench commanded is recorded in bandwidth_changes; any other still ends the session.
    bandwidth_commanded = False
    # A recall can reach a station that still holds the old session: the first report after the call may name
    # the same remote again. It stays in events.
    recall = False

    def __init__(self,record,label,directory,seed=None,settings=None,*,calibration=None):
        self.label=label;self.events=[];self.got=bytearray();self.connected=False;self.ever_connected=False
        self.bandwidth=None;self.remote=None;self.sequence=0;self.offers=[];self.clips=0;self.buffer=None;self.frames={}
        self.next_due=None;self.txhash=hashlib.sha256();self.rxhash=hashlib.sha256();self.tx_count=0;self.active=0
        self.inputs=[];self.admissions=[];self.deliveries=[];self.monitor=[];self.state=None
        self.wall=dict(requests=0,seconds=0.,longest_s=0.,longest_at=None)
        root=directory/label;root.mkdir();env=environment(root)
        if record.get('fidelity_path'):
            env['HFINTEROP_ARDOP_LEVELS']=str(Path(record['fidelity_path']).parent/'level.json')
        env['HFINTEROP_STATION_SEED']=str(seed if seed is not None else 1+(label=='B'))
        env.update(settings or {})
        self.burst=[]
        if calibration is not None:
            from ardop.limits import json_bytes, RESPONSE_BYTES
            path = root/'setting-level.json'
            path.write_bytes(json_bytes(calibration, RESPONSE_BYTES, 'oversized station response'))
            env['HFINTEROP_ARDOP_LEVELS'] = str(path.resolve())
        if record.get('toolchain',{}).get('sdk'):
            env['HFINTEROP_DOTNET']=record['toolchain']['path']
        # A kit launch uses absolute interpreter/artifact paths from its receipt.
        self.process=Process(wrap(record['launch'],root),root/'worker.log',env=env,cwd=root)
    def host(self,command,at): self.offer('command',(command+'\r').encode('ascii'),at)
    def data(self,blob,at): self.offer('data',encode_data(blob,'to-modem'),at)
    def offer(self,kind,blob,at):
        item=dict(kind=kind,hex=blob.hex(),seq=self.sequence,at=at)
        self.offers.append(item);self.inputs.append(item);self.sequence+=1
    def handle(self,reply):
        self.clips=reply['clips'];self.next_due=reply.get('next_boundary')
        self.admissions.extend(reply.get('host_admissions',[]))
        for message in reply['events']:
            self.events.append(dict(at=reply['at'],message=message))
            if message.startswith('CMD NEWSTATE '):self.state=message.split()[2]
            elif message.startswith('STATE '):self.state=message.split()[1]
            if message.startswith('TXFAMILY '):
                name=message[9:];self.frames[name]=self.frames.get(name,0)+1
            if message.startswith(('TXBEGIN ','TX ')):
                try:
                    ft=int(message.split()[1],16)
                    from ardop.levels import DATA_FRAMES
                    name=DATA_FRAMES.get(ft&~1,f'control-{ft:02x}')
                    self.frames[name]=self.frames.get(name,0)+1
                except ValueError:pass
            if message.startswith('DATA ARQ '):
                data=bytes.fromhex(message[9:])
                if not self.connected:
                    self.monitor.append(dict(at=reply['at'],tag='ARQ',hex=data.hex()))
                    continue
                self.deliveries.append(dict(at=reply['at'],offset=len(self.got),bytes=len(data)))
                self.got.extend(data)
            elif message.startswith(('CMD STATUS BURST-STREAM ','CMD BW ')):
                self.burst.append(dict(at=reply['at'],report=message[4:]))
            elif is_connected_report(message):
                remote, bandwidth = ardop_connected_fields(message)
                recalled, self.recall = self.recall, False
                if self.connected and recalled and remote == self.remote:
                    if hasattr(self, 'expected_bandwidth') and bandwidth != self.expected_bandwidth:
                        raise ValueError('ARDOP connected calls/bandwidth mismatch')
                    continue
                if self.connected:
                    if not self.bandwidth_commanded or remote != self.remote:
                        raise ValueError('duplicate ARDOP connection report')
                    self.__dict__.setdefault('bandwidth_changes', []).append(dict(at=reply['at'], report=message))
                    self.bandwidth=bandwidth
                    continue
                if hasattr(self, 'expected_remote') and (remote != self.expected_remote or bandwidth != getattr(self, 'expected_bandwidth', bandwidth)):
                    raise ValueError('ARDOP connected calls/bandwidth mismatch')
                self.connected=True;self.ever_connected=True;self.remote=remote;self.bandwidth=bandwidth
            elif message=='CMD DISCONNECTED' or message.startswith(('CMD NEWSTATE DISC','CMD NEWSTATE OFFLINE','STATE DISC','STATE OFFLINE')):
                self.connected=False
            elif message.startswith('BW '):
                bandwidth=int(message[3:])
                if self.connected and bandwidth != self.bandwidth:
                    if not self.bandwidth_commanded:
                        raise ValueError('contradictory ARDOP bandwidth report')
                    self.__dict__.setdefault('bandwidth_changes', []).append(dict(at=reply['at'], report=message))
                self.bandwidth=bandwidth
            elif message.startswith('CMD BUFFER ') or message.startswith('BUFFER '):
                try:self.buffer=int(message.split()[-1])
                except ValueError:pass
            elif message.startswith('FAULT admission-'):raise RuntimeError(message)
    def barrier(self,at,heard):
        self.rxhash.update(np.asarray(heard,'<f8').tobytes())
        due=[o for o in self.offers if o['at']==at]
        if any(o['at']<at for o in self.offers):raise RuntimeError('missed host boundary')
        reply,_=self.request(at,dict(op='barrier',at=at,n=len(heard),host=due),np.asarray(heard,'<f8').tobytes())
        self.offers=[o for o in self.offers if o['at']>at];self.handle(reply)
    def request(self,at,*args,**kwargs):
        # Station time is the sample clock; wall time only shows how close a step came to the IPC watchdogs.
        started=time.monotonic();reply=self.process.request(*args,**kwargs);spent=time.monotonic()-started
        self.wall['requests']+=1;self.wall['seconds']+=spent
        if spent>self.wall['longest_s']:self.wall.update(longest_s=spent,longest_at=at)
        return reply
    def output(self,n):
        reply,pcm=self.request(None,dict(op='pull',n=n),size=n*8);self.handle(reply)
        x=np.frombuffer(pcm,'<f8').copy()
        if not np.isfinite(x).all():raise ValueError('nonfinite station TX')
        self.txhash.update(pcm);self.tx_count+=n;self.active+=int(np.count_nonzero(x))
        return x
    def evidence(self):
        return dict(cleanup=self.process.cleanup_result, events=self.events,received_hex=self.got.hex(),connected=self.ever_connected,
                    remote=self.remote,bandwidth=self.bandwidth,tx_samples=self.tx_count,active_samples=self.active,
                    bus_tx_sha256=self.txhash.hexdigest(),rx_sha256=self.rxhash.hexdigest(),saturation_count=self.clips,
                    native_frame_histogram=self.frames,current_connected=self.connected,native_state=self.state,
                    host_inputs=self.inputs,host_admissions=self.admissions,
                    **({'burst_reports':self.burst} if self.burst else {}),
                    data_deliveries=self.deliveries,monitor_output=self.monitor,wall=self.wall)

class Unavailable(Exception):pass

class ProtocolFailure(Exception):
    def __init__(self,reason,terminal):self.reason=reason;self.terminal=terminal

class Pair:
    def __init__(self,row,records,directory):
        self.row=row;self.directory=directory;self.at=0;self.wall_start=time.monotonic();self.resources=ExitStack()
        self.ends={}
        try:
            for label in ('A','B'):
                with defer_termination():
                    self.ends[label]=Endpoint(records[label],label,directory,row.get('seeds',{}).get(label),
                                              row.get('environment',{}).get(label))
                    self.resources.callback(self.ends[label].process.close)
                    if 'calls' in row:
                        self.ends[label].expected_remote = row['calls']['B' if label == 'A' else 'A']
                        self.ends[label].expected_bandwidth = row['expected_bandwidth']
        except BaseException:self.resources.close();raise
        self.ab=Cable();self.ba=Cable();self.heard={'A':np.array([]),'B':np.array([])}
        self.phase='setup';self.coverage=[]
        self.expected={'A':bytearray(),'B':bytearray()};self.measurements=[]
    def boundary(self):
        for label in ('A','B'):self.ends[label].barrier(self.at,self.heard[label])
        for label in ('A','B'):
            if self.ends[label].clips:raise RuntimeError('native RX saturation')
            if self.phase=='delivery' and self.ends[label].ever_connected and not self.ends[label].connected:
                terminal='arq-timeout' if any('timeout' in ev['message'].lower() for ev in self.ends[label].events[-12:]) else 'unexpected-disconnect'
                raise ProtocolFailure(f'{label}: terminal disconnect during delivery',terminal)
            got=self.ends[label].got;want=self.owed(label)
            if got!=want[:len(got)] or len(got)>len(want):raise ProtocolFailure('application byte integrity','integrity')
        if time.monotonic()-self.wall_start>self.row['scenario']['bounds_seconds']['wall']:raise TimeoutError('cell wall watchdog')
    def owed(self, label):
        """The bytes owed to label in order: what it has received must begin them."""
        return self.expected[label]
    def step(self, deadline=None):
        due=[e.next_due for e in self.ends.values() if e.next_due is not None and e.next_due>self.at]
        due += [o['at'] for e in self.ends.values() for o in e.offers]
        if deadline is not None:
            if self.at >= deadline: raise ProtocolFailure('transfer deadline','administrative-deadline')
            due.append(deadline)
        n=min([BLOCK-(self.at%BLOCK)]+[d-self.at for d in due])
        tx={label:self.ends[label].output(n) for label in ('A','B')}
        self.heard=self.hear(tx)
        self.at+=n;self.boundary()
    def hear(self,tx):return {'B':self.ab.exchange(tx['A']),'A':self.ba.exchange(tx['B'])}
    def wait(self,predicate,seconds,reason):
        self.wait_until(predicate,self.at+int(seconds*RATE),reason)
    def wait_until(self,predicate,deadline,reason):
        while not predicate() and self.at<deadline:self.step(deadline)
        if not predicate() or self.at>deadline:raise ProtocolFailure(reason,'administrative-deadline')
    def idle(self,seconds):
        end=self.at+int(seconds*RATE)
        while self.at<end:self.step()
    def submit(self,label,command):
        # Inputs are admitted at the next boundary, in a declared endpoint order.
        ep=self.ends[label]
        sequence=ep.sequence
        ep.host(command,self.at+BLOCK)
        return sequence
    def execute(self):
        row=self.row;bounds=row['scenario']['bounds_seconds']
        for label in ('A','B'):
            ep=self.ends[label];suffix=label.lower()
            for c in (f"MYCALL {row['calls'][label]}",'PROTOCOLMODE ARQ','LISTEN TRUE',
                      f"ARQBW {row['bandwidth_'+suffix]}{row['policy_'+suffix]}",'ARQTIMEOUT 120'):
                ep.host(c,0)
            if row['scenario']['forced_mode']=='4FSK':ep.host('FSKONLY TRUE',0)
        self.boundary();self.idle(1)
        if row['scenario']['name']=='host-contract':return self.host_contract()
        if row['scenario']['name']=='negative-paths':return self.negatives()
        if row['scenario']['name']=='idle-close-reconnect':return self.reconnects()
        caller=row['caller'];callee='B' if caller=='A' else 'A'
        self.submit(caller,f"ARQCALL {row['calls'][callee]} 5")
        started=self.at+BLOCK
        if row['expected_bandwidth'] is None:
            self.idle(bounds['connect'])
            if any(e.ever_connected or e.got for e in self.ends.values()):raise ProtocolFailure('incompatible limits connected or delivered','integrity')
            self.submit(caller,'ABORT');self.step();return 'expected-rejection'
        self.wait(lambda:all(e.connected for e in self.ends.values()),bounds['connect'],'connect deadline')
        for label,ep in self.ends.items():
            other='B' if label=='A' else 'A'
            if ep.remote!=row['calls'][other]:raise ProtocolFailure('connected calls differ','integrity')
            if ep.bandwidth!=row['expected_bandwidth']:raise ProtocolFailure('negotiated bandwidth differs','integrity')
        self.measurements.append(dict(kind='connect',start=started,end=self.at))
        self.deliver(bounds)
        self.phase='close'
        self.submit(caller,'DISCONNECT')
        self.wait(lambda:all(not e.connected for e in self.ends.values()),bounds['close'],'close deadline')
        if row['scenario']['forced_mode']=='4FSK':
            if any(name.startswith(('4PSK','8PSK','16QAM')) for e in self.ends.values() for name in e.frames):
                raise ProtocolFailure('native data family differs from requested FSKONLY policy','mode-policy')
        if row['scenario']['name']=='mode-coverage':
            self.coverage.append(dict(mode='adaptive',status='pass',evidence='native frame events retained; selection remains native'))
        return 'complete'

    def deliver(self,bounds):
        row=self.row
        self.phase='delivery'
        for i,t in enumerate(row['scenario']['transfers']):
            if i==2 and row['scenario']['name']=='baseline-bidi':self.idle(5)
            sender=t['sender'];receiver='B' if sender=='A' else 'A'
            data=payload(t['size'],sender,t['generation']);self.expected[receiver].extend(data)
            offered=self.at+BLOCK;offset=0;chunk_index=0
            budget=bounds['bulk'] if t['size']==65536 else bounds['delivery']
            deadline=offered+round(budget*RATE)
            admission_start=len(self.ends[sender].admissions);delivery_start=len(self.ends[receiver].deliveries)
            while offset<len(data):
                # Bound host queue independently of radio packet size.
                count=min(4096,len(data)-offset)
                wire=encode_data(data[offset:offset+count],'to-modem');wire_offset=0
                while wire_offset<len(wire):
                    size=t['host_chunks'][chunk_index%len(t['host_chunks'])];chunk_index+=1
                    part=wire[wire_offset:wire_offset+size];wire_offset+=len(part)
                    self.ends[sender].offer('data',part,self.at+BLOCK);self.step(deadline)
                offset+=count
                if offset<len(data):
                    # Exact receiver progress also bounds admission when a native
                    # BUFFER notification is unavailable at this parser seam.
                    previous=len(self.expected[receiver])-len(data)
                    self.wait_until(lambda:len(self.ends[receiver].got)>=previous+offset,deadline,'host backpressure deadline')
            self.wait_until(lambda:bytes(self.ends[receiver].got)==bytes(self.expected[receiver]),deadline,'delivery deadline')
            accepted=[a['at'] for a in self.ends[sender].admissions[admission_start:] if a['kind']=='data']
            delivered=self.ends[receiver].deliveries[delivery_start:]
            if not accepted or not delivered:raise RuntimeError('missing host admission or delivery observation')
            self.measurements.append(dict(kind='delivery',sender=sender,bytes=len(data),start=offered,end=self.at,
                first_native_offer=accepted[0],last_native_offer=accepted[-1],native_offer_meaning='complete deframed data block passed to native API',
                first_byte_delivered=delivered[0]['at'],last_byte_delivered=delivered[-1]['at'],
                goodput_bps=len(data)*8*RATE/max(1,self.at-offered)))

    def host_contract(self):
        for label,ep in self.ends.items():
            before=len(ep.events)
            # Planned fragmentation/coalescing is distinct from radio payload size.
            for part in (b'ARQ',b'BW 123FORCED\rMYCALL\r',b'BOGUS\r'):
                ep.offer('command',part,self.at+BLOCK);self.step()
            lines=[e['message'] for e in ep.events[before:]]
            if sum('FAULT' in line for line in lines)<2:raise ProtocolFailure('invalid host command was not rejected','integrity')
            self.coverage.append(dict(endpoint=label,check='fragmented native commands',status='pass'))
            capability=capabilities(HERE/'capabilities.json')[self.row[label.lower()]]
            if capability['callbw']:
                before=len(ep.events)
                for command in ('CALLBW 500FORCED','CALLBW','CALLBW UNDEFINED'):
                    self.submit(label,command);self.step()
                replies=[e['message'] for e in ep.events[before:]]
                if any('FAULT' in s for s in replies) or not any('CALLBW' in s and '500FORCED' in s for s in replies):
                    raise ProtocolFailure('CALLBW parser transition differs','integrity')
                self.coverage.append(dict(endpoint=label,check='CALLBW set/query/reset',status='pass'))
            else:self.coverage.append(dict(endpoint=label,check='CALLBW',status='not-applicable',reason='no active per-call bandwidth override exposed by this adapter'))
        self.coverage.extend(dict(check=c,status='not-applicable',reason='TCP transport is not part of the native parser entry point') for c in ('socket-loss','TCP backpressure','native TCP data framing'))
        return 'complete'

    def negatives(self):
        caller=self.row['caller'];listener='B' if caller=='A' else 'A'
        bound=self.row['scenario']['bounds_seconds']['connect']
        for variant in ('wrong-target','listener-disabled','incompatible-forced'):
            for ep in self.ends.values():ep.ever_connected=False
            if variant=='listener-disabled':self.submit(listener,'LISTEN FALSE');self.step()
            if variant=='incompatible-forced':
                self.submit('A','ARQBW 200FORCED');self.submit('B','ARQBW 2000FORCED');self.step()
            target='N0ZZZ' if variant=='wrong-target' else self.row['calls'][listener]
            self.submit(caller,f'ARQCALL {target} 2');self.idle(bound)
            if any(ep.ever_connected or ep.got for ep in self.ends.values()):raise ProtocolFailure(f'{variant}: unexpected connection or data','integrity')
            self.submit(caller,'ABORT');self.submit(listener,'ABORT');self.idle(2)
            self.coverage.append(dict(check=variant,status='pass'))
            self.submit(listener,'LISTEN TRUE');self.step()
        self.coverage.extend(dict(check=c,status='not-applicable',reason='directional channel faults are outside this kit release') for c in ('zero-a-to-b','zero-b-to-a','total-isolation'))
        return 'expected-rejection'

    def reconnects(self):
        caller=self.row['caller'];listener='B' if caller=='A' else 'A';bounds=self.row['scenario']['bounds_seconds']
        generation=0
        for idle in (0,5,30):
            for closer in ('A','B'):
                self.phase='connect';self.submit(caller,f"ARQCALL {self.row['calls'][listener]} 5")
                self.wait(lambda:all(e.connected for e in self.ends.values()),bounds['connect'],'reconnect deadline')
                self.phase='delivery'
                data=payload(64,caller,generation);generation+=1;self.expected[listener].extend(data)
                self.ends[caller].data(data,self.at+BLOCK);self.step()
                self.wait(lambda:bytes(self.ends[listener].got)==bytes(self.expected[listener]),bounds['delivery'],'reconnect delivery deadline')
                self.idle(idle);self.phase='close';self.submit(closer,'DISCONNECT')
                self.wait(lambda:all(not e.connected for e in self.ends.values()),bounds['close'],'reconnect close deadline')
                self.idle(10)  # Explicit native post-session identification interval.
                self.coverage.append(dict(generation=generation,idle_seconds=idle,closer=closer,status='pass'))
        for pending in (True,False):
            self.phase='connect';self.submit(caller,f"ARQCALL {self.row['calls'][listener]} 5");self.step()
            if not pending:self.wait(lambda:all(e.connected for e in self.ends.values()),bounds['connect'],'abort connect deadline')
            self.phase='close'
            # Retire the initiating station first. An ABORT sent to an idle
            # listener cannot cancel a ConReq that has not reached it yet.
            for label in (caller,listener):
                sequence=self.submit(label,'ABORT');ep=self.ends[label]
                self.wait(lambda:ep.state=='DISC' and any(a['seq']==sequence and a.get('command')=='ABORT' for a in ep.admissions),
                          bounds['cleanup'],'abort cleanup deadline')
            self.idle(10)
            if any(ep.connected for ep in self.ends.values()):raise ProtocolFailure('connection survived abort cleanup','unexpected-disconnect')
            self.coverage.append(dict(check='abort-pending' if pending else 'abort-connected',status='pass'))
        return 'complete'


@cancellation()
def run_cell(row,directory,*,records=None,kind=None):
    value=None
    try:
        with ExitStack() as finalization:
            value=_run_cell(row,directory,records=records,finalization=finalization,kind=kind)
    except KeyboardInterrupt:
        if value is None:raise
        value.update(cancelled=True,cancelled_during_finalization=True)
        with defer_termination():
            (Path(directory)/'result.json').write_text(json.dumps(value,indent=2)+'\n')
    return value


def _run_cell(row,directory,*,records,finalization,kind=None):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=False)
    pair=None;value=None
    try:
        if row['surface']!='native-host-parser':raise Unavailable('requested surface is not provided by these entry points')
        if row['scenario'].get('unavailable_reason'):raise Unavailable(row['scenario']['unavailable_reason'])
        kits=capabilities(HERE/'capabilities.json')
        import platform,sys
        target=f'{sys.platform}-{platform.machine()}'
        if any(target not in kits[row[k]]['targets'] for k in ('a','b')):
            raise Unavailable(f'one or both selected kits do not declare target {target}')
        mode=row['scenario']['forced_mode']
        if mode and any(mode not in kits[row[k]]['forced_families'] for k in ('a','b')):
            raise Unavailable(f'no native forced {mode} ARQ control exposed by both selected adapters')
        if row['protocol']=='ardop-burst':
            from ardop.burst import BurstPair,unavailable
            if reason:=unavailable(row,kits):raise Unavailable(reason)
            kind=kind or BurstPair
        kind=kind or Pair
        records=records or {label:validate(row[label.lower()]) for label in ('A','B')}
        pair=kind(row,records,directory)
        terminal=pair.execute();value=result(row['id'],'pass',terminal=terminal)
    except Unavailable as e:value=result(row['id'],'not-applicable',reason=str(e))
    except ProtocolFailure as e:value=result(row['id'],'fail',reason=e.reason,terminal=e.terminal)
    except KeyboardInterrupt:
        value=result(row['id'],'harness-error',reason='operator cancellation',cancelled=True)
    except (RuntimeError,ValueError,OSError,EOFError,TimeoutError) as e:
        import traceback
        value=result(row['id'],'harness-error',reason=f'{type(e).__name__}: {e}',traceback=traceback.format_exc())
    finally:
        # Hold cancellation through retirement, evidence and result publication.
        finalization.enter_context(defer_termination())
        if pair:
            cleanup='owned process groups retired'
            try:pair.resources.close()
            except (OSError,TimeoutError,RuntimeError) as error:
                cleanup=f'cleanup failed: {error}'
                value=result(row['id'],'harness-error',reason=cleanup,prior_outcome=value)
            if any(e.process.p.returncode != 0 for e in pair.ends.values()):
                value=result(row['id'],'harness-error',reason='worker exited nonzero',prior_outcome=value)
            if value is not None:value.update(endpoints={k:e.evidence() for k,e in pair.ends.items()},measurements=pair.measurements,coverage=pair.coverage,sample_end=pair.at,phase=pair.phase,cleanup=cleanup,**({'notes':pair.notes} if hasattr(pair,'notes') else {}))
        if value is not None:
            value.update(cell=row,receipts=records,level_policy=row['level'],
                capabilities={label:capabilities(HERE/'capabilities.json')[row[label.lower()]] for label in ('A','B')})
            (directory/'result.json').write_text(json.dumps(value,indent=2)+'\n')
    return value
