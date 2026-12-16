# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""One-command local throughput bench, with explicit setup and admission evidence."""
import argparse
import json
import math
from pathlib import Path
import sys
import time
from interop_sweep import RunStore,exclusive_json,verify_plan,harness_identity,digest
from throughput_plan import build_plans,freeze,EXTENSIONS
from throughput_execution import default_workers,estimate,execute_plans,timing_receipt


def selections(args):
    if args.selection:
        return json.loads(args.selection.read_text())
    result={}
    for value in args.pair:
        try:protocol,a,b=value.split(':')
        except ValueError:raise ValueError('--pair requires protocol:kit-a:kit-b')
        from single_impl.contracts import KITS
        protocol=KITS[protocol]['protocol'] if protocol in KITS else protocol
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
    if argv and argv[0]=='admit':
        from throughput_admission import main as admission_main
        return admission_main(argv[1:])
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--plan',choices=('initial-single/1','characterize-hf/1','characterize-single/1','throughput-hf/1'),default='characterize-hf/1')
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
    p.add_argument('--plan-only',action='store_true')
    p.add_argument('--full',action='store_true')
    p.add_argument('--smoke',action='store_true')
    p.add_argument('--smoke-cells',type=int,default=24)
    p.add_argument('--snr',type=float,default=10)
    p.add_argument('--workers',type=int,default=default_workers())
    p.add_argument('--resume',action='store_true')
    p.add_argument('--wall-budget-seconds',type=float,help='Explicit additional wall budget required for resume; default 7 hours.')
    args=p.parse_args(sys.argv[2:] if argv is None else argv)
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
        if manifest['name']=='throughput-hf/1' and not args.full:p.error('resuming exhaustive plan requires --full')
        if any(x for x in (args.pair,args.bandwidth,args.selection,args.admissions,args.extension,args.revised_budget)):p.error('resume uses the original immutable selection and receipts')
        for plan in plans:
            verify_plan(plan)
            if plan['harness_sha256']!=harness_identity():raise ValueError('harness changed after expansion')
        bundle=manifest|dict(plans=plans)
    else:
        admissions=json.loads(args.admissions.read_text()) if args.admissions else None
        bundle=build_plans(args.plan,selections(args),disk_budget=args.disk_budget_bytes,root_seed=args.root_seed,
                           full=args.full,smoke=args.smoke,smoke_cells=args.smoke_cells,snr=args.snr,admissions=admissions,
                           extension=args.extension,revised_budget=json.loads(args.revised_budget.read_text()) if args.revised_budget else None)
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
    execute_plans(stores,validation,workers=args.workers,wall_budget=budget,resume=args.resume)
    from throughput_report import export
    generation=len(list(args.out.glob('report-*')))
    report_deadline=min(total_deadline,time.monotonic()+1800-preflight_seconds)
    try:
        rows=[]
        for store in stores:
            for cell in store.plan['cells']:
                if time.monotonic()>=report_deadline:raise TimeoutError('reporting allowance exhausted')
                rows.append(store.row(cell))
        export(args.out/f'report-{generation:06d}',rows,deadline=report_deadline)
        for store in stores:
            if time.monotonic()>=report_deadline:raise TimeoutError('reporting allowance exhausted')
            store.export()
    except TimeoutError as exc:
        exclusive_json(args.out/f'incomplete-report-{generation:06d}.json',dict(reason=str(exc),status='insufficient evidence'))
        return 1
    exclusive_json(args.out/f'timing-{generation:06d}.json',timing_receipt(rows))
    return 0 if all(r.get('valid_protocol_observation') and r.get('cleanup_status')=='ok' for r in rows) else 1
