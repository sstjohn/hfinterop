# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native demand, stopped-retirement, ordinary/staged fidelity and full-tail replay."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
import time
import numpy as np
from interop_channel import Duplex,ChannelSpec
from interop_kit import sha256,write_receipt
from ion.build import validate
from ion.endpoint import Endpoint
from sweep_runner import SampleClock
from throughput_workload import Feeder,Payload,PrefixCheck,HIGH


def parse_demand(raw):
    rows=[]
    for line in raw.decode().splitlines():
        fields=line.split();numbers=list(map(int,fields[1:]))
        if fields[0]=='ARQ' and len(numbers)==7:
            level,long,cue,bounded,reference,n,m=numbers
            rows.append(dict(kind='ARQ',level=level,long=bool(long),cue=bool(cue),bounded=bounded,
                             reference=reference,bounded_frames=n,reference_frames=m))
        elif fields[0]=='STREAM' and len(numbers)==4:
            opt,clean,bounded,reference=numbers
            rows.append(dict(kind='STREAM',option=opt,clean=bool(clean),bounded=bounded,reference=reference))
        else:raise ValueError('unexpected native demand output')
    arq=[(r['level'],r['long'],r['cue']) for r in rows if r['kind']=='ARQ']
    streams=[(r['option'],r['clean']) for r in rows if r['kind']=='STREAM']
    if (len(arq)!=68 or set(arq)!={(l,a,b) for l in range(17) for a in (False,True) for b in (False,True)} or
        len(streams)!=22 or set(streams)!={(o,c) for o in range(11) for c in (False,True)} or
        any(min(r['bounded'],r['reference'])<=0 for r in rows)):
        raise ValueError('incomplete Ion native round inventory')
    maximum=max(row['reference'] for row in rows)
    failed=maximum>HIGH or any(r['bounded']!=r['reference'] or r.get('bounded_frames')!=r.get('reference_frames') for r in rows)
    return rows,maximum,failed


def demand(out):
    base=validate();out=Path(out);out.mkdir(parents=True,exist_ok=False)
    results=[]
    for name in ('first','second'):
        proc=subprocess.run([base['demand']],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=300)
        raw=proc.stdout;(out/(name+'.txt')).write_bytes(raw)
        if proc.returncode:raise ValueError('Ion demand executable failed; retained output')
        results.append(raw)
    if results[0]!=results[1]:raise ValueError('Ion native round demand replay differs')
    rows,maximum,failed=parse_demand(results[0])
    receipt=dict(candidate_binding=base['binding'],rows=rows,maximum_bytes=maximum,
        coverage='all-enabled-native-rounds/1',repeated_identically=True,high=HIGH,
        capture=dict(path=str((out/'first.txt').resolve()),sha256=sha256(out/'first.txt')),
        reason_code='host-queue-demand-exceeded' if failed else None,throughput_qualified=False)
    write_receipt(out/'round-demand.json',receipt)
    if failed:raise ValueError('host-queue-demand-exceeded: Ion native rounds exceed the shared feeder')
    return receipt


