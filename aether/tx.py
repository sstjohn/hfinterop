# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Complete native bursts, separately linked reference and shared spectrum estimator, measured in bounded batches."""
import itertools
import json
import math
from pathlib import Path
import re
import subprocess
import numpy as np
from aether.build import source,validate
from interop_kit import sha256,write_receipt
from throughput_admission import burst_measurement
import tx_evidence
from tx_evidence import BATCH,MARGIN,journal,rederive,room

SETTINGS=(500,2300)

CALIBRATION=dict(policy='complete-keydown-active-rms-012/1',target_rms=.12,
    active_mask='native full keydown excluding exact zero samples',gain='one scalar per complete native keydown')


def frame_key(f):return tuple(f[k] for k in ('control','mode','rv','floor','follows'))


# A train's audio is its frames' basebands joined through one audio chain; qualification
# proves it is the sum of each frame rendered alone (COMPOSITION), so a frame measured in any
# fixture is measured in every train, and the train's length pins the composition.
COMPOSITION=dict(rule='frames joined end to end through one audio chain: samples = resample x (sum of frame basebands + chain tail)',
    superposition='whole-train audio equals the sum of each frame rendered alone at its own offset',
    tolerance_relative_to_peak=1e-6,level_bound_db=.10)


def covered(row,inventory):
    shapes={frame_key(s):s for s in inventory['frames']};samples=inventory['tail_samples']
    for f in row['frames']:
        s=shapes.get(frame_key(f))
        if s is None or not 0<f['bytes']<=s['bytes']:return False
        samples+=s['samples']
    return bool(row['frames']) and row['samples']==samples


def declared_rvs():
    """The redundancy versions the pinned engine sends a data frame at: its RV_SEQUENCE."""
    text=(source(offline=True)/'core/aether-link/src/granted.rs').read_text()
    found=re.search(r'^const RV_SEQUENCE: \[u8; \d+\] = \[([\d, ]+)\];',text,re.M)
    if found is None:raise ValueError('pinned Aether source declares no RV_SEQUENCE')
    return sorted({int(v) for v in found[1].split(',')})


def expected_ids(sessions):
    """Every fixture id over each air's rungs and its largest session's data frame limit."""
    rows=set()
    # The fixture generator omits trains longer than the native keydown budget.
    # The retained inventory records those omissions and their native durations.
    for session in sessions:
        bw=session['bw']
        for mode,rv,count,control,seed in itertools.product(range(session['rungs']),session['rvs'],
                range(1,session['max_data']+1),range(session['controls']),range(4)):
            rows.add(f'{bw}-{mode}-{rv}-{count}-{control}-{seed}')
        for floor,seed in itertools.product(('false','true'),range(4)):
            rows.add(f'{bw}-control-{floor}-{seed}')
        rows.update(f'{bw}-connect-{seed}' for seed in range(4))
    return rows


def verify_inventory(out):
    catalog=json.loads((out/'catalog.json').read_text())
    sessions=json.loads((out/'sessions.json').read_text())
    if ([r['bw'] for r in catalog]!=list(SETTINGS) or [r['bw'] for r in sessions]!=list(SETTINGS) or
            any(len(r['rungs'])!=s['rungs'] for r,s in zip(catalog,sessions))):
        raise ValueError('Aether native table inventory differs')
    declared=declared_rvs()
    if any(s['rvs']!=declared for s in sessions):
        raise ValueError('Aether TX inventory redundancy versions differ from the pinned RV_SEQUENCE')
    tables={r['bw']:r for r in catalog};expected=set();omitted=set()
    for name in expected_ids(sessions):
        parts=name.split('-');bw=int(parts[0]);table=tables[bw]
        if parts[1] in ('control','connect'):expected.add(name);continue
        mode,rv,count,control,seed=map(int,parts[1:])
        seconds=count*table['rungs'][mode]['seconds']+(table['controls'][control-1] if control else 0)
        (omitted if seconds>29.0 else expected).add(name)
    if set(json.loads((out/'omitted.json').read_text()))!=omitted:raise ValueError('Aether native duration omissions differ')
    rows=json.loads((out/'manifest.json').read_text());ids=[r['id'] for r in rows]
    if len(ids)!=len(expected) or set(ids)!=expected:raise ValueError('incomplete Aether TX inventory')
    for row in rows:
        parts=row['id'].split('-');bw=int(parts[0]);frames=row['frames']
        if row['bw']!=bw or row['seed']!=int(parts[-1]):raise ValueError('Aether fixture identity differs')
        if parts[1]=='control':
            wanted=[dict(control=True,mode=0,rv=0,floor=parts[2]=='true',follows=0,bytes=7)]
        elif parts[1]=='connect':
            wanted=[dict(control=False,mode=mode,rv=0,floor=False,follows=follows,bytes=tables[bw]['rungs'][mode]['bytes'])
                    for mode,follows in zip(tables[bw]['connect'],(1,0))]
        else:
            mode,rv,count,control,seed=map(int,parts[1:]);wanted=[]
            if control:wanted.append(dict(control=True,mode=0,rv=0,floor=control==2,follows=0,bytes=7))
            wanted += [dict(control=False,mode=mode,rv=rv,floor=False,follows=min(count-i-1,3),
                bytes=tables[bw]['rungs'][mode]['bytes']) for i in range(count)]
        actual=[{k:v for k,v in f.items() if k!='payload'}|dict(bytes=len(f['payload'])) for f in frames]
        if actual!=wanted:raise ValueError('Aether maximum native burst geometry differs')
    return rows,tables


