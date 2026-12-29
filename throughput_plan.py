# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Named throughput plans layered on immutable 0.3.1 sweep plans."""
import copy
import hashlib
import itertools
import math
from functools import lru_cache
from interop_channel import PRESETS
from interop_sweep import expand, digest, canonical, harness_identity, plan_reservation, unique_list
from throughput_metrics import precision, spectrum_reference
from throughput_workload import Payload, CHUNK, HIGH, LOW
from throughput_admission import comparison_group, measured_signal_guard

PLANS={'initial-single/1':(.17,.25,.50),'characterize-single/1':(.17,.25,.50),'characterize-hf/1':(.17,.25,.50),'throughput-hf/1':(.05,.10,.15)}
SNR_REFERENCES=(2500,3000)


def with_snr_reference(schedule,reference):
    """Stochastic conditions carry a non-default noise reference; 2500 stays implicit so plan bytes hold."""
    if type(reference) is not int or reference not in SNR_REFERENCES:raise ValueError('snr reference must be 2500 or 3000 Hz')
    if reference==2500:return schedule
    return [(dict(c,snr_reference_hz=reference) if 'snr_db' in c else c,n) for c,n in schedule]
CAMPAIGN='characterize-campaign/1'
HEADROOM_PROFILES={'nominal/1':1.,'fixed-rx-quarter/1':.25}


def campaign_schedule(declaration):
    required={'conditions','callers','directions','seeds','batch_cells','prune_attempt_pcm'}
    if not isinstance(declaration,dict) or not required<=set(declaration) or set(declaration)-required-{'headroom_profile'}:
        raise ValueError('campaign requires conditions, callers, directions, seeds, batch_cells and prune_attempt_pcm')
    d=copy.deepcopy(declaration)
    headroom=d.get('headroom_profile','nominal/1')
    if not isinstance(headroom,str) or headroom not in HEADROOM_PROFILES:
        raise ValueError('unknown campaign headroom_profile')
    # Omitted and explicit nominal profiles preserve existing campaign bytes.
    if headroom=='nominal/1':d.pop('headroom_profile',None)
    if type(d['seeds']) is not int or not 1<=d['seeds']<=10000:
        raise ValueError('independent seeds outside 1..10000')
    if type(d['batch_cells']) is not int or d['batch_cells']<1:
        raise ValueError('positive batch_cells required')
    if type(d['prune_attempt_pcm']) is not bool:raise ValueError('prune_attempt_pcm must be boolean')
    for key,allowed in (('callers',{'A','B'}),('directions',{'A->B','B->A'})):
        if not set(unique_list(d[key],key))<=allowed:raise ValueError('invalid campaign '+key)
    conditions=unique_list(d['conditions'],'conditions')
    for c in conditions:
        if (not isinstance(c,dict) or set(c)!={'model','snr_db'} or c['model'] not in ('awgn/1',*PRESETS)
                or type(c['snr_db']) not in (int,float) or not math.isfinite(c['snr_db'])):
            raise ValueError('campaign conditions require a stochastic /1 model and finite snr_db')
        c['snr_db']=float(c['snr_db'])
    unique_list(conditions,'conditions')
    controls=[(dict(model='identity/1',noise_enabled=False),1),(dict(model='awgn/1',noise_enabled=False),1)]
    schedule=controls+[(c,d['seeds']) for c in conditions]
    if headroom!='nominal/1':
        schedule=[(dict(c,headroom_profile=headroom,receive_gain=HEADROOM_PROFILES[headroom]),n) for c,n in schedule]
    return d,schedule


def campaign_counts(declaration,schedule,combinations):
    p=profile('characterize')
    sessions=combinations*len(declaration['callers'])*len(declaration['directions'])*sum(n for c,n in schedule)
    capture=p['observation_seconds']+p['close_seconds']+p['post_close_seconds']
    audio=capture*1536000
    retained=sessions*(p['journal_bytes']+32*1048576)
    live=min(sessions,declaration['batch_cells']) if declaration['prune_attempt_pcm'] else sessions
    return dict(sessions=sessions,observation_seconds=sessions*p['observation_seconds'],
                maximum_seconds=sessions*(capture+p['cleanup_seconds']),audio_bytes=sessions*audio,
                journal_bytes=sessions*p['journal_bytes'],retained_non_pcm_bytes=retained,
                peak_pcm_bytes=live*audio,minimum_disk_bytes=math.ceil(1.1*(retained+live*audio)))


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


# The named /1 plans keep the grid they were published with.
GRID=('awgn/1','watterson-good/1','watterson-moderate/1','watterson-poor-midlat/1','watterson-poor-f520/1','watterson-flutter/1')


def condition_schedule(name,*,smoke=False,snr=10):
    if name not in PLANS:raise ValueError('unknown named throughput plan')
    controls=[(dict(model='identity/1',noise_enabled=False),1),(dict(model='awgn/1',noise_enabled=False),1)]
    if name=='initial-single/1':
        if smoke:raise ValueError('initial-single/1 already requests one replicate per condition')
        return controls+[(dict(model=m,snr_db=s),1) for m in GRID for s in range(0,31,5)]
    if smoke:return controls+[(dict(model=m,snr_db=snr),1) for m in GRID]
    n=precision(*PLANS[name])['required']
    if name in ('characterize-hf/1','characterize-single/1'):return controls+[(dict(model=m,snr_db=10),n) for m in ('awgn/1','watterson-moderate/1')]
    return controls+[(dict(model=m,snr_db=s),n) for m in GRID for s in range(0,31,5)]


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
    plan['estimated_audio_bytes']=plan_reservation(plan['cells'],plan['retention'])
    plan['plan_sha256']=digest(plan)
    for i,c in enumerate(plan['cells']):
        c['cell_id']=hashlib.sha256(bytes.fromhex(plan['plan_sha256'])+i.to_bytes(8,'big')+canonical(c)).hexdigest()
    return plan


