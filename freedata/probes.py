# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Mandatory isolated native witnesses; no receipt is inferred from test names."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import sys
import time
import numpy as np
from ardop.sources import environment
from interop_kit import sha256,write_receipt
from single_impl.ipc import Process
from single_impl.sources import validate
from freedata.round_demand import KIT,assess
from throughput_demand import COVERAGE,produced,read_capture,write_capture
from throughput_workload import HIGH,Payload

SETTINGS=(250,500,1700,2438)


def worker(base,root,side,bw,*,calibrated=False):
    root.mkdir()
    pipe=Process([base['python'],'-I','-B',str(Path(__file__).with_name('sample_worker.py')),
        base['source'],base['artifact'],'N0CALL' if side=='A' else 'N1CALL',str(bw),str(934+(side=='B')),
        *(['--calibrated'] if calibrated else [])],root/'adapter.log',env=environment(root),cwd=root,timeout=90)
    try:
        ready,_=pipe.read()
        if ready!=dict(ready=True,kit='freedata',clock_contract='staged-sample/1',candidate=True):
            raise ValueError('staged worker greeting differs')
        return pipe
    except BaseException:pipe.close();raise


def cleanup(pipe,root):
    result=pipe.close();write_receipt(root/'cleanup.json',result)
    if result.get('error') or result.get('live_processes') or result.get('returncode')!=0:
        raise ValueError('staged worker cleanup failed')


