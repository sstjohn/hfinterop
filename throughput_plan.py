# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Named throughput plans layered on immutable 0.3.1 sweep plans."""
import copy
import hashlib
import itertools
import math
from functools import lru_cache
from interop_channel import PRESETS
from interop_sweep import expand, digest, canonical, harness_identity, reservation
from throughput_metrics import precision, spectrum_reference
from throughput_workload import Payload, CHUNK, HIGH, LOW
from throughput_admission import comparison_group, measured_signal_guard

PLANS={'initial-single/1':(.17,.25,.50),'characterize-single/1':(.17,.25,.50),'characterize-hf/1':(.17,.25,.50),'throughput-hf/1':(.05,.10,.15)}


def profile(name):
    full=name=='full'
    if name not in ('full','characterize','smoke'):raise ValueError('unknown workload profile')
    return dict(policy='hfinterop.throughput-workload/1',feeder='saturation-feeder/2',
                host_credit='host-pending-excludes-native-arq/1',profile=name,
                payload_bytes=16*1048576 if full else 1048576,observation_seconds=1800 if full else 120,
                connect_seconds=120 if full else 30,close_seconds=60 if full else 20,post_close_seconds=5,
                cleanup_seconds=10,journal_bytes=(2*1024**3 if full else 256*1024**2),
                receive_buffer_bytes=65536,journal_pending_bytes=1048576,
                chunk_bytes=CHUNK,high_watermark=HIGH,low_watermark_reference=LOW,refill='every-HOST',rate_ceiling_limit_bps=32768)


def condition_schedule(name,*,smoke=False,snr=10):
    if name not in PLANS:raise ValueError('unknown named throughput plan')
    controls=[(dict(model='identity/1',noise_enabled=False),1),(dict(model='awgn/1',noise_enabled=False),1)]
    if name=='initial-single/1':
        if smoke:raise ValueError('initial-single/1 already requests one replicate per condition')
        return controls+[(dict(model=m,snr_db=s),1) for m in ('awgn/1',*PRESETS) for s in range(0,31,5)]
    if smoke:return controls+[(dict(model=m,snr_db=snr),1) for m in ('awgn/1',*PRESETS)]
    n=precision(*PLANS[name])['required']
    if name in ('characterize-hf/1','characterize-single/1'):return controls+[(dict(model=m,snr_db=10),n) for m in ('awgn/1','watterson-moderate/1')]
    return controls+[(dict(model=m,snr_db=s),n) for m in ('awgn/1',*PRESETS) for s in range(0,31,5)]


EXTENSIONS=('directional-delay/1','long-path/1','long-echo/1','clock-ppm/1','clock-drift/1')


def extension_schedule(name):
    """Explicit zipped conditions; these never multiply the base matrix."""
    base=dict(schema='hfinterop.channel/2',model='awgn/1',snr_db=10)
    if name=='directional-delay/1':
        return [base|dict(path_profile='short-path/1',delay_seconds=.01,reverse=dict(delay_seconds=.08)),
                base|dict(path_profile='short-path/1',delay_seconds=.08,reverse=dict(delay_seconds=.01))]
    if name=='long-path/1':
        return [base|dict(model=m,path_profile='long-path/1',distance_km=15000) for m in ('awgn/1','watterson-moderate/1')]
    if name=='long-echo/1':
        return [base|dict(model='watterson-moderate/1',path_profile='short+long/1',delay_seconds=.003,
                          echo_excess_seconds=e,echo_db=-10,echo_centroid_hz=.5,echo_spread_hz=.5,echo_phase_rad=0) for e in (.06,.10,.13)]
    if name=='clock-ppm/1':
        return [base|dict(clock_a={'mean_ppm':a},clock_b={'mean_ppm':b}) for a,b in ((20,0),(-20,0),(20,20),(20,-15))]
    if name=='clock-drift/1':
        return [base|dict(path_profile='short-path/1',delay_seconds=.01,reverse={'delay_seconds':.08},
                         clock_a={'mean_ppm':a,'drift_ppm':20,'initial_phase_seconds':17},
                         clock_b={'mean_ppm':b,'drift_ppm':10}) for a,b in ((20,-20),(-20,20))]
    raise ValueError('unknown named propagation extension')


