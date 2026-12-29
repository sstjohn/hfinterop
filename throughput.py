# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""One-command local throughput bench, with explicit setup and admission evidence."""
import argparse
from contextlib import ExitStack
import json
import math
from pathlib import Path
import sys
import time
import portable
from interop_sweep import RunStore,exclusive_json,verify_plan,harness_identity,digest,EvidenceCache
from throughput_plan import build_plans,freeze,EXTENSIONS,SNR_REFERENCES,CAMPAIGN,HEADROOM_PROFILES
from throughput_execution import default_workers,estimate,execute_plans,timing_receipt,FREE_FLOOR_BYTES


def selections(args):
    if args.setting:
        if args.selection or args.pair or args.bandwidth:raise ValueError('--setting cannot be mixed with other selection flags')
        from single_impl.contracts import KITS
        result=[]
        for value in args.setting:
            try:protocol,kit,hz=value.split(':');hz=int(hz)
            except ValueError:raise ValueError('--setting requires protocol:kit:Hz')
            protocol=KITS[protocol]['protocol'] if protocol in KITS else protocol
            result.append(dict(protocol=protocol,stations=[kit],pairs=[[kit,kit]],bandwidths_hz=[hz]))
        return result
    if args.selection:
        return json.loads(args.selection.read_text())
    result={}
    for value in args.pair:
        try:protocol,a,b=value.split(':')
        except ValueError:raise ValueError('--pair requires protocol:kit-a:kit-b')
        from single_impl.contracts import KITS
        protocol=KITS[protocol]['protocol'] if protocol in KITS else protocol
        if protocol=='gqtor':raise ValueError('GQTor runs in hfinterop winlink only')
        if protocol not in ('vara','ardop1','pactor1','pactor2','pactor3','pactor4',*[v['protocol'] for v in KITS.values()]):raise ValueError('unknown pair protocol')
        s=result.setdefault(protocol,dict(protocol=protocol,stations=[],pairs=[],bandwidths_hz=[]))
        for name in (a,b):
            if name not in s['stations']:s['stations'].append(name)
        if [a,b] in s['pairs']:raise ValueError('duplicate pair')
        s['pairs'].append([a,b])
    if not result and args.plan=='throughput-hf/1':
        from sweep_backends import VARA
        from ardop.contracts import KITS
        result={p:dict(protocol=p,stations=list(kits),pairs='all-unordered-plus-self',bandwidths_hz=[])
                for p,kits in (('vara',VARA),('ardop1',KITS))}
    for value in args.bandwidth:
        protocol,hz=value.split(':')
        from single_impl.contracts import KITS
        protocol=KITS[protocol]['protocol'] if protocol in KITS else protocol
        if protocol not in result:raise ValueError('bandwidth protocol has no selected pair')
        result[protocol]['bandwidths_hz'].append(int(hz))
    from single_impl.contracts import KITS
    singles={v['protocol']:v['settings'] for v in KITS.values()}
    for s in result.values():
        if not s['bandwidths_hz'] and s['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4'):
            s['bandwidths_hz'] = [2400 if s['protocol'] in ('pactor3', 'pactor4') else 500]
        if not s['bandwidths_hz'] and s['protocol'] in singles:s['bandwidths_hz']=singles[s['protocol']]
        if not s['bandwidths_hz']:s['bandwidths_hz']=[500] if args.plan=='characterize-hf/1' else [500,2300,2750] if s['protocol']=='vara' else [200,500,1000,2000]
    return list(result.values())


