# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Noise-free native-burst spectrum facts and level/flow admission receipts."""
import hashlib
import math
import platform
import sys
import numpy as np
from channel_filters import filter_receipt
from interop_sweep import digest
from throughput_workload import HIGH
from throughput_demand import validate as validate_demand, maximum as round_maximum

ESTIMATOR='tx-admission/1'
LEGACY_SCHEMA='hfinterop.tx-admission/1'
SCHEMA='hfinterop.tx-admission/2'
LEVEL_POLICY='fixed-setting-pep-ceiling-050/1'
# WHY: 0.5 leaves nearly 6 dB of bus headroom; even +0.10 dB stays below 0.506.
PEAK_TARGET=.5
LEVEL_TOLERANCE_DB=.10
from occupied_classes import CLASSES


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


def binding(descriptor,setting,modes, schema=LEGACY_SCHEMA):
    result = dict(endpoint_sha256=digest(descriptor),setting_hz=setting,
                setting_identity=descriptor.get('setting_identity', str(setting)),
                source_build_sha256=digest(descriptor.get('source_receipt')),
                adapter_sha256=digest(descriptor.get('worker')),platform=platform.platform(),
                python=platform.python_version(),host_surface=descriptor['surface'],
                enabled_modes_sha256=digest(modes),gain_policy=descriptor.get('calibration'),
                filter_policy=filter_receipt(),estimator=ESTIMATOR)
    if schema != LEGACY_SCHEMA:
        result['admission_contract'] = schema
    return result


def setting_level_errors(calibration, modes, bursts, setting):
    """Freeze the scalar from the loudest complete burst in the setting."""
    from pathlib import Path
    from interop_kit import sha256
    try:
        c = calibration
        kinds = {m['id']: m['kind'] for m in modes}
        if c['policy'] != LEVEL_POLICY or c['setting_hz'] != setting or c['peak_target'] != PEAK_TARGET:
            raise ValueError('policy')
        gain = c['gain']
        if not math.isfinite(gain) or gain <= 0 or any(b['gain'] != gain for b in bursts):
            raise ValueError('gain')
        refs = c['references']
        keys = [(r['mode'], r['fixture_seed']) for r in refs]
        if len(set(keys)) != len(keys) or set(keys) != {(b['mode'], b['fixture_seed']) for b in bursts}:
            raise ValueError('calibration coverage')
        peaks = []
        for ref in refs:
            if kinds[ref['mode']] not in ('data', 'control'):
                raise ValueError('native classification')
            path = Path(ref['capture']['path'])
            if path.stat().st_size != ref['capture']['bytes'] or path.stat().st_size % 8:
                raise ValueError('capture size')
            if sha256(path) != ref['capture']['sha256']:
                raise ValueError('capture hash')
            peaks.append(calibration_peak(np.fromfile(path, dtype='<f8')))
        if not math.isclose(gain * max(peaks), PEAK_TARGET, rel_tol=1e-12):
            raise ValueError('peak calibration')
    except (KeyError, TypeError, ValueError, OSError):
        return ['missing or inconsistent frozen setting peak gain']
    return []


def calibration_peak(samples):
    """Unity-gain converter output precedes the bus scalar and may exceed unity."""
    x = np.asarray(samples, dtype='<f8')
    if x.ndim != 1 or not len(x) or not np.isfinite(x).all():
        raise ValueError('invalid calibration capture')
    peak = float(np.max(np.abs(x)))
    if peak <= 0:
        raise ValueError('zero calibration capture')
    return peak


def pep_ceiling_errors(bursts):
    """Only the setting's loudest frame must reach the target."""
    try:
        peaks = [b['peak'] for b in bursts]
        if not peaks or any(not math.isfinite(p) or not 0 < p < 1 for p in peaks):
            raise ValueError('invalid peak')
        if abs(20*math.log10(max(peaks)/PEAK_TARGET)) > LEVEL_TOLERANCE_DB:
            raise ValueError('PEP ceiling')
    except (KeyError, TypeError, ValueError):
        return ['achieved PEP ceiling outside admission']
    return []


