# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Noise-free native-burst spectrum/level admission; never infer it from a run."""
import hashlib
import math
import platform
import sys
import numpy as np
from channel_filters import filter_receipt
from interop_sweep import digest

ESTIMATOR='tx-admission/1'
CLASSES={('ardop1',200):200,('ardop1',500):500,('vara',500):500,
         ('ardop1',1000):1000,('ardop1',2000):3000,('vara',2300):3000,('vara',2750):3000}


def minimum_band(power, spacing):
    """Minimum contiguous whole-bin band, lower-frequency tie break, O(n)."""
    total=math.fsum(power)
    if total<=0 or not np.isfinite(power).all() or np.any(power<0):raise ValueError('invalid spectrum')
    target=.99*total;lo=0;acc=0.;best=(len(power)+1,0,0)
    for hi,p in enumerate(power):
        acc+=p
        while lo<=hi and acc-power[lo]>=target:
            acc-=power[lo];lo+=1
        if acc>=target:best=min(best,(hi-lo+1,lo,hi+1))
    width,lo,hi=best
    return [lo*spacing,hi*spacing,width*spacing]


def burst_measurement(samples):
    x=np.asarray(samples,dtype='<f8')
    if x.ndim!=1 or not len(x) or not np.isfinite(x).all() or np.max(np.abs(x))>=1:
        raise ValueError('nonfinite or clipped native burst')
    active=int(np.count_nonzero(x))
    if not active:raise ValueError('zero native burst')
    power=float(np.dot(x,x))/active;rms=math.sqrt(power)
    guarded=np.pad(x,(480,480))
    n=1 << (max(65536,len(guarded))-1).bit_length()
    spectrum=np.abs(np.fft.rfft(guarded,n))**2
    spectrum[1:-1]*=2
    lo,hi,width=minimum_band(spectrum,48000/n)
    return dict(estimator=ESTIMATOR,fixture_sha256=hashlib.sha256(x.tobytes()).hexdigest(),
                samples=len(x),guard_samples=480,fft_length=n,window='rectangular',detrend=False,
                lower_hz=lo,upper_hz=hi,width_hz=width,active_samples=active,rms=rms,power=power,
                peak=float(np.max(np.abs(x))),clipping_count=0,level_db=20*math.log10(rms/.12))


def binding(descriptor,setting,modes):
    return dict(endpoint_sha256=digest(descriptor),setting_hz=setting,
                source_build_sha256=digest(descriptor.get('source_receipt')),
                adapter_sha256=digest(descriptor.get('worker')),platform=platform.platform(),
                python=platform.python_version(),host_surface=descriptor['surface'],
                enabled_modes_sha256=digest(modes),gain_policy=descriptor.get('calibration'),
                filter_policy=filter_receipt(),estimator=ESTIMATOR)


def validate_admission(receipt,descriptor,setting,protocol=None):
    """Return all blocked reasons; no missing receipt is created by preflight."""
    errors=[]
    if not receipt:return ['missing bandwidth/rate/feeder/calibration admission receipt']
    modes=receipt.get('modes',[])
    if receipt.get('schema')!='hfinterop.tx-admission/1':errors.append('admission schema differs')
    if receipt.get('binding')!=binding(descriptor,setting,modes):errors.append('stale admission binding')
    ids=[m['id'] for m in modes]
    if not modes or len(ids)!=len(set(ids)):errors.append('missing or duplicate enabled mode inventory')
    bursts=receipt.get('bursts',[])
    ceiling=CLASSES.get((protocol,setting),setting)
    for mode in modes:
        fixtures=[b for b in bursts if b.get('mode')==mode['id']]
        wanted=set(range(4)) if mode.get('kind')=='data' else {0}
        if {b.get('fixture_seed') for b in fixtures}!=wanted or len(fixtures)!=len(wanted):
            errors.append('incomplete mode coverage: '+mode['id'])
        if not 0<mode.get('rate_ceiling_bps',0)<=32768:errors.append('unproved supported-mode rate ceiling: '+mode['id'])
        for b in fixtures:
            if b.get('payload_bytes')!=mode.get('maximum_payload'):errors.append('maximum payload coverage: '+mode['id'])
    for b in bursts:
        if b.get('mode') not in ids:errors.append('uncovered mode in fixture')
        try:
            if (b['estimator']!=ESTIMATOR or b['guard_samples']!=480 or b['window']!='rectangular' or
                b['detrend'] or b['fft_length']<max(65536,b['samples']+960) or b['fft_length']&(b['fft_length']-1)):
                errors.append('spectrum estimator differs')
            if not (0<b['width_hz'] and b['width_hz']+2<=ceiling):errors.append('occupied bandwidth exceeds class')
            if not (b['active_samples']>0 and 0<b['peak']<1 and b['clipping_count']==0 and
                    math.isfinite(b['rms']) and abs(20*math.log10(b['rms']/.12))<=.10):
                errors.append('achieved active level outside admission')
            if len(b['fixture_sha256'])!=64:errors.append('missing fixture hash')
        except (KeyError,TypeError,ValueError):errors.append('incomplete spectrum/level fixture evidence')
    f=receipt.get('feeder',{})
    if (f.get('policy')!='saturation-feeder/1' or f.get('semantics')!='aggregate-host-pending-excludes-arq/1' or
        f.get('host_capacity',0)<8192 or f.get('native_storage_bound',0)<=0 or f.get('encoded_storage_bound',0)<=0 or
        f.get('fixed_copy_bound',0)<=0):errors.append('missing native capacity/free-space or fixed-storage evidence')
    rate=max((m.get('rate_ceiling_bps',0) for m in modes),default=0)
    if f.get('rate_ceiling_bps',0)<rate or f.get('largest_burst_bytes',4097)+rate*.01/8+256>4096:
        errors.append('low watermark does not cover maximum burst and one stage')
    if not all(f.get('tests',{}).get(k) is True for k in ('fastest_no_idle','partial_io','delayed_admission','stopped_retirement')):
        errors.append('incomplete feeder admission fixtures')
    if not receipt.get('controls_mapping'):errors.append('missing protocol controls semantic mapping')
    return sorted(set(errors))