def plan_counts(name,combinations,*,smoke=False,smoke_cells=None):
    p=profile('smoke' if smoke else 'full' if name=='throughput-hf/1' else 'characterize')
    sessions=(min(24,smoke_cells or 24,combinations*16) if smoke else
              combinations*(2 if name in ('throughput-hf/1','characterize-single/1') else 1)**2*sum(n for c,n in condition_schedule(name)))
    observation=sessions*p['observation_seconds']
    capture=sessions*(p['observation_seconds']+p['close_seconds']+5)
    reservation_bytes=int(capture*1536000+sessions*(p['journal_bytes']+32*1048576))
    return dict(sessions=sessions,observation_seconds=observation,
                maximum_seconds=capture+sessions*p['cleanup_seconds'],audio_bytes=int(capture*1536000),
                journal_bytes=sessions*p['journal_bytes'],
                minimum_disk_bytes=70000000000 if name=='characterize-hf/1' and not smoke else reservation_bytes)


@lru_cache(maxsize=4)
def payload_hashes(size):
    return {d:[Payload(d,size).sha256()] for d in ('A','B')}


def freeze(plan):
    plan.pop('plan_sha256',None)
    for c in plan['cells']:c.pop('cell_id',None)
    plan['maximum_simulated_samples']=sum(c['resolved'].get('capture_samples',c['resolved']['observation_samples']) for c in plan['cells'])
    plan['estimated_audio_bytes']=sum(reservation(c) for c in plan['cells'])
    plan['plan_sha256']=digest(plan)
    for i,c in enumerate(plan['cells']):
        c['cell_id']=hashlib.sha256(bytes.fromhex(plan['plan_sha256'])+i.to_bytes(8,'big')+canonical(c)).hexdigest()
    return plan