def setting_spec(selection,pair,bw,*,root_seed,disk_budget,schema='hfinterop.sweep/1'):
    """The sweep spec of one selected pair and width, before its channel schedule."""
    spec=dict(schema=schema,protocol=selection['protocol'],stations=pair if pair[0]!=pair[1] else [pair[0]],
              pairs=[pair],callers=['A'],bandwidths_hz=[bw],bandwidth_policy='forced-both',scenarios=['smoke-bidi'],
              root_seed_hex=root_seed,replicates=1,realization_group='throughput-hf/1',disk_budget_bytes=disk_budget,
              surface=selection.get('surface','adapter-default'),station_receipts=selection.get('station_receipts',{}),
              channel=dict(conditions=[dict(model='identity/1',noise_enabled=False)]))
    if 'native_controls' in selection:spec['native_controls']=selection['native_controls']
    return spec


def build_plans(name,selections,*,disk_budget,root_seed,full=False,smoke=False,smoke_cells=24,snr=10,snr_reference_hz=2500,admissions=None,extension=None,revised_budget=None,campaign=None,realtime=None,faults=None,front_end=None):
    if name not in (*PLANS,CAMPAIGN):raise ValueError('unknown named throughput plan')
    if front_end is not None:
        from front_end import declare,plan_record as front_end_record
        front_end=declare(front_end)
    if name==CAMPAIGN:
        if smoke or full or extension or revised_budget:raise ValueError('campaign cannot use smoke, full or propagation extensions')
        campaign,schedule=campaign_schedule(campaign)
    elif campaign is not None:raise ValueError('campaign selection requires '+CAMPAIGN)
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
    if campaign:
        if not configs or any(len(pair)!=2 or pair[0]!=pair[1] for s,pair,bw in configs):
            raise ValueError('campaign requires explicit self-pair settings')
        unique_list([[s['protocol'],pair,bw] for s,pair,bw in configs],'campaign settings')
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
    if not campaign:schedule=condition_schedule(name,smoke=smoke,snr=snr)
    if extension:
        schedule += [(c,1 if smoke else precision(*PLANS[name])['required']) for c in extension_schedule(extension)]
    schedule=with_snr_reference(schedule,snr_reference_hz)
    counts=(campaign_counts(campaign,schedule,len(configs)) if campaign else
            plan_counts(name,len(configs),smoke=smoke,smoke_cells=smoke_cells))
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
        spec=setting_spec(selection,pair,bw,root_seed=root_seed,disk_budget=disk_budget,
                          schema='hfinterop.sweep/2' if extension else 'hfinterop.sweep/1')
        if realtime is not None:spec['realtime']=realtime
        template=expand(spec,operation='throughput');cells=[]
        for condition,n in schedule:
            spec['channel']={'conditions':[condition]}
            base=expand(spec,operation='throughput')['cells'][0]
            callers=campaign['callers'] if campaign else ['A','B'] if (full or name=='characterize-single/1') and not smoke else ['A']
            directions=campaign['directions'] if campaign else ['A->B','B->A'] if full or smoke or name=='characterize-single/1' else ['A->B']
            for caller,direction,replicate in itertools.product(callers,directions,range(n)):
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
                if (r.get('realtime') or {}).get('paced'):
                    r['deadlines']['wall_seconds']=max(r['deadlines']['wall_seconds'],math.ceil(r['capture_samples']/48000)+300)
                if faults is not None:
                    from audio_faults import declare,plan_record
                    c['audio_faults']=plan_record(declare(faults),c['channel'])
                if front_end:c['front_end']=front_end_record(front_end)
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
        template.update(cells=cells,throughput=dict(plan=name,workload=p,precision=dict(zip(('probability','goodput','paired'),PLANS['characterize-hf/1' if campaign else name]))),
                        implementation='hfinterop-throughput/2' if extension else 'hfinterop-throughput/1',requires_full_authorization=full,
                        specification=dict(template['specification'],named_plan=name,selected_pair=pair,selected_bandwidth_hz=bw))
        if campaign:
            template['throughput']['campaign']=campaign
            template['throughput']['settings']=copy.deepcopy(selections)
            template['retention']='batch-pcm-after-report/1' if campaign['prune_attempt_pcm'] else 'all-audio'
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
    bundle=dict(schema='hfinterop.throughput-plan/2' if extension else 'hfinterop.throughput-plan/1',name=name,smoke=smoke,counts=counts,
                root_seed_hex=root_seed,**(dict(extension=extension,revised_budget=revised_budget,validation_requirement='extended propagation/2') if extension else {}),plans=[freeze(p) for p in plans],eligible_groups=list(groups.values()),
                blocked_reasons=sorted(set(blocked)))
    if campaign:
        cells=[dict(plan=i,cell_id=c['cell_id']) for i,p in enumerate(bundle['plans']) for c in p['cells']]
        bundle.update(campaign=campaign,batches=[cells[i:i+campaign['batch_cells']] for i in range(0,len(cells),campaign['batch_cells'])])
    return bundle