def replay_once(out,base,calibrated,ordinary=False,size=519):
    out.mkdir();deadline=1800*48000;close_at=None;end_at=None
    descriptor=dict(python=base['python'],worker=dict(artifact=base['ordinary_artifact'] if ordinary else base['artifact'],calibrated=calibrated,host_stage=True))
    cell=dict(caller='A',bandwidth_hz=2450,resolved=dict(native_controls={}))
    payload=Payload('A',size);check=PrefixCheck(payload);started=time.monotonic()
    with ExitStack() as stack:
        journal=stack.enter_context((out/'events.jsonl').open('x'))
        def emit(event):journal.write(json.dumps(event,sort_keys=True,separators=(',',':'))+'\n')
        ends={}
        for side in ('A','B'):
            ends[side]=Endpoint(descriptor,cell,side,out,emit)
            stack.callback(ends[side].close)
        streams={s:stack.enter_context((out/(s+'.f64le')).open('xb')) for s in ('tx-a','tx-b','rx-a','rx-b')}
        def record(a,b,ra,rb,end):
            for stream,x in zip(streams.values(),(a,b,ra,rb)):stream.write(np.asarray(x,'<f8').tobytes())
        def observe():
            if ends['A'].got:raise ValueError('Ion unexpected reverse payload')
            if ends['B'].got:check.accept(bytes(ends['B'].got),clock.now);ends['B'].got.clear()
            if check.integrity_failure or any(e.terminal_type for e in ends.values()):raise ValueError('Ion native replay failed')
        clock=SampleClock(ends,Duplex(ChannelSpec(model='identity/1',noise_enabled=False,root_seed_hex='0'*32,
            realization_group='ion-replay',horizon_samples=deadline+240000),staged=True),check=observe,record=record)
        feeder=Feeder(payload,ends['A'],emit,native_bound=65536)
        clock.command('A','CONNECT',48000)
        while clock.now<deadline:
            connected=all(e.connected_sample is not None for e in ends.values())
            if connected and feeder.offered<size:feeder.stage(clock.now,deadline=deadline)
            if check.complete and close_at is None:
                state=ends['A'].snapshot(clock.now)
                if state['host_pending']==state['native_arq']==0:
                    close_at=clock.now;clock.command('A','DISCONNECT',close_at)
            clock.finish();feeder.settle(clock.now)
            if all(e.disconnected_sample is not None for e in ends.values()):
                end_at=max(e.disconnected_sample for e in ends.values())+5*48000
            if end_at is not None and clock.now>=end_at:break
            clock.step(min(deadline,clock.now+480,end_at if end_at is not None else deadline))
            if time.monotonic()-started>1800:raise TimeoutError('Ion replay wall watchdog')
        if not check.complete or end_at!=clock.now or close_at is None:raise ValueError('Ion native full-tail replay incomplete')
        row=dict(candidate_binding=base['binding'],calibrated=calibrated,bytes=check.correct,
            connected_samples={s:e.connected_sample for s,e in ends.items()},retired_sample=close_at,
            disconnected_samples={s:e.disconnected_sample for s,e in ends.items()},tail_end_sample=clock.now,
            final_flow={s:e.snapshot(clock.now) for s,e in ends.items()},feeder=feeder.receipt(),throughput_qualified=False)
    if any(e.cleanup_status!='ok' for e in ends.values()):raise ValueError('Ion process cleanup failed')
    row['artifacts']={p.name:sha256(p) for p in out.iterdir() if p.suffix in ('.jsonl','.f64le')}
    write_receipt(out/'result.json',row);return row


def replay(out):
    base=validate();out=Path(out);out.mkdir(parents=True,exist_ok=False);rows=[]
    for calibrated in (False,True):
        for size in (519,16391):
            a=replay_once(out/f'{calibrated}-{size}-first',base,calibrated,size=size)
            b=replay_once(out/f'{calibrated}-{size}-second',base,calibrated,size=size)
            if a!=b:raise ValueError('Ion native sample replay differs')
            # The short vector never needs a queue refill, so the unchanged
            # ordinary core's aggregate pending() suffices for its driver.
            # Compare native RX/state/journal and all PCM independently of
            # instrumented queue classification and renderer notifications.
            if size==519:
                reference=out/f'{calibrated}-{size}-ordinary'
                c=replay_once(reference,base,calibrated,ordinary=True,size=size)
                for key in ('bytes','connected_samples','retired_sample','disconnected_samples','tail_end_sample'):
                    if a[key]!=c[key]:raise ValueError('ordinary/staged native lifecycle differs: '+key)
                for name in ('tx-a','tx-b','rx-a','rx-b'):
                    if a['artifacts'][name+'.f64le']!=c['artifacts'][name+'.f64le']:
                        raise ValueError('ordinary/staged TX/RX fidelity differs')
                def journal(path):
                    return [r for line in (path/'events.jsonl').read_text().splitlines()
                        if (r:=json.loads(line)).get('event')=='NATIVE-JOURNAL' or 'state' in r or 'data_hex' in r]
                if journal(reference)!=journal(out/f'{calibrated}-{size}-first'):
                    raise ValueError('ordinary/staged decoder or native journal differs')
            rows.append(a)
    write_receipt(out/'replay-twice.json',rows)


def flow(out):
    base=validate();out=Path(out);out.mkdir(parents=True,exist_ok=False)
    captures=[]
    for rep in ('first','second'):
        raw=subprocess.check_output([base['demand'],'flow'],timeout=300)
        (out/(rep+'.txt')).write_bytes(raw);captures.append(raw)
    if captures[0]!=captures[1]:raise ValueError('Ion native flow probe differs')
    tag,host,arq,short=captures[0].decode().split()
    if tag!='FLOW' or int(host)!=HIGH or not 0<int(arq)<=HIGH or int(short)!=7:
        raise ValueError('Ion native held queue witness incomplete')
    write_receipt(out/'flow.json',dict(candidate_binding=base['binding'],host_pending=int(host),
        native_arq=int(arq),short_offer_bytes=int(short),repeated_identically=True,
        captures=[dict(path=str((out/(r+'.txt')).resolve()),sha256=sha256(out/(r+'.txt'))) for r in ('first','second')]))


if __name__=='__main__':
    action,path=sys.argv[1:]
    if action=='demand':demand(path)
    elif action=='replay':replay(path)
    elif action=='flow':flow(path)
    else:raise SystemExit('expected demand, flow or replay')