def probe(directory):
    base=validate('freedata');out=Path(directory);out.mkdir(parents=True,exist_ok=False)
    results=[]
    for repetition in ('first','second'):
        root=out/repetition;root.mkdir();p=worker(base,root/'A','A',2438)
        try:
            demand,_=p.request(dict(op='demand'))
            vectors,_=p.request(dict(op='vectors'))
            if not vectors['host']['raw_equal'] or not all(r['pcm_equal'] for r in vectors['pcm']):
                raise ValueError('native staged vectors differ')
            for stage in ('COMPLETE','TX-COMPLETE','RX'):
                p.request(dict(op='stage',stage=stage,sample=0,count=0))
            for i in range(HIGH//256):
                reply,_=p.request(dict(op='offer',sample=0,hex=Payload('A',HIGH).read(i*256,256).hex()))
                if not reply['reserved'] or reply['accepted']:raise ValueError('native reservation acknowledgement differs')
            held,_=p.request(dict(op='flow'))
            if held['host_pending']!=HIGH or held['host_reserved']!=HIGH or held['admitted'] or held['native_arq']:
                raise ValueError('held native reservation accounting differs')
            overflow,_=p.request(dict(op='offer',sample=0,hex='ab'))
            if overflow['reserved'] or overflow['accepted']:raise ValueError('native host queue overflow')
            for stage in ('HOST','TIMERS'):p.request(dict(op='stage',stage=stage,sample=0,count=0))
            again,_=p.request(dict(op='flow'))
            if again!=held:raise ValueError('reservation advanced without raw command')
            # Admit the whole object after its real random backoff, without
            # a peer. Keep that native ARQ object retained while refilling HOST.
            p.request(dict(op='control',command='START',remote='N1CALL-0'))
            now=0;retained=None;native_admissions=[]
            for _ in range(2000):
                barrier,_=p.request(dict(op='barrier'));end=min(now+480,barrier['next_sample'])
                p.request(dict(op='tx',sample=now,count=end-now),size=(end-now)*8)
                count=end-now;now=end
                for stage in ('COMPLETE','TX-COMPLETE','RX'):
                    raw=bytes(count*8) if stage=='RX' else b''
                    p.request(dict(op='stage',stage=stage,sample=now,count=len(raw)//8),raw)
                current,_=p.request(dict(op='flow'))
                if current['native_arq']==HIGH:
                    for i in range(HIGH//256):
                        ack,_=p.request(dict(op='offer',sample=now,hex=(bytes([i])*256).hex()))
                        if not ack['reserved']:raise ValueError('native held-ARQ refill failed')
                    retained,_=p.request(dict(op='flow'))
                for stage in ('HOST','TIMERS'):p.request(dict(op='stage',stage=stage,sample=now,count=0))
                admitted,_=p.request(dict(op='admissions'));native_admissions.extend(admitted)
                if retained is not None:break
            if retained is None or retained['admitted']!=HIGH or retained['host_reserved']!=HIGH:
                raise ValueError('native delayed admission/retention not exercised')
            if len(native_admissions)!=1 or native_admissions[0]['bytes']!=HIGH or native_admissions[0]['sample']<=0:
                raise ValueError('native admission witness differs')
            row=dict(demand=demand,vectors=vectors,held=held,overflow=overflow,retained=retained,
                     native_admissions=native_admissions,base_binding=base['binding'])
            write_receipt(root/'result.json',row);results.append(row)
        finally:cleanup(p,root/'A')
    if results[0]!=results[1]:raise ValueError('native demand/vector/held replay differs')
    header=dict(kit=KIT,implementation=base['binding'],inventory=results[0]['demand']['inventory'])
    for name,result in zip(('capture','replay'),results):
        write_capture(out/f'{name}.jsonl',header,result['demand']['rows'])
    maximum,errors=assess(*read_capture(out/'capture.jsonl'))
    row=results[0]|dict(repeated_identically=True,native_round_demand=produced(KIT,out/'capture.jsonl',out/'replay.jsonl',
        maximum,'incomplete' if errors else COVERAGE))
    write_receipt(out/'probes.json',row)
    return row


def replay_once(base,directory,bw,calibrated):
    directory.mkdir();events=[];now=0;pending=[np.empty(0),np.empty(0)]
    payload=bytes(range(256))+b'partial'+bytes(reversed(range(256)))
    chunks=[payload[:256],payload[256:263],payload[263:]]
    sent=0;got=bytearray();offers=[];admissions=[];retired=0;closed=None;started=time.monotonic()
    hashes={key:hashlib.sha256() for key in ('tx-a','tx-b','rx-a','rx-b')}
    with ExitStack() as stack:
        pipes=[]
        for side in ('A','B'):
            p=worker(base,directory/side,side,bw,calibrated=calibrated);pipes.append(p)
            stack.callback(cleanup,p,directory/side)
        streams={k:stack.enter_context((directory/(k+'.f64le')).open('xb')) for k in hashes}
        journal=stack.enter_context((directory/'events.jsonl').open('x'))
        def record_events(side,rows):
            nonlocal retired
            for event in rows:
                journal.write(json.dumps(dict(side=side,**event),sort_keys=True,separators=(',',':'))+'\n')
                if side=='B' and 'data_hex' in event:got.extend(bytes.fromhex(event['data_hex']))
                if event.get('event')=='MESSAGE-FAILED':raise ValueError('native command failed')
                if side=='A' and event.get('event')=='OBJECT-RETIRED':retired+=1
                for direction in ('inbound','outbound'):
                    state=event.get('native_event',{}).get('arq-transfer-'+direction,{})
                    if state.get('success') is False:raise ValueError('native replay session failed')
        pipes[0].request(dict(op='control',command='START',remote='N1CALL-0'))
        pipes[0].request(dict(op='control',command='FLUSH'))
        while now<=1800*48000:
            if time.monotonic()-started>1800:raise TimeoutError('native replay wall watchdog')
            for stage in ('COMPLETE','TX-COMPLETE','RX'):
                for side,p,x in zip(('A','B'),pipes,pending):
                    raw=np.asarray(x,'<f8').tobytes() if stage=='RX' else b''
                    rows,_=p.request(dict(op='stage',stage=stage,sample=now,count=len(raw)//8),raw)
                    record_events(side,rows)
            # Queue the next short object while the preceding native object
            # is still retained. Waiting for retirement before offering can
            # legally admit at the same sample (native random backoff includes
            # zero). Wait for admission so FLUSH cannot merge adjacent tails.
            if sent<len(chunks) and len(admissions)==sent and now>=48000:
                blob=chunks[sent]
                reply,_=pipes[0].request(dict(op='offer',sample=now,hex=blob.hex()))
                if not reply['reserved'] or reply['accepted']:raise ValueError('partial native offer failed')
                held,_=pipes[0].request(dict(op='flow'))
                if (held['host_reserved']!=len(blob) or
                    sent and (retired!=sent-1 or held['native_arq']!=len(chunks[sent-1]))):
                    raise ValueError('native replay reservation not held behind active object')
                offers.append(dict(sample=now,bytes=len(blob)))
                sent+=1
            for stage in ('HOST','TIMERS'):
                for side,p in zip(('A','B'),pipes):
                    rows,_=p.request(dict(op='stage',stage=stage,sample=now,count=0));record_events(side,rows)
            rows,_=pipes[0].request(dict(op='admissions'));admissions.extend(rows)
            if bytes(got)!=payload[:len(got)]:raise ValueError('native replay payload differs')
            if retired==len(chunks) and got==payload and closed is None:
                closed=now
                for p in pipes:p.request(dict(op='control',command='DRAIN'))
            if closed is not None and now>=closed+5*48000:break
            barriers=[p.request(dict(op='barrier'))[0] for p in pipes]
            end=min(now+480,*(r['next_sample'] for r in barriers))
            output=[np.frombuffer(p.request(dict(op='tx',sample=now,count=end-now),size=(end-now)*8)[1],'<f8').copy() for p in pipes]
            pending=output[::-1]
            for key,x in zip(hashes,(*output,*pending)):
                raw=np.asarray(x,'<f8').tobytes();hashes[key].update(raw);streams[key].write(raw)
            now=end
        else:raise ValueError('native replay sample deadline')
        final=[p.request(dict(op='flow'))[0] for p in pipes]
        if retired!=3 or any(f['host_pending'] or f['native_arq'] or not f['drained'] for f in final):
            raise ValueError('native replay did not retire and drain')
        if ([r['bytes'] for r in admissions]!=[256,7,256] or
            len(offers)!=3 or admissions[0]['sample']<offers[0]['sample'] or
            any(r['sample']<=offer['sample'] for r,offer in zip(admissions[1:],offers[1:]))):
            raise ValueError('native delayed/partial admissions not exercised')
        row=dict(base_binding=base['binding'],bandwidth=bw,calibrated=calibrated,bytes=len(got),
            payload_sha256=hashlib.sha256(got).hexdigest(),offers=offers,admissions=admissions,retirements=retired,
            retired_sample=closed,tail_end_sample=now,final_flow=final,
            pcm_sha256={k:h.hexdigest() for k,h in hashes.items()})
    row['journal_sha256']=sha256(directory/'events.jsonl')
    write_receipt(directory/'result.json',row)
    return row


def replay(directory,*,calibrated=False):
    base=validate('freedata');out=Path(directory);out.mkdir(parents=True,exist_ok=False);rows=[]
    for bw in SETTINGS:
        a=replay_once(base,out/f'{bw}-first',bw,calibrated)
        b=replay_once(base,out/f'{bw}-second',bw,calibrated)
        if a!=b:raise ValueError('same-seed native full-tail replay differs')
        rows.append(a)
    write_receipt(out/'replay-twice.json',rows)
    return rows


def tx(directory):
    base=validate('freedata');out=Path(directory);out.mkdir(parents=True,exist_ok=False)
    p=worker(base,out/'A','A',2438)
    try:
        # Landlock lets the worker write only beneath its own root.
        row,_=p.request(dict(op='tx-fixtures',directory=str((out/'A'/'captures').resolve())))
        # The worker runs in FreeDATA's environment, which has no scipy; measure here.
        from throughput_admission import burst_measurement
        for burst in row['bursts']:
            burst|=burst_measurement(np.fromfile(burst['capture']['path'],'<f8'))
            if abs(burst['level_db'])>.10:raise ValueError('native level outside tolerance')
        write_receipt(out/'tx.json',row|dict(base_binding=base['binding']))
    finally:cleanup(p,out/'A')


if __name__=='__main__':
    action,path,*options=sys.argv[1:]
    if action=='probe':probe(path)
    elif action=='replay':replay(path,calibrated=options==['--calibrated'])
    elif action=='tx':tx(path)
    else:raise SystemExit('expected probe, replay or tx')