def samples(row,table):return (sum(row['baseband'])+table['tail'])*table['resample']


def working(rows,tables):
    """One batch's four f32 renders, on disk together until the batch is measured."""
    return tx_evidence.working([16*samples(r,tables[r['bw']]) for r in rows],BATCH)


def reservation(rows,tables):
    """Bytes a TX run writes after its plan: each kept capture and one batch."""
    return sum(4*samples(r,tables[r['bw']]) for r in rows if r['seed']==0)+working(rows,tables)+MARGIN


def render(out,base,first,end,dest):
    subprocess.run([base['fixtures'],'render',str(out),str(first),str(end),str(dest)],check=True,timeout=3600)
    subprocess.run([base['python'],'-I','-B',str(Path(__file__).parents[1]/'single_impl/reference_driver.py'),
        base['reference'],str(out),str(first),str(end),str(dest)],cwd=dest,check=True,timeout=3600)


def generate(base,dest):
    subprocess.run([base['fixtures'],'tx',str(dest)],check=True,timeout=3600)
    subprocess.run([base['fixtures'],'compose',str(dest)],check=True,timeout=3600)


def rendered(out,base,rows,tables,dest):
    """Every planned fixture rendered by both builds into `dest` and measured, a batch at a time."""
    def batch(first,end):
        render(out,base,first,end,dest)
        if (dest/'ordinary-catalog.json').read_bytes()!=(out/'catalog.json').read_bytes():
            raise ValueError('Aether ordinary/staged native tables differ')
    return tx_evidence.rendered(rows,batch,lambda row:measure(dest,row,tables[row['bw']]),'Aether',BATCH)


def capture(path):return tx_evidence.capture(path,format='f32le')


def measure(out,row,table):
    """One fixture from its staged and ordinary renders, then all but the capture the receiver read is dropped."""
    name=row['id']
    a=out/(name+'.ordinary.f32le');b=out/(name+'.staged.f32le')
    ac=out/(name+'.ordinary-cal.f32le');bc=out/(name+'.cal.f32le')
    raw_sha256=sha256(b)
    if sha256(a)!=raw_sha256 or sha256(ac)!=sha256(bc):raise ValueError('Aether native renderer differs')
    raw=np.fromfile(b,dtype='<f4').astype('<f8');x=np.fromfile(bc,dtype='<f4').astype('<f8')
    active=np.count_nonzero(raw)
    if not active or len(raw)!=len(x) or not np.isfinite(raw).all():raise ValueError('Aether native finite burst required')
    expected=(raw*(.12/math.sqrt(float(np.dot(raw,raw))/active))).astype('<f4')
    if not np.array_equal(raw==0,x==0) or not np.allclose(expected,x,rtol=2**-22,atol=0):
        raise ValueError('Aether complete-burst scalar differs')
    if len(x)!=samples(row,table):raise ValueError('Aether train composition differs')
    record=dict(id=name,raw_sha256=raw_sha256,measured=burst_measurement(x))
    if row['seed']==0:
        received(out,name);record['capture']=capture(bc)
    for path in (a,b,ac,*(() if row['seed']==0 else (bc,))):path.unlink()
    return record


def received(out,name):
    ar=out/(name+'.ordinary-rx.json');br=out/(name+'.rx.json')
    if sha256(ar)!=sha256(br):raise ValueError('Aether ordinary/staged native RX differs')
    if not json.loads(br.read_text()):raise ValueError('Aether native receive fixture found no frames')


def inspect(out,base):
    """Admission's TX summary: every fixture rendered and measured again, equal to the journal and the kept captures."""
    out=Path(out);manifest,tables=verify_inventory(out)
    if (out/'catalog.json').read_bytes()!=(out/'ordinary-catalog.json').read_bytes():
        raise ValueError('Aether ordinary/staged native tables differ')
    records=rederive(out,'Aether',[r['id'] for r in manifest],working(manifest,tables)+MARGIN,
        lambda dest:generate(base,dest),lambda dest:rendered(out,base,manifest,tables,dest),
        ('.cal.f32le','.rx.json','.ordinary-rx.json'))
    return summarize(out,base,manifest,tables,records)