def comparison_group(cell):
    r=cell['resolved'];admissions=r.get('throughput_admissions',[])
    errors=[]
    for evidence,descriptor in zip(admissions,r['endpoints']):
        errors.extend(validate_admission(evidence,descriptor,cell['bandwidth_hz'],cell['protocol']))
        if evidence:
            from interop_kit import sha256
            for burst in evidence.get('bursts',[]):
                guard=cell['channel']['signal_band_hz']
                if burst.get('lower_hz',-1)<guard[0] or burst.get('upper_hz',24001)>guard[1]:
                    errors.append('raw signal-band guard does not cover admitted occupied band')
                capture=burst.get('capture')
                if capture:
                    try:
                        if sha256(capture['path'])!=capture['sha256']:errors.append('fixture capture hash differs')
                    except OSError:errors.append('missing admission fixture capture')
    if len(admissions)!=2:errors.append('missing endpoint admissions')
    return dict(occupied_class_hz=CLASSES.get((cell['protocol'],cell['bandwidth_hz'])),
                surfaces=[e['surface'] for e in r['endpoints']],caller=cell['caller'],
                direction=r['directions'][0],series='self-pair' if cell['self_control'] else 'cross-pair'),sorted(set(errors))


def produce(manifest,descriptor,setting):
    """Measure existing marked fixture captures; never run a calibration campaign.

    The manifest declares the complete enabled inventory and source-derived
    rate/capacity evidence. Partial coverage stays a blocked receipt.
    """
    from pathlib import Path
    bursts=[]
    for fixture in manifest['fixtures']:
        if fixture.get('native_complete_burst') is not True:
            raise ValueError('a complete native-marked burst is required; no amplitude gating')
        path=Path(fixture['path'])
        if path.stat().st_size%8:raise ValueError('partial float64 native capture')
        samples=np.fromfile(path,dtype='<f8')
        row=burst_measurement(samples)
        row.update({k:fixture[k] for k in ('mode','fixture_seed','payload_bytes')})
        row['capture']=dict(path=str(path.resolve()),sha256=row['fixture_sha256'],bytes=path.stat().st_size)
        bursts.append(row)
    modes=manifest['modes']
    return dict(schema='hfinterop.tx-admission/1',binding=binding(descriptor,setting,modes),modes=modes,bursts=bursts,
                feeder=manifest['feeder'],controls_mapping=manifest['controls_mapping'],
                evidence=manifest.get('evidence',{}))


def main(argv):
    import argparse,json
    from pathlib import Path
    from sweep_backends import resolve
    from interop_sweep import exclusive_json
    p=argparse.ArgumentParser(description='Measure existing complete native TX fixtures into a private admission receipt.')
    p.add_argument('--protocol',choices=('vara','ardop1'),required=True)
    p.add_argument('--kit',required=True);p.add_argument('--bandwidth',type=int,required=True)
    p.add_argument('--surface',default='adapter-default');p.add_argument('--manifest',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    args=p.parse_args(argv)
    descriptor=resolve(args.protocol,args.kit,args.surface)
    receipt=produce(json.loads(args.manifest.read_text()),descriptor,args.bandwidth)
    blocked=validate_admission(receipt,descriptor,args.bandwidth,args.protocol)
    exclusive_json(args.out,receipt)
    print(json.dumps(dict(receipt=str(args.out),blocked_reasons=blocked)))
    return 2 if blocked else 0
