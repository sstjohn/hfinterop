# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Separate native renderers and shared occupied-bandwidth/level measurement, in bounded batches."""
import json
from pathlib import Path
import subprocess
import numpy as np
from data2g.build import validate,native_environment
from data2g.owner import calibrated_burst
from interop_kit import sha256,write_receipt
from throughput_admission import burst_measurement
import tx_evidence
from tx_evidence import BATCH,MARGIN,journal,rederive,room

SETTINGS=(500,1200,2300)

CALIBRATION=dict(policy='native-complete-keydown-rms-012/1',target_rms=.12,
    active_mask='exact nonzero converted samples including FIR tail',placement='one scalar before causal playback')


def covered(shape,inventory):
    # WHY: a nod's audio is its keyed sequence at the cap alone (phy.cpp:249-251), and
    # nod_of (link.cpp:745) attaches one to a control reply in any CPM submode, so
    # the submode label says nothing about what was keyed for a nod.
    keys=('cap','nod') if shape['nod'] else ('mode','cap','nod')
    return any(all(shape[k]==entry[k] for k in keys) and
        0<=shape['slots']<=entry['maximum_slots'] and 0<=shape['rv']<=entry['maximum_rv'] for entry in inventory)


def parse_manifest(out):
    rows=[]
    for line in (Path(out)/'manifest.tsv').read_text().splitlines():
        name,cap,mode,hint,dup,control,seed,rv,payload,shape,samples=line.split('\t')
        rows.append(dict(name=name,cap=int(cap),mode=mode,hint=int(hint),dup=int(dup),control=bool(int(control)),
            seed=int(seed),rv=int(rv),payload=int(payload),shape=json.loads(shape),prefix_id=json.loads(shape).get('prefix_id',False),
            samples=int(samples)))
    if not rows or len({r['name'] for r in rows})!=len(rows):raise ValueError('incomplete Data2G TX inventory')
    return rows


def working(rows):
    """One batch's native and ordinary f64 renders, on disk together until it is measured, from native durations."""
    return tx_evidence.working([16*r['samples'] for r in rows],BATCH)


def plan(base,dest):subprocess.run([base['probe'],'tx',str(dest)],check=True,timeout=3600,env=native_environment())


def render(out,base,first,end,dest):
    for program in (base['probe'],'render'),(base['reference'],'--render'):
        subprocess.run([*program,str(out),str(first),str(end),str(dest)],check=True,timeout=3600,env=native_environment())


def rendered(out,base,rows,dest):
    return tx_evidence.rendered(rows,lambda first,end:render(out,base,first,end,dest),lambda row:measure(dest,row),'Data2G',BATCH)


def measure(out,row):
    """One fixture from both renders; no capture is kept, since no receiver or later check reads one."""
    name=row['name'];a=out/(name+'.f64le');b=out/(name+'.ordinary.f64le')
    raw_sha256=sha256(a)
    if sha256(b)!=raw_sha256:raise ValueError('native Data2G renderer differs')
    x=np.fromfile(a,'<f8')
    if len(x)>row['samples']:raise ValueError('Data2G keydown exceeds its native duration')
    pcm,gain=calibrated_burst(x);a.unlink();b.unlink()
    return dict(id=name,raw_sha256=raw_sha256,gain=gain,measured=burst_measurement(pcm))


def summarize(out,base,rows,records):
    modes={bw:[] for bw in SETTINGS};bursts={bw:[] for bw in modes};shapes={bw:[] for bw in modes};groups={}
    for row,record in zip(rows,records,strict=True):
        key=tuple(row[k] for k in ('cap','mode','hint','dup','control','rv','prefix_id'))
        # WHY: nod tags share geometry but require separate spectrum witnesses.
        groups.setdefault(key,[]).append((row,record))
    for key,group in groups.items():
        cap,mode,hint,dup,control,rv,prefix=key;bw=SETTINGS[cap]
        if {r['seed'] for r,_ in group}!=({0} if control else set(range(4))):raise ValueError('missing Data2G TX seed')
        for row,record in group:
            measurement=record['measured']
            if abs(measurement['level_db'])>.10:raise ValueError('Data2G achieved level differs')
            mode_id=f'{mode}/{hint}/{dup}/{int(control)}/{rv}/{int(prefix)}'
            if control:mode_id+='/'+row['name']
            if not any(m['id']==mode_id for m in modes[bw]):
                modes[bw].append(dict(id=mode_id,kind='control' if control else 'data',maximum_payload=row['payload'],
                    rate_ceiling_bps=1 if control else row['shape']['rate_ceiling_bps'],native_events=['NATIVE-TX-SHAPE']))
            bursts[bw].append(dict(mode=mode_id,fixture_seed=row['seed'],payload_bytes=row['payload'],gain=record['gain'],**measurement))
            shape=row['shape'];shapes[bw].append(shape|dict(maximum_slots=shape['slots'],maximum_rv=shape['rv']))
    return dict(candidate_binding=base['binding'],modes={str(k):v for k,v in modes.items()},
        bursts={str(k):v for k,v in bursts.items()},shapes={str(k):v for k,v in shapes.items()},
        inventory=dict(path=str((out/'manifest.tsv').resolve()),sha256=sha256(out/'manifest.tsv')))


def inspect(out,base):
    """Admission's TX summary: every fixture planned, rendered and measured again, equal to the journal."""
    out=Path(out);rows=parse_manifest(out)
    records=rederive(out,'Data2G',[r['name'] for r in rows],working(rows)+MARGIN,
        lambda dest:plan(base,dest),lambda dest:rendered(out,base,rows,dest))
    return summarize(out,base,rows,records)


def run(out):
    base=validate();out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False)
    plan(base,out);rows=parse_manifest(out);room(out,working(rows)+MARGIN,'Data2G TX reservation')
    result=summarize(out,base,rows,journal(out,rendered(out,base,rows,out)));write_receipt(out/'tx.json',result);return result