def build_plans(name,selections,*,disk_budget,root_seed,full=False,smoke=False,smoke_cells=24,snr=10,admissions=None,extension=None,revised_budget=None):
    if name not in PLANS:raise ValueError('unknown named throughput plan')
    if extension:
        extension_schedule(extension)
        if (not revised_budget or set(revised_budget)!={'maximum_sessions','wall_seconds','disk_budget_bytes'} or
            any(type(v) not in (int,float) or v<=0 for v in revised_budget.values()) or
            revised_budget['disk_budget_bytes']!=disk_budget):
            raise ValueError('extension requires an explicit revised budget: maximum_sessions, wall_seconds, disk_budget_bytes')
    elif revised_budget is not None:raise ValueError('revised extension budget requires a named extension')
    if name=='throughput-hf/1' and not full:raise ValueError('throughput-hf/1 requires explicit --full')
    if len(root_seed)!=32 or any(c not in '0123456789abcdef' for c in root_seed):raise ValueError('128-bit root seed required')
    if not selections:raise ValueError('explicit kit/pair selection required')
    if not 1<=smoke_cells<=24:raise ValueError('smoke limited to 1..24 cells')
    configs=[]
    for s in selections:
        stations=sorted(s['stations'])
        pairs=list(itertools.combinations_with_replacement(stations,2)) if s['pairs']=='all-unordered-plus-self' else s['pairs']
        configs.extend((s,pair,bw) for pair in pairs for bw in s['bandwidths_hz'])
    if name=='characterize-hf/1':
        if (len(configs)!=2 or {s['protocol'] for s,p,b in configs}!={'vara','ardop1'} or
            any(p[0]!=p[1] or b!=500 for s,p,b in configs)):
            raise ValueError('characterize-hf/1 requires exactly two explicitly named 500 Hz self-pairs, one VARA and one ARDOP')
    if name=='characterize-single/1':
        from single_impl.contracts import KITS
        if any(p[0]!=p[1] or p[0] not in KITS for s,p,b in configs):
            raise ValueError('characterize-single/1 requires native self-pairs')
    if name=='initial-single/1':
        from single_impl.contracts import KITS
        if any(p[0]!=p[1] or p[0] not in KITS or s['protocol']!=KITS[p[0]]['protocol'] for s,p,b in configs):
            raise ValueError('initial-single/1 requires native self-pairs')
    schedule=condition_schedule(name,smoke=smoke,snr=snr)
    if extension:
        schedule += [(c,1 if smoke else precision(*PLANS[name])['required']) for c in extension_schedule(extension)]
    counts=plan_counts(name,len(configs),smoke=smoke,smoke_cells=smoke_cells)
    if extension:
        p=profile('smoke' if smoke else 'full' if full else 'characterize')
        sessions=min(smoke_cells,2*len(configs)*len(schedule)) if smoke else len(configs)*(4 if full or name=='characterize-single/1' else 1)*sum(n for c,n in schedule)
        if smoke and smoke_cells<len(configs)*len(schedule):
            raise ValueError('smoke cell budget cannot cover all base and extension conditions')
        capture=sessions*(p['observation_seconds']+p['close_seconds']+5)
        counts=dict(sessions=sessions,observation_seconds=sessions*p['observation_seconds'],maximum_seconds=capture+sessions*10,
                    audio_bytes=capture*1536000,journal_bytes=sessions*p['journal_bytes'],
                    minimum_disk_bytes=math.ceil(1.1*(capture*1536000+sessions*(p['journal_bytes']+32*1048576))))
        if revised_budget['maximum_sessions']<sessions:raise ValueError('revised budget does not cover expanded session count')
    if disk_budget<counts['minimum_disk_bytes']:raise ValueError('disk budget below complete plan reservation')
    workload=profile('smoke' if smoke else 'full' if full else 'characterize')
    p=workload;plans=[];blocked=[];groups={}
    for selection,pair,bw in configs:
        spec=dict(schema='hfinterop.sweep/2' if extension else 'hfinterop.sweep/1',protocol=selection['protocol'],stations=pair if pair[0]!=pair[1] else [pair[0]],
                  pairs=[pair],callers=['A'],bandwidths_hz=[bw],bandwidth_policy='forced-both',scenarios=['smoke-bidi'],
                  root_seed_hex=root_seed,replicates=1,realization_group='throughput-hf/1',disk_budget_bytes=disk_budget,
                  surface=selection.get('surface','adapter-default'),station_receipts=selection.get('station_receipts',{}),
                  channel=dict(conditions=[dict(model='identity/1',noise_enabled=False)]))
        template=expand(spec,operation='throughput');cells=[]
        for condition,n in schedule:
            spec['channel']={'conditions':[condition]}
            base=expand(spec,operation='throughput')['cells'][0]
            for caller,direction,replicate in itertools.product(['A','B'] if (full or name=='characterize-single/1') and not smoke else ['A'],
                        ['A->B','B->A'] if full or smoke or name=='characterize-single/1' else ['A->B'],range(n)):
                c=dict(base,channel=dict(base['channel']),reverse_channel=copy.deepcopy(base['reverse_channel']),resolved=dict(base['resolved']));r=c['resolved'];c.update(caller=caller,replicate=replicate,scenario='throughput-'+p['profile'])
                r.update(workload=p,directions=[direction],observation_samples=p['observation_seconds']*48000,
                         capture_samples=(p['observation_seconds']+p['close_seconds']+5)*48000,
                         payload_sha256=payload_hashes(p['payload_bytes']),
                         scenario=dict(lengths=[p['payload_bytes']],directions=[direction],idle_seconds=0))
                r['deadlines']=dict(connect_seconds=p['connect_seconds'],transfer_seconds=p['observation_seconds'],
                                    close_seconds=p['close_seconds'],cleanup_seconds=10,wall_seconds=180 if p['profile']!='full' else 3600)
                if name=='initial-single/1':r['deadlines']['wall_seconds']=900
                if p['profile'] != 'full':
                    r['deadlines']['wall_seconds'] = max(r['deadlines']['wall_seconds'], *(
                        (d.get('worker') or {}).get('throughput', {}).get('short_wall_seconds', 180)
                        for d in r['endpoints']))
                r['throughput_admissions']=[(admissions or {}).get(f'{selection["protocol"]}:{kit}:{bw}') for kit in pair]
                c['channel'].update(replicate=replicate,horizon_samples=r['capture_samples'])
                if c['reverse_channel']:
                    c['reverse_channel'].update(replicate=replicate,horizon_samples=r['capture_samples'])
                for channel in (c['channel'],c['reverse_channel']):
                    if channel is not None:
                        channel['signal_band_hz']=measured_signal_guard(channel,r['throughput_admissions'])
                r['spectrum']=spectrum_reference(c)
                from interop_channel import spec_from_dict
                forward=spec_from_dict(c['channel']);forward.validate()
                reverse=spec_from_dict(c['reverse_channel']) if c['reverse_channel'] else None
                if reverse:reverse.validate()
                if forward.schema=='hfinterop.channel/2':
                    from propagation import conditions
                    r['propagation_conditions']=conditions(forward,reverse,r['endpoints'])
                from sweep_backends import saturation_capability
                r['flow_contracts']=[saturation_capability(selection['protocol'],kit,d) for kit,d in zip(pair,r['endpoints'])]
                excluded=[f for f in r['flow_contracts'] if f['status']!='ready']
                if excluded:
                    c['capability']=dict(excluded[0])
                group,reasons=comparison_group(c)
                if c['capability']['status']!='ready':reasons.append(c['capability']['reason'])
                r['comparison']=dict(group=group,blocked_reasons=sorted(set(reasons)))
                if reasons:blocked.extend(f'{selection["protocol"]}:{pair[0]}:{pair[1]}:{bw}: {why}' for why in reasons)
                else:groups[digest(group)]=group
                cells.append(c)
        template.update(cells=cells,throughput=dict(plan=name,workload=p,precision=dict(zip(('probability','goodput','paired'),PLANS[name]))),
                        implementation='hfinterop-throughput/2' if extension else 'hfinterop-throughput/1',requires_full_authorization=full,
                        specification=dict(template['specification'],named_plan=name,selected_pair=pair,selected_bandwidth_hz=bw))
        plans.append(template)
    if name=='characterize-hf/1':
        surfaces={tuple(p['cells'][0]['resolved']['comparison']['group']['surfaces']) for p in plans}
        if len(surfaces)!=1:blocked.append('characterization requires identical ordered endpoint host surfaces')
    if smoke:
        # Cover every channel before adding reverse duplicates, without expanding beyond the explicit limit.
        candidates=[]
        for j in range(len(schedule)):
            for index,plan in enumerate(plans):candidates.append((index,plan['cells'][2*j+(j%2)]))
        for j in range(len(schedule)):
            for index,plan in enumerate(plans):candidates.append((index,plan['cells'][2*j+1-(j%2)]))
        for plan in plans:plan['cells']=[]
        for index,c in candidates[:smoke_cells]:plans[index]['cells'].append(c)
        plans=[p for p in plans if p['cells']]
    return dict(schema='hfinterop.throughput-plan/2' if extension else 'hfinterop.throughput-plan/1',name=name,smoke=smoke,counts=counts,
                root_seed_hex=root_seed,**(dict(extension=extension,revised_budget=revised_budget,validation_requirement='extended propagation/2') if extension else {}),plans=[freeze(p) for p in plans],eligible_groups=list(groups.values()),
                blocked_reasons=sorted(set(blocked)))
