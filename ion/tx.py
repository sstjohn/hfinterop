# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Independent ordinary/Node complete-keydown comparisons and measured level, in bounded batches."""
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import numpy as np
from interop_kit import rig,sha256,write_receipt
from ion.build import validate
from throughput_admission import burst_measurement
import tx_evidence
from tx_evidence import BATCH,MARGIN,journal,rederive,room

CALIBRATION=dict(policy='native-complete-keydown-rms-012/1',active_mask='exact nonzero native samples',
                 target_rms=.12,placement='after native Node poll; before playback; one scalar; float32')
# Silence ahead of each Receivers vector; decode points count from the burst.
RX_LEAD_S=1.0
# Native TONES, TINY and CONTROL; every other code is a ladder level or STREAM.
CONTROL_CODES={60,62,63}
# TONES and STREAM carry their option in the record's extra field.
OPTION_CODES={60,61}


def shape_key(shape):
    # td_ease only affects the opt-in ION_TDCLIP experiment, which is absent
    # from the pinned default environment. Preserve its observation in evidence.
    return tuple(shape[k] for k in ('wave','code','cue','slot','option'))


def is_data(shape):
    return shape['code'] not in CONTROL_CODES


def covered(shape,inventory):
    for entry in inventory:
        if shape_key(shape)!=shape_key(entry):continue
        if not 0<=shape['frames']<=entry['maximum_frames']:continue
        if sum(n for _,n in shape['spans'])>entry['maximum_bits']:continue
        if len(shape['spans'])!=(shape['frames'] if is_data(shape) else 0):continue
        if all(pair in entry['spans'] for pair in shape['spans']):return True
    return False


def environment():return {k:v for k,v in os.environ.items() if not k.startswith('ION_')}


def manifest(out):
    rows=[]
    for line in (out/'manifest.tsv').read_text().splitlines():
        name,mode,seed,payload,bound=line.split('\t')
        rows.append(dict(id=name,mode=mode,seed=int(seed),payload=int(payload),bound=int(bound)))
    if not rows:raise ValueError('empty native TX inventory')
    return rows


def rx_key(out,name):
    """The waveform, code, cue, slot and stream option a planned transmission carries, from its wire record."""
    wave,code,_,extra,cue,_,slot=np.fromfile(out/(name+'.wire'),'<u8',count=7).tolist()
    return wave,code,cue,0 if slot==255 else slot,extra&255 if code in OPTION_CODES else 0


def selection(out,rows):
    """One native RX vector for each planned key: its first fresh fixture, the only capture kept."""
    first={}
    for row in rows:
        if row['seed']==0:first.setdefault(rx_key(out,row['id']),row['id'])
    return set(first.values())


def working(rows):
    """One batch's four f32 renders, on disk together until it is measured, from native duration bounds."""
    return tx_evidence.working([16*r['bound'] for r in rows],BATCH)


def reservation(rows,kept):
    """Bytes a TX run writes after its plan: each kept capture and one batch."""
    return sum(4*r['bound'] for r in rows if r['id'] in kept)+working(rows)+MARGIN


def plan(base,dest):subprocess.run([base['fixtures'],str(dest)],env=environment(),check=True,timeout=3600)


def render(out,base,first,end,dest):
    for program in (base['fixtures'],'render'),(base['reference'],):
        subprocess.run([*program,str(out),str(first),str(end),str(dest)],env=environment(),check=True,timeout=3600)


def rendered(out,base,rows,kept,dest):
    return tx_evidence.rendered(rows,lambda first,end:render(out,base,first,end,dest),lambda row:measure(dest,row,kept),'Ion',BATCH)


def measure(out,row,kept):
    """One fixture from its staged and ordinary renders, then all but a kept capture is dropped."""
    name=row['id']
    a=out/(name+'.ordinary.f32le');b=out/(name+'.staged.f32le')
    ac=out/(name+'.ordinary-cal.f32le');bc=out/(name+'.staged-cal.f32le');noted=out/(name+'.shape.json')
    raw_sha256=sha256(b)
    if sha256(a)!=raw_sha256 or sha256(ac)!=sha256(bc):raise ValueError('ordinary/Node renderer differs: '+name)
    x=np.fromfile(b,'<f4').astype('<f8');y=np.fromfile(bc,'<f4')
    if len(x)!=len(y) or not np.array_equal(x==0,y==0):raise ValueError('calibration changed timing or silence')
    if len(x)>row['bound']:raise ValueError('Ion keydown exceeds its native duration')
    expected=(x*(.12/math.sqrt(float(np.dot(x,x))/np.count_nonzero(x)))).astype('<f4')
    if not np.allclose(expected,y,rtol=2**-22,atol=0):raise ValueError('Ion complete-keydown scalar differs')
    shape,=json.loads(noted.read_text())
    record=dict(id=name,raw_sha256=raw_sha256,shape=shape,measured=burst_measurement(y.astype('<f8')))
    if name in kept:record['capture']=tx_evidence.capture(bc,format='f32le')
    for path in (a,b,ac,noted,*(() if name in kept else (bc,))):path.unlink()
    return record