def main(argv=None):
    argv=sys.argv[2:] if argv is None else argv
    if argv and argv[0]=='campaign':
        from throughput_campaign import main as campaign_main
        return campaign_main(argv[1:])
    if argv and argv[0]=='report-only':
        return report_only(argv[1:])
    if argv and argv[0]=='admit':
        from throughput_admission import main as admission_main
        return admission_main(argv[1:])
    if argv and argv[0]=='demand':
        from single_impl.contracts import HFMODEM
        kit=argparse.ArgumentParser(add_help=False);kit.add_argument('--kit')
        if kit.parse_known_args(argv[1:])[0].kit in HFMODEM:
            from single_impl.hfmodem_demand import main as demand_main
        else:
            from ardop.round_demand import main as demand_main
        return demand_main(argv[1:])
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--plan',choices=('initial-single/1','characterize-hf/1','characterize-single/1','throughput-hf/1',CAMPAIGN),default='characterize-hf/1')
    p.add_argument('--setting',action='append',default=[],help='Campaign self-pair protocol:kit:Hz; repeat for each setting.')
    p.add_argument('--condition',action='append',default=[],help='Campaign stochastic model:SNR2500; repeat exact cells. Two clean controls are automatic.')
    p.add_argument('--headroom-profile','--headroom',choices=HEADROOM_PROFILES,
                   help='Campaign-wide receive headroom, including both directions and controls; default nominal/1.')
    p.add_argument('--caller',action='append',choices=('A','B'))
    p.add_argument('--direction',action='append',choices=('A->B','B->A'))
    p.add_argument('--seeds',type=int,help='Predeclared independent replicate count per stochastic campaign cell.')
    p.add_argument('--batch-cells',type=int,help='Predeclared campaign batch size in plan order.')
    p.add_argument('--prune-attempt-pcm',action='store_true',help='Campaign only: remove new batch PCM after verified report publication.')
    p.add_argument('--pair',action='append',default=[],help='Explicit protocol:kit-a:kit-b; repeat for each pair.')
    p.add_argument('--bandwidth',action='append',default=[],help='protocol:Hz; defaults to 500 for characterization.')
    p.add_argument('--extension',choices=EXTENSIONS,help='Opt-in zipped propagation conditions; requires revised budget JSON.')
    p.add_argument('--revised-budget',type=Path,help='JSON maximum_sessions, wall_seconds and disk_budget_bytes for an extension.')
    p.add_argument('--selection',type=Path,help='JSON list with existing sweep protocol/stations/pairs/bandwidth filters.')
    p.add_argument('--admissions',type=Path,help='JSON admission receipts keyed by protocol:kit:setting.')
    p.add_argument('--timings',type=Path,help='Private smoke timing receipt for this platform and build.')
    p.add_argument('--root-seed',default='00000000000000000000000020261203')
    p.add_argument('--disk-budget-bytes',type=int,required=True)
    p.add_argument('--validation',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--realtime-block-ms',type=int,help='Opt-in real-time measurement: per-block CPU, wall service and peak RSS at this block size.')
    p.add_argument('--paced',action='store_true',help='With --realtime-block-ms: run against the wall clock; late TX blocks become silence.')
    p.add_argument('--cpu-kernel',action='store_true',help='With --realtime-block-ms: record a fixed host CPU kernel for normalised figures.')
    p.add_argument('--faults',type=Path,help='JSON list of declared audio faults applied to every cell.')
    p.add_argument('--front-end',type=Path,help='JSON object of declared rig front ends, station A and/or B, applied to every cell.')
    p.add_argument('--plan-only',action='store_true')
    p.add_argument('--full',action='store_true')
    p.add_argument('--smoke',action='store_true')
    p.add_argument('--smoke-cells',type=int,default=24)
    p.add_argument('--snr',type=float,default=10)
    p.add_argument('--snr-reference',type=int,choices=SNR_REFERENCES,default=2500,
                   help='Noise reference bandwidth for every stochastic condition, Hz.')
    p.add_argument('--free-floor-bytes',type=int,default=FREE_FLOOR_BYTES,help='Free disk bytes reserved outside this invocation.')
    p.add_argument('--workers',type=int,default=default_workers())
    p.add_argument('--resume',action='store_true')
    p.add_argument('--wall-budget-seconds',type=float,help='Explicit additional wall budget required for resume; default 7 hours.')
    args=p.parse_args(sys.argv[2:] if argv is None else argv)
    if args.free_floor_bytes<0:p.error('nonnegative free disk floor required')
    campaign=None
    campaign_flags=(args.setting,args.condition,args.caller,args.direction,args.seeds is not None,args.batch_cells is not None,args.headroom_profile is not None)
    if args.resume:
        if any(campaign_flags):p.error('resume uses the original immutable campaign schedule')
    elif args.plan==CAMPAIGN:
        if not (args.setting or args.selection) or args.pair or args.bandwidth:
            p.error('campaign requires explicit --setting entries or --selection JSON')
        if not (args.condition and args.caller and args.direction and args.seeds is not None and args.batch_cells is not None):
            p.error('campaign requires --condition, --caller, --direction, --seeds and --batch-cells')
        if args.snr_reference!=2500:p.error('campaign conditions are SNR2500; --snr-reference 3000 is not available with --plan '+CAMPAIGN)
        conditions=[]
        for value in args.condition:
            try:model,snr=value.split(':');conditions.append(dict(model=model,snr_db=float(snr)))
            except ValueError:p.error('--condition requires model:SNR2500')
        campaign=dict(conditions=conditions,callers=args.caller,directions=args.direction,seeds=args.seeds,
                      batch_cells=args.batch_cells,prune_attempt_pcm=args.prune_attempt_pcm)
        if args.headroom_profile is not None:campaign['headroom_profile']=args.headroom_profile
    elif any(campaign_flags) or args.prune_attempt_pcm:p.error('campaign flags require --plan '+CAMPAIGN)
    if (args.paced or args.cpu_kernel) and args.realtime_block_ms is None:p.error('--paced and --cpu-kernel require --realtime-block-ms')
    realtime=(dict(block_ms=args.realtime_block_ms,paced=args.paced,cpu_kernel=args.cpu_kernel)
              if args.realtime_block_ms is not None else None)
    if args.full and args.plan!='throughput-hf/1':p.error('--full is only for throughput-hf/1')
    if args.resume and args.wall_budget_seconds is None:p.error('resume requires an explicit additional --wall-budget-seconds budget')
    began=time.monotonic()
    from channel_validation import require_validation
    validation=require_validation(args.validation,True)
    timing=json.loads(args.timings.read_text()) if args.timings else None
    if args.resume:
        manifest=json.loads((args.out/'throughput-plan.json').read_text())
        if manifest['sha256']!=digest({k:v for k,v in manifest.items() if k!='sha256'}):raise ValueError('throughput manifest hash differs')
        plans=[json.loads((args.out/x['path']/'plan.json').read_text()) for x in manifest['runs']]
        if any(p['disk_budget_bytes']!=args.disk_budget_bytes for p in plans):raise ValueError('resume disk budget differs from immutable plan')
        if manifest['validation']!=validation:raise ValueError('resume validation differs')
        if args.prune_attempt_pcm and not manifest.get('campaign',{}).get('prune_attempt_pcm'):
            p.error('resume cannot change the immutable retention policy')
        if manifest['name']=='throughput-hf/1' and not args.full:p.error('resuming exhaustive plan requires --full')
        if any(x for x in (args.pair,args.bandwidth,args.selection,args.admissions,args.extension,args.revised_budget,
                           args.realtime_block_ms,args.paced,args.cpu_kernel,args.faults,args.front_end)) or args.snr_reference!=2500:p.error('resume uses the original immutable selection and receipts')
        for run,plan in zip(manifest['runs'],plans):
            verify_plan(plan)
            if run['plan_sha256']!=plan['plan_sha256']:raise ValueError('manifest plan identity differs')
            if plan['harness_sha256']!=harness_identity():raise ValueError('harness changed after expansion')
        bundle=manifest|dict(plans=plans)
    else:
        admissions=json.loads(args.admissions.read_text()) if args.admissions else None
        bundle=build_plans(args.plan,selections(args),disk_budget=args.disk_budget_bytes,root_seed=args.root_seed,
                           full=args.full,smoke=args.smoke,smoke_cells=args.smoke_cells,snr=args.snr,
                           snr_reference_hz=args.snr_reference,admissions=admissions,
                           extension=args.extension,revised_budget=json.loads(args.revised_budget.read_text()) if args.revised_budget else None,
                           campaign=campaign,realtime=realtime,
                           faults=json.loads(args.faults.read_text()) if args.faults else None,
                           front_end=json.loads(args.front_end.read_text()) if args.front_end else None)
        if args.full and not args.smoke:
            for plan in bundle['plans']:
                for cell in plan['cells']:
                    measured=estimate([cell],timing,workers=1,overhead=0)
                    if measured['supported']:cell['resolved']['deadlines']['wall_seconds']=math.ceil(2*measured['estimated_wall_seconds']+60)
                    else:bundle['blocked_reasons'].append('full session watchdog requires matching timing evidence')
                freeze(plan)
        bundle['blocked_reasons']=sorted(set(bundle['blocked_reasons']))
    cells=[c for p in bundle['plans'] for c in p['cells']]
    if any(c['channel']['schema']=='hfinterop.channel/2' for c in cells):
        validation=require_validation(args.validation,True,propagation=True)
    if args.workers!=1 and any((c['resolved'].get('realtime') or {}).get('paced') for c in cells):
        p.error('paced cells run one at a time: use --workers 1')
    cost=estimate(cells,timing,workers=args.workers)
    print(json.dumps(dict(name=bundle['name'],smoke=bundle['smoke'],counts=bundle['counts'],workers=args.workers,
                          eligible_groups=bundle['eligible_groups'],blocked_reasons=bundle['blocked_reasons'],timing=cost)),flush=True)
    stores=[]
    if args.resume:
        stores=[RunStore(args.out/x['path'],plan,resume=True) for x,plan in zip(manifest['runs'],bundle['plans'])]
    else:
        args.out.mkdir(parents=True,exist_ok=False)
        runs=[]
        for i,plan in enumerate(bundle['plans']):
            name=f'{i:04d}-{plan["specification"]["protocol"]}'
            if bundle.get('campaign'):name=name.replace('/','-')
            stores.append(RunStore(args.out/name,plan));runs.append(dict(path=name,plan_sha256=plan['plan_sha256']))
        manifest={k:v for k,v in bundle.items() if k!='plans'}|dict(runs=runs,validation=validation,timing_estimate=cost)
        manifest['sha256']=digest(manifest);exclusive_json(args.out/'throughput-plan.json',manifest)
    if args.plan_only:return 2 if bundle['blocked_reasons'] else 0
    # Smoke is explicitly diagnostic. It retains every admission refusal and
    # never yields a saturation comparison or confidence claim.
    if bundle['blocked_reasons'] and not bundle['smoke']:return 2
    budget=args.wall_budget_seconds or bundle.get('revised_budget',{}).get('wall_seconds',25200)
    if not bundle.get('extension') and not bundle['smoke'] and bundle['name']=='characterize-hf/1':budget=min(budget,25200)
    preflight_seconds=time.monotonic()-began
    if preflight_seconds>=1800:raise ValueError('combined preflight/reporting allowance exhausted')
    total_deadline=began+budget
    budget-=preflight_seconds
    if budget<=1800:raise ValueError('preflight exhausted the reporting/cleanup allowance')
    with (args.out/'.throughput.lock').open('a') as lock:
        try:portable.try_lock(lock)
        except BlockingIOError:raise ValueError('throughput campaign already has an active runner')
        return run_batches(args,stores,bundle,validation,total_deadline,1800-preflight_seconds)


def batch_jobs(stores,bundle):
    jobs=[(store,cell) for store in stores for cell in store.plan['cells']]
    campaign=bundle.get('campaign')
    size=campaign['batch_cells'] if campaign else len(jobs)
    batches=[jobs[i:i+size] for i in range(0,len(jobs),size)]
    if campaign:
        expected=[[dict(plan=stores.index(s),cell_id=c['cell_id']) for s,c in batch] for batch in batches]
        if bundle['batches']!=expected or any(s.plan['throughput']['campaign']!=campaign for s in stores):
            raise ValueError('campaign batch schedule differs from frozen plans')
    return jobs,batches


def next_generation(root,prefix):
    return max((int(p.name[len(prefix):]) for p in root.glob(prefix+'*') if p.name[len(prefix):].isdigit()),default=-1)+1


def check_report_deadline(deadline):
    if time.monotonic()>=deadline:raise TimeoutError('reporting allowance exhausted')


def publish_batch(out,stores,bundle,batch_index,batch,owned,rows,deadline,*,recovery=False,reusable=(),generation=None,evidence_cache=None):
    from throughput_report import export
    generation=next_generation(out,'report-') if generation is None else generation
    report=out/f'report-{generation:06d}'
    try:
        fresh=[];verified={}
        changed={(s,c['cell_id']) for s,c,_ in owned}
        with ExitStack() as stack:
            for store in stores:stack.enter_context(store.verification())
            for store,cell in batch:
                check_report_deadline(deadline)
                if (store,cell['cell_id']) in reusable and (store,cell['cell_id']) not in changed:
                    fresh.append(rows[(store,cell['cell_id'])]);continue
                attempts=store.verified_attempts(cell,recover=not recovery)
                verified[(store,cell['cell_id'])]=attempts
                row=store.row(cell,verified=attempts,publish_selection=not recovery)
                rows[(store,cell['cell_id'])]=row
                fresh.append(row)
            export(report,fresh,deadline=deadline,evidence_cache=evidence_cache)
            exclusive_json(out/f'timing-{generation:06d}.json',timing_receipt(fresh))
            bindings=[];prunable=[]
            for store,cell,path in owned:
                row=next(r for p,r,final in verified[(store,cell['cell_id'])] if p==path and final)
                bindings.append(dict(run=store.root.name,cell_id=cell['cell_id'],attempt_id=path.name,result_sha256=digest(row)))
                if row.get('cleanup_status')=='ok' and not store.pruned_artifacts(cell).get(path.name):
                    prunable.append((store,cell,path))
            check_report_deadline(deadline)
            exclusive_json(report/'complete.json',dict(schema='hfinterop.throughput-batch/1',batch_index=batch_index,
                                                       attempts=bindings,plan_sha256=[s.plan['plan_sha256'] for s in stores]))
            if bundle.get('campaign',{}).get('prune_attempt_pcm'):
                for store in stores:
                    store.prune_pcm(report,[(c,p) for s,c,p in prunable if s is store],locked=recovery,deadline=deadline)
        check_report_deadline(deadline)
    except TimeoutError as exc:
        exclusive_json(out/f'incomplete-report-{generation:06d}.json',dict(reason=str(exc),status='insufficient evidence'))
        raise


def publish_aggregate(out,stores,rows,deadline,*,evidence_cache=None):
    from throughput_report import export
    generation=next_generation(out,'aggregate-')
    directory=out/f'aggregate-{generation:06d}'
    try:
        # Rewriting growing observation snapshots at every batch makes reporting quadratic.
        export(directory,list(rows.values()),deadline=deadline,evidence_cache=evidence_cache)
        for store in stores:
            check_report_deadline(deadline)
            store.export(rows=[rows[(store,c['cell_id'])] for c in store.plan['cells']])
        exclusive_json(directory/'timing.json',timing_receipt(rows.values()))
        check_report_deadline(deadline)
        exclusive_json(directory/'complete.json',dict(plan_sha256=[s.plan['plan_sha256'] for s in stores]))
    except TimeoutError as exc:
        exclusive_json(out/f'incomplete-aggregate-{generation:06d}.json',dict(reason=str(exc),status='insufficient evidence'))
        raise


def run_batches(args,stores,bundle,validation,total_deadline,report_allowance):
    jobs,batches=batch_jobs(stores,bundle)
    evidence_cache=EvidenceCache()
    began=time.monotonic()
    rows={(s,c['cell_id']):s.missing_row(c) for s,c in jobs}
    reusable=set()
    if args.resume:
        try:
            for store in stores:
                with store.verification():
                    for cell in store.plan['cells']:
                        check_report_deadline(min(total_deadline,began+report_allowance))
                        key=(store,cell['cell_id'])
                        rows[key]=store.row(cell);reusable.add(key)
        except TimeoutError:return 1
    report_allowance-=time.monotonic()-began
    generation=next_generation(args.out,'report-')
    for batch_index,batch in enumerate(batches):
        if batch_index and total_deadline-time.monotonic()<=report_allowance:break
        launched=[];state={}
        execute_plans(stores,validation,workers=args.workers,wall_budget=total_deadline-time.monotonic(),
                      report_reserve=report_allowance,resume=args.resume,jobs=batch,free_floor=args.free_floor_bytes,launched=launched,state=state,output_root=args.out)
        report_started=time.monotonic()
        try:
            publish_batch(args.out,stores,bundle,batch_index,batch,launched,rows,
                          min(total_deadline,report_started+report_allowance),reusable=reusable,generation=generation,evidence_cache=evidence_cache)
            generation+=1
        except TimeoutError:return 1
        report_allowance-=time.monotonic()-report_started
        if state.get('stopped') or report_allowance<=0:break
    try:publish_aggregate(args.out,stores,rows,min(total_deadline,time.monotonic()+report_allowance),evidence_cache=evidence_cache)
    except TimeoutError:return 1
    return 0 if all(r.get('valid_protocol_observation') and r.get('cleanup_status')=='ok' for r in rows.values()) else 1


def report_only(argv):
    p=argparse.ArgumentParser(description='Recover one frozen campaign batch report without launching or retrying cells.')
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--batch-index',type=int,required=True,help='Zero-based index in the immutable campaign schedule.')
    p.add_argument('--wall-budget-seconds',type=float,default=1800)
    args=p.parse_args(argv)
    if not math.isfinite(args.wall_budget_seconds) or args.wall_budget_seconds<=0:p.error('positive finite wall budget required')
    deadline=time.monotonic()+min(1800,args.wall_budget_seconds)
    with ExitStack() as stack:
        lock=stack.enter_context((args.out/'.throughput.lock').open('a'))
        try:portable.try_lock(lock)
        except BlockingIOError:raise ValueError('throughput campaign already has an active runner')
        manifest=json.loads((args.out/'throughput-plan.json').read_text())
        if manifest['sha256']!=digest({k:v for k,v in manifest.items() if k!='sha256'}):raise ValueError('throughput manifest hash differs')
        if manifest.get('name')!=CAMPAIGN:raise ValueError('report-only requires a frozen campaign')
        stores=[]
        for run in manifest['runs']:
            if Path(run['path']).name!=run['path']:raise ValueError('unsafe run path')
            root=args.out/run['path']
            lock=stack.enter_context((root/'.run.lock').open('a'))
            try:portable.try_lock(lock)
            except BlockingIOError:raise ValueError('run directory already has an active runner')
            plan=json.loads((root/'plan.json').read_text())
            if run['plan_sha256']!=plan['plan_sha256']:raise ValueError('manifest plan identity differs')
            # Reporting interprets authenticated old evidence and never executes the changed harness.
            stores.append(RunStore(root,plan,resume=True))
        jobs,batches=batch_jobs(stores,manifest)
        if not 0<=args.batch_index<len(batches):p.error('batch index outside immutable schedule')
        batch=batches[args.batch_index];target={(s,c['cell_id']) for s,c in batch}
        rows={};owned=[];evidence_cache=EvidenceCache()
        try:
            for store in stores:
                with store.verification():
                    for cell in store.plan['cells']:
                        check_report_deadline(deadline)
                        if (store,cell['cell_id']) in target:
                            # Unfinished attempts require worker recovery, which this command must never perform.
                            events=store._cell_events(cell,include_files=False)
                            paths=store.attempts(cell)
                            if (not paths or not any(e['event']=='finished' and e.get('attempt_id')==paths[-1].name for e in events)
                                    or any(not any(e['event'] in ('finished','interrupted') and e.get('attempt_id')==path.name for e in events) for path in paths)):
                                raise ValueError('report-only requires finalized attempts for every target cell')
                            owned.append((store,cell,paths[-1]))
                            rows[(store,cell['cell_id'])]=None
                        else:
                            verified=store.verified_attempts(cell,recover=False)
                            rows[(store,cell['cell_id'])]=store.row(cell,verified=verified,publish_selection=False)
            publish_batch(args.out,stores,manifest,args.batch_index,batch,owned,rows,deadline,recovery=True,evidence_cache=evidence_cache)
            publish_aggregate(args.out,stores,rows,deadline,evidence_cache=evidence_cache)
        except TimeoutError:return 1
    return 0