def validate_admission(receipt,descriptor,setting,protocol=None,*,evidence_cache=None,compression=None,demand=True):
    """Return all blocked reasons; no missing receipt is created by preflight.

    Without `demand` the native round demand verdict is left to the throughput cell that relies on it."""
    errors=[]
    if protocol in ('pactor1', 'pactor2', 'pactor3', 'pactor4'):
        from shrike.contracts import require_shared_feeder
        try:
            # The shared native round demand gate below checks the capture through this endpoint.
            require_shared_feeder()
            from shrike.qualification import admission_evidence_errors
            errors.extend(admission_evidence_errors(receipt, descriptor, evidence_cache=evidence_cache))
        except (ImportError, RuntimeError) as exc:
            errors.append(str(exc))
    if not receipt:return ['missing bandwidth/rate/feeder/calibration admission receipt']
    modes=receipt.get('modes',[])
    schema=receipt.get('schema')
    if schema not in (LEGACY_SCHEMA, SCHEMA):errors.append('admission schema differs')
    if receipt.get('binding')!=binding(descriptor,setting,modes,schema):errors.append('stale admission binding')
    ids=[m['id'] for m in modes]
    if not modes or len(ids)!=len(set(ids)):errors.append('missing or duplicate enabled mode inventory')
    bursts=receipt.get('bursts',[])
    kinds={m['id']: m.get('kind') for m in modes}
    if schema == SCHEMA:
        if any(kind not in ('data', 'control') for kind in kinds.values()):
            errors.append('missing native frame classification')
        errors.extend(setting_level_errors(descriptor.get('calibration'), modes, bursts, setting))
        errors.extend(pep_ceiling_errors(bursts))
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
            if not (math.isfinite(b['width_hz']) and 0<b['width_hz']):
                errors.append('invalid occupied bandwidth measurement')
            if not (b['active_samples']>0 and 0<b['peak']<1 and b['clipping_count']==0 and
                    math.isfinite(b['rms']) and b['rms']>0 and
                    (schema == SCHEMA or abs(20*math.log10(b['rms']/.12))<=.10)):
                errors.append('invalid PEP capture level' if schema == SCHEMA
                              else 'achieved active level outside admission')
            if schema == SCHEMA and not math.isclose(b['level_db'], 20*math.log10(b['rms']/.12), abs_tol=1e-12):
                errors.append('missing or inconsistent recorded level offset')
            if schema == SCHEMA and not math.isclose(b['peak_db'], 20*math.log10(b['peak']/PEAK_TARGET), abs_tol=1e-12):
                errors.append('missing or inconsistent recorded peak offset')
            if schema == SCHEMA and not math.isclose(b['peak_shortfall_db'], max(0., -b['peak_db']), abs_tol=1e-12):
                errors.append('missing or inconsistent recorded peak shortfall')
            if len(b['fixture_sha256'])!=64:errors.append('missing fixture hash')
        except (KeyError,TypeError,ValueError):errors.append('incomplete spectrum/level fixture evidence')
    f=receipt.get('feeder',{})
    if (f.get('policy')!='saturation-feeder/2' or f.get('semantics')!='aggregate-host-pending-excludes-arq/1' or
        f.get('host_capacity',0)<HIGH or f.get('native_storage_bound',0)<=0 or f.get('encoded_storage_bound',0)<=0 or
        f.get('fixed_copy_bound',0)<=0):errors.append('missing native capacity/free-space or fixed-storage evidence')
    if demand:errors.extend(validate_demand(receipt, descriptor, setting, protocol, compression))
    rate=max((m.get('rate_ceiling_bps',0) for m in modes),default=0)
    if f.get('rate_ceiling_bps',0)<rate:
        errors.append('feeder rate ceiling does not cover enabled modes')
    if max(f.get('largest_burst_bytes',HIGH+1),(round_maximum(receipt) or HIGH+1) if demand else 0)>HIGH:
        errors.append('host high limit does not cover maximum native round')
    if not all(f.get('tests',{}).get(k) is True for k in ('fastest_no_idle','partial_io','delayed_admission','stopped_retirement')):
        errors.append('incomplete feeder admission fixtures')
    if not receipt.get('controls_mapping'):errors.append('missing protocol controls semantic mapping')
    return sorted(set(errors))


def occupied_bandwidth(admissions):
    """Maximum enabled-burst fixture width, never a nominal setting or run FFT.

    The 2 Hz integration margin is retained separately from measured width.
    Missing/invalid evidence stays unknown; admission validates completeness.
    """
    widths=[]
    for receipt in admissions:
        values=[b.get('width_hz') for b in (receipt or {}).get('bursts',[])]
        valid=bool(values) and all(type(v) in (int,float) and math.isfinite(v) and 0<v for v in values)
        widths.append(max(values) if valid else None)
    maximum=max(widths) if len(widths)==2 and all(v is not None for v in widths) else None
    return dict(occupied_bandwidth_hz=maximum,
                occupied_bandwidth_with_margin_hz=maximum+2 if maximum is not None else None,
                endpoint_occupied_bandwidth_hz=widths,
                bandwidth_basis='maximum-enabled-burst-fixtures/1')


def occupied_class(protocol,setting,facts):
    """Preserve sound nominal groups; wider evidence moves groups, never drops."""
    nominal=CLASSES.get((protocol,setting))
    width=facts['occupied_bandwidth_with_margin_hz']
    if width is None:return nominal
    if nominal is not None and width<=nominal:return nominal
    return next((ceiling for ceiling in sorted(set(CLASSES.values())) if width<=ceiling),width)