def summarize(out,base,rows,records):
    modes={};bursts=[];shapes={};keys={}
    levels,options=map(int,(out/'inventory.txt').read_text().split())
    for row,record in zip(rows,records,strict=True):
        mode,seed,payload,shape,measured=row['mode'],row['seed'],row['payload'],record['shape'],record['measured']
        if abs(measured['level_db'])>.10:raise ValueError('achieved Ion level outside admission')
        key=shape_key(shape)
        entry=shapes.setdefault(key,shape|dict(maximum_frames=0,maximum_bits=0,spans=[]))
        entry['maximum_bits']=max(entry['maximum_bits'],sum(n for _,n in shape['spans']))
        entry['maximum_frames']=max(entry['maximum_frames'],shape['frames'])
        entry['spans']=sorted({tuple(v) for v in entry['spans']+shape['spans']})
        data=is_data(shape)
        fresh=payload if not shape['spans'] else payload*sum(start==0 for start,_ in shape['spans'])//len(shape['spans'])
        m=dict(id=mode,kind='data' if data else 'control',maximum_payload=payload,
            rate_ceiling_bps=max(1,math.ceil(fresh*8*48000/max(1,measured['samples']-9600))))
        if mode in modes and modes[mode]!=m:raise ValueError('seed changed native shape geometry')
        modes[mode]=m
        # The RX vectors were chosen from the plan; they must be exactly one per rendered shape.
        if seed==0 and keys.setdefault(rx_key(out,row['id']),key)!=key:raise ValueError('Ion RX vectors differ from the rendered shapes')
        if data or seed==0:
            bursts.append(dict(mode=mode,fixture_seed=seed,payload_bytes=payload,
                **({'capture':record['capture']} if 'capture' in record else {}),**measured))
    if len(set(keys.values()))!=len(keys):raise ValueError('Ion RX vectors differ from the rendered shapes')
    # Executed inventory checks, not a mode list inferred from a successful pair.
    codes={entry['code'] for entry in shapes.values()}
    if codes!=set(range(levels))|CONTROL_CODES|{61}:raise ValueError('incomplete native mode inventory')
    if {s['option'] for s in shapes.values() if s['code']==61}!=set(range(options)):
        raise ValueError('incomplete native stream inventory')
    for mode in modes:
        if {r['seed'] for r in rows if r['mode']==mode}!=set(range(4)):
            raise ValueError('missing independent payload/session fixtures')
    return dict(rig=rig('ion'),candidate_binding=base['binding'],calibration=CALIBRATION,modes=list(modes.values()),
        bursts=bursts,shapes=list(shapes.values()),ordinary_renderer_equal=True,complete_keydowns=True,
        environment='native defaults; no ION_* experiment overrides',
        inventory=dict(path=str((out/'manifest.tsv').resolve()),sha256=sha256(out/'manifest.tsv'),levels=levels,options=options))


def vectors(out,base,dest):
    """Each kept capture through the separately linked ordinary and staged native receivers."""
    for variant in ('ordinary','staged'):
        subprocess.run([base[variant+'_rx'],str(out),str(dest/(variant+'-rx.txt'))],env=environment(),check=True,timeout=24*3600)
    if sha256(dest/'ordinary-rx.txt')!=sha256(dest/'staged-rx.txt'):raise ValueError('ordinary/staged native decoder vectors differ')


def rx_receipt(out,base,kept):
    return dict(candidate_binding=base['binding'],vectors=len(kept),lead_s=RX_LEAD_S,
        captures=[dict(path=str((out/name).resolve()),sha256=sha256(out/name))
                  for name in ('rx-selection.txt','ordinary-rx.txt','staged-rx.txt')])


def listing(rows,kept):return ''.join(r['id']+'\n' for r in rows if r['id'] in kept)


def inspect(out,base):
    """Admission's TX summary: every fixture planned, rendered and measured again, equal to the journal, the kept captures and their RX vectors."""
    out=Path(out);rows=manifest(out);kept=set()
    def measured(dest):
        # The wire records are read only once they equal a fresh plan.
        kept.update(selection(out,rows));return rendered(out,base,rows,kept,dest)
    def received(dest):
        if (out/'rx-selection.txt').read_text()!=listing(rows,kept):raise ValueError('Ion RX selection differs')
        vectors(out,base,dest)
        for name in ('ordinary-rx.txt','staged-rx.txt'):
            if sha256(dest/name)!=sha256(out/name):raise ValueError('Ion kept RX differs')
        if json.loads((out/'rx.json').read_text())!=rx_receipt(out,base,kept):raise ValueError('Ion RX receipt differs')
    records=rederive(out,'Ion',[r['id'] for r in rows],working(rows)+MARGIN,lambda dest:plan(base,dest),
        measured,('.staged-cal.f32le',),received)
    return summarize(out,base,rows,records)


def run(out):
    base=validate();out=Path(out).resolve()
    if out.exists():raise ValueError(f'{out} already exists; tx writes a new directory')
    out.parent.mkdir(parents=True,exist_ok=True);plan(base,out)
    rows=manifest(out);kept=selection(out,rows);room(out,reservation(rows,kept),f'Ion TX reservation for {len(rows)} fixtures')
    result=summarize(out,base,rows,journal(out,rendered(out,base,rows,kept,out)))
    (out/'rx-selection.txt').write_text(listing(rows,kept));vectors(out,base,out)
    write_receipt(out/'tx.json',result)
    write_receipt(out/'rx.json',rx_receipt(out,base,kept))
    return result


if __name__=='__main__':run(sys.argv[1])
