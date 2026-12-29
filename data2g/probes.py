# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native whole-round demand, held queues and full-tail fidelity replays."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import time
import numpy as np
from interop_channel import Duplex,ChannelSpec
from interop_kit import sha256,write_receipt
from data2g.build import validate,native_environment
from data2g.endpoint import Endpoint
from sweep_runner import SampleClock
from throughput_demand import COVERAGE,produced,read_capture,write_capture
from throughput_workload import Feeder,Payload,PrefixCheck,HIGH
from tx_evidence import MARGIN,room

DEADLINE=1800*48000
HORIZON=DEADLINE+240000
# A replay session writes at most four f64 streams to its full horizon and, for each side, its
# native and ordinary 8 kHz f64 renders and a trace whose S line carries 80 native samples as
# hex for every 480 bus samples (under 3 bytes a bus sample), beside its journals.
SESSION=4*8*HORIZON+2*(2*8*HORIZON//6+3*HORIZON)+MARGIN


def demand(out):
    from data2g.demand import KIT,assess,parse,validate as validate_demand
    base=validate();out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False)
    for name in ('capture','replay'):
        raw=subprocess.check_output([base['probe'],'demand'],timeout=600,env=native_environment())
        (out/(name+'.txt')).write_bytes(raw);inventory,rows=parse(raw)
        write_capture(out/(name+'.jsonl'),dict(kit=KIT,implementation=base['binding'],inventory=inventory),rows)
    maximum,errors=assess(*read_capture(out/'capture.jsonl'))
    receipt=produced(KIT,out/'capture.jsonl',out/'replay.jsonl',maximum,'incomplete' if errors else COVERAGE)
    write_receipt(out/'round-demand.json',receipt)
    errors=validate_demand(receipt)
    if errors:raise ValueError('; '.join(errors))
    return receipt


def flow(out):
    base=validate();out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False);raw=[]
    for rep in ('first','second'):
        value=subprocess.check_output([base['probe'],'flow'],timeout=600,env=native_environment());raw.append(value);(out/(rep+'.txt')).write_bytes(value)
    if raw[0]!=raw[1]:raise ValueError('Data2G flow repeat differs')
    tag,host,arq,short=raw[0].decode().split()
    if tag!='FLOW' or int(host)!=HIGH or not 0<int(arq)<=HIGH or int(short)!=7:raise ValueError('Data2G queue witness failed')
    receipt=dict(candidate_binding=base['binding'],host_pending=int(host),native_arq=int(arq),short_offer_bytes=int(short),
        captures=[dict(path=str(out/(r+'.txt')),sha256=sha256(out/(r+'.txt'))) for r in ('first','second')])
    write_receipt(out/'flow.json',receipt);return receipt


def verify_reference(out,base,bandwidth):
    for side,call in (('A','N0CALL'),('B','N1CALL')):
        root=Path(out)/side
        subprocess.run([base['reference'],str(root/'native.wire'),call,str((500,1200,2300).index(bandwidth)),
            str(root/'ordinary')],check=True,timeout=1800,env=native_environment())
        if sha256(root/'native.f64le')!=sha256(root/'ordinary.f64le'):raise ValueError('Data2G native reference PCM differs')
        def events(path):return [json.loads(line) for line in path.read_text().splitlines()]
        if events(root/'native.jsonl')!=events(root/'ordinary.jsonl'):raise ValueError('Data2G native reference RX/journal differs')


def replay_once(out,base,calibrated,size=519,bandwidth=500):
    room(out.parent,SESSION,'Data2G replay session')
    out.mkdir();deadline=DEADLINE;close_at=None;end_at=None
    descriptor=dict(python=base['python'],worker=dict(artifact=base['artifact'],calibrated=calibrated,host_stage=True))
    cell=dict(caller='A',bandwidth_hz=bandwidth,resolved=dict(native_controls={}))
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
            if ends['A'].got:raise ValueError('Data2G unexpected reverse payload')
            if ends['B'].got:check.accept(bytes(ends['B'].got),clock.now);ends['B'].got.clear()
            if check.integrity_failure or any(e.terminal_type for e in ends.values()):raise ValueError('Data2G native replay failed')
        clock=SampleClock(ends,Duplex(ChannelSpec(model='identity/1',noise_enabled=False,root_seed_hex='0'*32,
            realization_group='data2g-replay',horizon_samples=deadline+240000),staged=True),check=observe,record=record)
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
            if time.monotonic()-started>1800:raise TimeoutError('Data2G replay wall watchdog')
        if not check.complete or end_at!=clock.now or close_at is None:raise ValueError('Data2G native full-tail replay incomplete')
        row=dict(candidate_binding=base['binding'],calibrated=calibrated,bandwidth=bandwidth,bytes=check.correct,
            connected_samples={s:e.connected_sample for s,e in ends.items()},retired_sample=close_at,
            disconnected_samples={s:e.disconnected_sample for s,e in ends.items()},tail_end_sample=clock.now,
            final_flow={s:e.snapshot(clock.now) for s,e in ends.items()},feeder=feeder.receipt(),throughput_qualified=False)
    if any(e.cleanup_status!='ok' for e in ends.values()):raise ValueError('Data2G process cleanup failed')
    verify_reference(out,base,bandwidth)
    row['artifacts']={str(p.relative_to(out)):sha256(p) for p in sorted(out.rglob('*')) if p.is_file() and p.suffix in ('.jsonl','.f64le','.wire')}
    write_receipt(out/'result.json',row);return row


def replay(out):
    base=validate();out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False);rows=[]
    for bw in (500,1200,2300):
        for calibrated in (False,True):
            for size in (519,16391):
                prefix=f'{bw}-{calibrated}-{size}'
                a=replay_once(out/(prefix+'-first'),base,calibrated,size=size,bandwidth=bw)
                b=replay_once(out/(prefix+'-second'),base,calibrated,size=size,bandwidth=bw)
                if a!=b:raise ValueError('Data2G sample replay differs')
                rows.append(a)
    write_receipt(out/'replay-twice.json',rows)