def measured_signal_guard(channel,admissions):
    """Expand the raw guard to include all measured edges plus 1 Hz each side."""
    lo,hi=channel['signal_band_hz']
    for receipt in admissions:
        for b in (receipt or {}).get('bursts',[]):
            lower,upper=b.get('lower_hz'),b.get('upper_hz')
            if (type(lower) in (int,float) and type(upper) in (int,float) and
                math.isfinite(lower) and math.isfinite(upper) and 0<=lower<upper):
                lo=min(lo,lower-1);hi=max(hi,upper+1)
    return [lo,hi]


def comparison_group(cell,*,evidence_cache=None):
    r=cell['resolved'];admissions=r.get('throughput_admissions',[])
    errors=[]
    for evidence,descriptor in zip(admissions,r['endpoints']):
        errors.extend(validate_admission(evidence,descriptor,cell['bandwidth_hz'],cell['protocol'],evidence_cache=evidence_cache,
                                         compression=r['native_controls']['compression']))
        if evidence:
            from interop_kit import sha256
            for burst in evidence.get('bursts',[]):
                for channel in (cell['channel'],cell.get('reverse_channel')):
                    if channel is None:continue
                    guard=channel['signal_band_hz']
                    if burst.get('lower_hz',-1)<guard[0] or burst.get('upper_hz',24001)>guard[1]:
                        errors.append('raw signal-band guard does not cover measured occupied band')
                capture=burst.get('capture')
                if capture:
                    try:
                        if (evidence_cache.sha256(capture['path']) if evidence_cache is not None else sha256(capture['path']))!=capture['sha256']:errors.append('fixture capture hash differs')
                    except OSError:errors.append('missing admission fixture capture')
    if len(admissions)!=2:errors.append('missing endpoint admissions')
    return dict(occupied_class_hz=occupied_class(cell['protocol'],cell['bandwidth_hz'],occupied_bandwidth(admissions)),
                surfaces=[e['surface'] for e in r['endpoints']],caller=cell['caller'],
                direction=r['directions'][0],series='self-pair' if cell['self_control'] else 'cross-pair',
                **({'audio_faults':cell['audio_faults']['declared']} if 'audio_faults' in cell else {}),
                **({'front_end':cell['front_end']} if 'front_end' in cell else {}),
                **({'realtime':r['realtime']} if 'realtime' in r else {})),sorted(set(errors))


def qualified(admissions,descriptor,settings):
    """Raise on any admission error but native round demand, which each throughput cell checks itself."""
    for bw in settings:
        errors=validate_admission(admissions[str(bw)],descriptor,bw,demand=False)
        if errors:raise ValueError('; '.join(errors))


def produce(manifest,descriptor,setting):
    """Measure existing marked fixture captures; never run a calibration campaign.

    The manifest declares the complete enabled inventory and source-derived
    rate/capacity evidence. Partial coverage stays a blocked receipt.
    """
    from pathlib import Path
    if descriptor.get('worker', {}).get('kind') == 'ardop-pipe':
        errors = validate_demand(manifest, descriptor, setting, 'ardop1')
        if errors:
            raise ValueError('; '.join(sorted(set(errors))))
    schema=manifest.get('schema', LEGACY_SCHEMA)
    if schema not in (LEGACY_SCHEMA, SCHEMA):raise ValueError('admission schema differs')
    bursts=[]
    for fixture in manifest['fixtures']:
        if fixture.get('native_complete_burst') is not True:
            raise ValueError('a complete native-marked burst is required; no amplitude gating')
        path=Path(fixture['path'])
        if path.stat().st_size%8:raise ValueError('partial float64 native capture')
        samples=np.fromfile(path,dtype='<f8')
        row=burst_measurement(samples)
        row.update({k:fixture[k] for k in ('mode','fixture_seed','payload_bytes')})
        if schema == SCHEMA:
            row['gain']=fixture['gain']
            row['peak_db']=20*math.log10(row['peak']/PEAK_TARGET)
            row['peak_shortfall_db']=max(0., -row['peak_db'])
        row['capture']=dict(path=str(path.resolve()),sha256=row['fixture_sha256'],bytes=path.stat().st_size)
        bursts.append(row)
    modes=manifest['modes']
    return dict(schema=schema,binding=binding(descriptor,setting,modes,schema),modes=modes,bursts=bursts,
                feeder=manifest['feeder'],controls_mapping=manifest['controls_mapping'],
                evidence=manifest.get('evidence',{}))


def main(argv):
    import argparse,json
    from pathlib import Path
    from sweep_backends import resolve
    from interop_sweep import exclusive_json
    p=argparse.ArgumentParser(description='Measure existing complete native TX fixtures into a private admission receipt.')
    p.add_argument('--protocol',choices=('vara','ardop1','pactor1','pactor2','pactor3','pactor4'),required=True)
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
