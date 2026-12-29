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
from ion.demand import KIT,assess,parse,validate as validate_demand
from ion.endpoint import Endpoint
from sweep_runner import SampleClock
from throughput_demand import COVERAGE,produced,read_capture,write_capture
from throughput_workload import Feeder,Payload,PrefixCheck,HIGH
from tx_evidence import MARGIN,room

DEADLINE=1800*48000
# A replay session writes at most four f64 streams to its full horizon, beside its journals.
SESSION=4*8*(DEADLINE+240000)+MARGIN


def demand(out):
    base=validate();out=Path(out);out.mkdir(parents=True,exist_ok=False)
    for name in ('capture','replay'):
        proc=subprocess.run([base['demand']],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=300)
        (out/(name+'.txt')).write_bytes(proc.stdout)
        if proc.returncode:raise ValueError('Ion demand executable failed; retained output')
        inventory,rows=parse(proc.stdout)
        write_capture(out/(name+'.jsonl'),dict(kit=KIT,implementation=base['binding'],inventory=inventory),rows)
    maximum,errors=assess(*read_capture(out/'capture.jsonl'))
    receipt=produced(KIT,out/'capture.jsonl',out/'replay.jsonl',maximum,'incomplete' if errors else COVERAGE)
    write_receipt(out/'round-demand.json',receipt)
    errors=validate_demand(receipt)
    if errors:raise ValueError('; '.join(errors))
    return receipt


def replay_once(out,base,calibrated,ordinary=False,size=519):
    room(out.parent,SESSION,'Ion replay session')
    out.mkdir();deadline=DEADLINE;close_at=None;end_at=None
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
