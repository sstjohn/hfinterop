# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Independent ordinary/Node complete-keydown comparisons and measured level."""
import json
import math
import os
import shutil
from pathlib import Path
import subprocess
import sys
import numpy as np
from interop_kit import rig,sha256,write_receipt
from ion.build import validate
from throughput_admission import burst_measurement

CALIBRATION=dict(policy='native-complete-keydown-rms-012/1',active_mask='exact nonzero native samples',
                 target_rms=.12,placement='after native Node poll; before playback; one scalar; float32')


def shape_key(shape):
    # td_ease only affects the opt-in ION_TDCLIP experiment, which is absent
    # from the pinned default environment. Preserve its observation in evidence.
    return tuple(shape[k] for k in ('wave','code','cue','slot','option'))


def covered(shape,inventory):
    for entry in inventory:
        if shape_key(shape)!=shape_key(entry):continue
        if not 0<=shape['frames']<=entry['maximum_frames']:continue
        if sum(n for _,n in shape['spans'])>entry['maximum_bits']:continue
        if len(shape['spans'])!=(shape['frames'] if shape['code']<17 or shape['code']==61 else 0):continue
        if all(pair in entry['spans'] for pair in shape['spans']):return True
    return False


def inspect(out,base):
    modes={};bursts=[];captures=[];shapes={}
    rows=(out/'manifest.tsv').read_text().splitlines()
    if not rows:raise ValueError('empty native TX inventory')
    for line in rows:
        name,mode,seed,payload,raw=line.split('\t');seed=int(seed);payload=int(payload)
        a=out/(name+'.ordinary.f32le');b=out/(name+'.staged.f32le')
        ac=out/(name+'.ordinary-cal.f32le');bc=out/(name+'.staged-cal.f32le')
        if sha256(a)!=sha256(b) or sha256(ac)!=sha256(bc):raise ValueError('ordinary/Node renderer differs: '+name)
        x=np.fromfile(a,'<f4');y=np.fromfile(bc,'<f4')
        if len(x)!=len(y) or not np.array_equal(x==0,y==0):raise ValueError('calibration changed timing or silence')
        measured=burst_measurement(y.astype('<f8'))
        if abs(measured['level_db'])>.10:raise ValueError('achieved Ion level outside admission')
        shape,=json.loads(raw)
        key=shape_key(shape)
        entry=shapes.setdefault(key,shape|dict(maximum_frames=0,maximum_bits=0,spans=[]))
        entry['maximum_bits']=max(entry['maximum_bits'],sum(n for _,n in shape['spans']))
        entry['maximum_frames']=max(entry['maximum_frames'],shape['frames'])
        entry['spans']=sorted({tuple(v) for v in entry['spans']+shape['spans']})
        is_data=shape['code']<17 or shape['code']==61
        fresh=payload if not shape['spans'] else payload*sum(start==0 for start,_ in shape['spans'])//len(shape['spans'])
        m=dict(id=mode,kind='data' if is_data else 'control',maximum_payload=payload,
            rate_ceiling_bps=max(1,math.ceil(fresh*8*48000/max(1,len(x)-9600))))
        if mode in modes and modes[mode]!=m:raise ValueError('seed changed native shape geometry')
        modes[mode]=m
        capture=dict(path=str(bc.resolve()),sha256=sha256(bc),format='f32le')
        captures.append(dict(name=name,mode=mode,fixture_seed=seed,shape=shape,
            native_renderer_equal=True,ordinary=dict(path=str(a.resolve()),sha256=sha256(a)),
            staged=dict(path=str(b.resolve()),sha256=sha256(b)),calibrated=capture,
            ordinary_calibrated=dict(path=str(ac.resolve()),sha256=sha256(ac)),
            wire=dict(path=str((out/(name+'.wire')).resolve()),sha256=sha256(out/(name+'.wire')))))
        if is_data or seed==0:
            bursts.append(dict(mode=mode,fixture_seed=seed,payload_bytes=payload,capture=capture,**measured))
    # Executed inventory checks, not a mode list inferred from a successful pair.
    codes={entry['code'] for entry in shapes.values()}
    if codes!=set(range(17))|{60,61,62,63}:raise ValueError('incomplete native mode inventory')
    if {s['option'] for s in shapes.values() if s['code']==61}!=set(range(11)):
        raise ValueError('incomplete native stream inventory')
    for mode in modes:
        if {c['fixture_seed'] for c in captures if c['mode']==mode}!=set(range(4)):
            raise ValueError('missing independent payload/session fixtures')
    result=dict(rig=rig('ion'),candidate_binding=base['binding'],calibration=CALIBRATION,modes=list(modes.values()),
        bursts=bursts,captures=captures,shapes=list(shapes.values()),
        ordinary_renderer_equal=True,complete_keydowns=True,
        environment='native defaults; no ION_* experiment overrides',
        inventory=dict(path=str((out/'manifest.tsv').resolve()),sha256=sha256(out/'manifest.tsv')))
    write_receipt(out/'tx.json',result)
    return result


def run(out):
    base=validate();out=Path(out).resolve()
    env={k:v for k,v in os.environ.items() if not k.startswith('ION_')}
    count,reservation=map(int,subprocess.check_output([base['fixtures'],str(out),'--plan'],env=env,timeout=600).split())
    # Leave the full replay and 44-cell repeated campaign reservation available.
    total=reservation+100*1024**3
    if total>400*1024**3 or total>shutil.disk_usage(out.parent).free:
        raise ValueError(f'Ion complete inventory needs {total} free reserved bytes ({count} fixtures)')
    write_receipt(out.parent/'tx-reservation.json',dict(fixtures=count,tx_bytes=reservation,total_bytes=total))
    subprocess.run([base['fixtures'],str(out)],env=env,check=True,timeout=24*3600)
    subprocess.run([base['reference'],str(out)],env=env,check=True,timeout=24*3600)
    result=inspect(out,base)
    # One native RX vector for every waveform/code/slot/cue/stream option.
    # Select the first complete fresh vector; HARQ soft-combining behavior is
    # remains the unchanged native station implementation.
    selected={}
    for c in result['captures']:
        if c['fixture_seed']==0:selected.setdefault(shape_key(c['shape']),c['name'])
    (out/'rx-selection.txt').write_text('\n'.join(selected.values())+'\n')
    for variant in ('ordinary','staged'):
        subprocess.run([base[variant+'_rx'],str(out),str(out/(variant+'-rx.txt'))],
            env=env,check=True,timeout=24*3600)
    if sha256(out/'ordinary-rx.txt')!=sha256(out/'staged-rx.txt'):
        raise ValueError('ordinary/staged native decoder vectors differ')
    write_receipt(out/'rx.json',dict(candidate_binding=base['binding'],vectors=len(selected),
        captures=[dict(path=str((out/name).resolve()),sha256=sha256(out/name))
                  for name in ('rx-selection.txt','ordinary-rx.txt','staged-rx.txt')]))
    return result


if __name__=='__main__':run(sys.argv[1])