def summarize(out,base,manifest,tables,records):
    results={bw:dict(modes=[],bursts=[]) for bw in tables};shapes={bw:{} for bw in tables};bands={bw:{} for bw in tables}
    for row,record in zip(manifest,records,strict=True):
        name=row['id'];bw=row['bw'];frames=row['frames'];seed=row['seed'];measured=record['measured']
        if abs(measured['level_db'])>.10:raise ValueError('Aether achieved level differs')
        geometry=[{k:v for k,v in f.items() if k!='payload'}|dict(bytes=len(f['payload'])) for f in frames]
        table=tables[bw]
        if measured['samples']!=samples(row,table):raise ValueError('Aether train composition differs')
        for frame,length in zip(geometry,row['baseband'],strict=True):
            key=frame_key(frame);shape=shapes[bw].setdefault(key,frame|dict(samples=length*table['resample']))
            if shape['samples']!=length*table['resample']:raise ValueError('Aether frame length differs')
            shape['bytes']=max(shape['bytes'],frame['bytes'])
            lo,hi,width=bands[bw].get(key,(math.inf,-math.inf,0))
            bands[bw][key]=(min(lo,measured['lower_hz']),max(hi,measured['upper_hz']),max(width,measured['width_hz']))
        mode=name.rsplit('-',1)[0];data=any(not f['control'] for f in frames)
        payload=sum(len(f['payload']) for f in frames if not f['control']) if data else 7
        rate=max(1,math.ceil(payload*8*48000/measured['samples']))
        if seed==0:results[bw]['modes'].append(dict(id=mode,kind='data' if data else 'control',maximum_payload=payload,rate_ceiling_bps=rate))
        if data or seed==0:
            results[bw]['bursts'].append(measured|dict(mode=mode,fixture_seed=seed,payload_bytes=payload)|
                ({'capture':record['capture']} if seed==0 else {}))
    for bw,rows in results.items():
        rows['shapes']=dict(frames=list(shapes[bw].values()),tail_samples=tables[bw]['tail']*tables[bw]['resample'])
        if {s['mode'] for s in rows['shapes']['frames'] if not s['control']}!=set(range(len(tables[bw]['rungs']))):
            raise ValueError('Aether missing enabled rungs')
    return dict(candidate_binding=base['binding'],calibration=CALIBRATION,settings=results,
                composition=verify_composition(out,{bw:r['shapes'] for bw,r in results.items()},bands),
                reference_scope='separately linked pristine native HfAir renderer and receiver; identical complete bursts')


def verify_composition(out,inventories,bands):
    trains=[]
    for row in json.loads((out/'compose.json').read_text()):
        bw=row['bw'];frames=[{k:v for k,v in f.items() if k!='payload'}|dict(bytes=len(f['payload'])) for f in row['frames']]
        if not covered(dict(frames=frames,samples=row['samples']),inventories[bw]):raise ValueError('Aether composition sample uncovered')
        error=row['max_abs_error']/row['peak']
        if not error<=COMPOSITION['tolerance_relative_to_peak']:raise ValueError('Aether train is not the sum of its frames')
        x=np.fromfile(out/(row['id']+'.cal.f32le'),dtype='<f4').astype('<f8')
        if len(x)!=row['samples']:raise ValueError('Aether composition capture differs')
        measured=burst_measurement(x);lo,hi,width=zip(*(bands[bw][frame_key(f)] for f in frames))
        if (abs(measured['level_db'])>COMPOSITION['level_bound_db'] or measured['lower_hz']<min(lo) or
            measured['upper_hz']>max(hi) or measured['width_hz']>max(width)):
            raise ValueError('Aether mixed train outside its frames\' measured level or band')
        trains.append(dict(id=row['id'],bw=bw,kind=row['kind'],frames=frames,samples=row['samples'],relative_error=error,
            level_db=measured['level_db'],lower_hz=measured['lower_hz'],upper_hz=measured['upper_hz'],width_hz=measured['width_hz']))
    for bw in inventories:
        if {t['kind'] for t in trains if t['bw']==bw}!={'probe','retransmission','floor','connect'}:
            raise ValueError('incomplete Aether composition sample')
    return COMPOSITION|dict(trains=trains,max_relative_error=max(t['relative_error'] for t in trains))


def run(out):
    base=validate();out=Path(out).resolve()
    subprocess.run([base['fixtures'],'tx',str(out)],check=True,timeout=3600)
    rows,tables=verify_inventory(out);room(out,reservation(rows,tables),'Aether TX reservation')
    records=journal(out,rendered(out,base,rows,tables,out))
    subprocess.run([base['fixtures'],'compose',str(out)],check=True,timeout=3600)
    result=summarize(out,base,rows,tables,records);write_receipt(out/'tx.json',result);return result
