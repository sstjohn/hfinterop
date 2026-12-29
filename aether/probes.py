# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native round demand, stopped retirement and complete common-clock replay."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import time
import numpy as np
from interop_channel import Duplex,ChannelSpec
from interop_kit import sha256,write_receipt
from aether.build import validate
from aether.endpoint import Endpoint
from sweep_runner import SampleClock
from throughput_demand import COVERAGE,produced,read_capture,write_capture
from throughput_workload import Feeder,Payload,PrefixCheck,HIGH
from tx_evidence import MARGIN,room

DEADLINE=1800*48000
# A replay session writes at most four f64 streams to its full horizon, beside its journals.
SESSION=4*8*(DEADLINE+240000)+MARGIN


def capture(out,base,operation):
    values=[]
    for rep in ('first','second'):
        raw=subprocess.check_output([base['fixtures'],operation],timeout=600)
        (out/(rep+'.json')).write_bytes(raw);values.append(raw)
    if values[0]!=values[1]:raise ValueError('Aether native probe repeat differs')
    return json.loads(values[0])


def demand(out):
    from aether.demand import KIT,assess,validate as validate_demand
    base=validate();out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False)
    for name in ('capture','replay'):
        raw=subprocess.check_output([base['fixtures'],'demand'],timeout=3600)
        (out/(name+'.json')).write_bytes(raw);value=json.loads(raw)
        write_capture(out/(name+'.jsonl'),dict(kit=KIT,implementation=base['binding'],inventory=value['inventory']),value['rows'])
    maximum,errors=assess(*read_capture(out/'capture.jsonl'))
    receipt=produced(KIT,out/'capture.jsonl',out/'replay.jsonl',maximum,'incomplete' if errors else COVERAGE)
    write_receipt(out/'round-demand.json',receipt)
    errors=validate_demand(receipt)
    if errors:raise ValueError('; '.join(errors))
    return receipt


def flow(out):
    base=validate();out=Path(out);out.mkdir(parents=True,exist_ok=False)
    row=capture(out,base,'flow')
    if row['host_pending']!=HIGH or not 0<row['native_arq']<=HIGH or row['short_offer_bytes']!=7:
        raise ValueError('Aether stopped retirement fixture failed')
    write_receipt(out/'flow.json',row|dict(candidate_binding=base['binding'],repeated_identically=True,
        captures=[dict(path=str((out/(r+'.json')).resolve()),sha256=sha256(out/(r+'.json'))) for r in ('first','second')]))


def replay_once(out,base,calibrated,ordinary=False,size=519,bw=2300):
    if ordinary:raise ValueError('ordinary daemon has a separate reference driver')
    room(out.parent,SESSION,'Aether replay session')
    out.mkdir();deadline=DEADLINE;close_at=None;end_at=None
    descriptor=dict(python=base['python'],worker=dict(artifact=base['artifact'],calibrated=calibrated,host_stage=True))
    cell=dict(caller='A',bandwidth_hz=bw,resolved=dict(native_controls={}))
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
            if ends['A'].got:raise ValueError('Aether unexpected reverse payload')
            if ends['B'].got:check.accept(bytes(ends['B'].got),clock.now);ends['B'].got.clear()
            if check.integrity_failure or any(e.terminal_type for e in ends.values()):raise ValueError('Aether native replay failed')
        clock=SampleClock(ends,Duplex(ChannelSpec(model='identity/1',noise_enabled=False,root_seed_hex='0'*32,
            realization_group='aether-replay',horizon_samples=deadline+240000),staged=True),check=observe,record=record)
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
            if time.monotonic()-started>1800:raise TimeoutError('Aether replay wall watchdog')
        if not check.complete or end_at!=clock.now or close_at is None:raise ValueError('Aether native full-tail replay incomplete')
        row=dict(candidate_binding=base['binding'],calibrated=calibrated,bytes=check.correct,
            connected_samples={s:e.connected_sample for s,e in ends.items()},retired_sample=close_at,
            disconnected_samples={s:e.disconnected_sample for s,e in ends.items()},tail_end_sample=clock.now,
            final_flow={s:e.snapshot(clock.now) for s,e in ends.items()},feeder=feeder.receipt(),throughput_qualified=False)
    if any(e.cleanup_status!='ok' for e in ends.values()):raise ValueError('Aether process cleanup failed')
    row['artifacts']={p.name:sha256(p) for p in out.iterdir() if p.suffix in ('.jsonl','.f64le')}
    write_receipt(out/'result.json',row);return row


def replay(out):
    base=validate();out=Path(out);out.mkdir(parents=True,exist_ok=False);rows=[]
    for bw in (500,2300):
        for calibrated in (False,True):
            for size in (519,16391):
                prefix=f'{bw}-{calibrated}-{size}'
                a=replay_once(out/(prefix+'-first'),base,calibrated,size=size,bw=bw)
                b=replay_once(out/(prefix+'-second'),base,calibrated,size=size,bw=bw)
                if a!=b:raise ValueError('Aether native sample replay differs')
                rows.append(a|dict(bandwidth_hz=bw))
    write_receipt(out/'replay-twice.json',rows)
