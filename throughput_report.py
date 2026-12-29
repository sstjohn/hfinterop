# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Local descriptive tables and pointwise intervals, partitioned before comparison."""
import csv
import itertools
import json
import time
from collections import Counter
from pathlib import Path
from interop_sweep import canonical,digest,exclusive_json,EvidenceCache
from interop_metrics import aggregate,flatten,requested_level_eligible
from throughput_metrics import probability,goodput_interval,paired_interval,spectrum_reference
from throughput_admission import comparison_group, SCHEMA, LEVEL_POLICY, PEAK_TARGET, LEVEL_TOLERANCE_DB
from throughput_plan import PLANS
from throughput_demand import facts as demand_facts

AXES={'protocol','endpoint_a','endpoint_b','setting','setting_identity'}


def contract_mismatches(a,b):
    aa,bb=flatten(a),flatten(b);missing=object()
    axes = AXES | ({'p4_cache'} if a.get('protocol') != b.get('protocol') else set())
    return sorted(k for k in aa.keys()|bb.keys() if k not in axes and aa.get(k,missing)!=bb.get(k,missing))


def contract(cell,*,group=None):
    r=cell['resolved']
    if group is None:group,_=comparison_group(cell)
    def channel(c):
        # Only the raw setting/measurement-derived guard is a setting axis. All
        # impairment, gain, filtering and stochastic conventions remain fixed.
        return {k:v for k,v in c.items() if k not in ('root_seed_hex','realization_group','replicate','signal_band_hz')} if c else None
    admissions=r.get('throughput_admissions',[])
    controls=[a.get('controls_mapping') if a else None for a in admissions]
    value = dict(group,protocol=cell['protocol'],endpoint_a=cell['a'],endpoint_b=cell['b'],setting=cell['bandwidth_hz'],
                setting_identity=r.get('setting_identity', str(cell['bandwidth_hz'])),
                workload=r['workload'],payload_sha256=r['payload_sha256'],clock=r['clock'],
                observation_samples=r['observation_samples'],filter=r['filter'],channel=channel(cell['channel']),
                reverse_channel=channel(cell['reverse_channel']),native_controls=r['native_controls'],
                control_semantics=controls,timing={k:v for k,v in r['deadlines'].items() if k!='wall_seconds'},
                calibration_policy='active-rms-0.12-within-0.10dB/1')
    if any(a and a.get('schema') == SCHEMA for a in admissions):
        value['calibration_policy'] = [dict(policy=LEVEL_POLICY, peak_target=PEAK_TARGET,
                                            tolerance_db=LEVEL_TOLERANCE_DB, target_scope='setting-maximum')
            if a and a.get('schema') == SCHEMA else 'active-rms-0.12-within-0.10dB/1' for a in admissions]
    if cell['channel']['schema']=='hfinterop.channel/2':
        from propagation import comparison_fields
        value['propagation']=comparison_fields(cell)
    if cell['protocol'] == 'pactor4':
        value['p4_cache'] = [(e.get('source_receipt') or {}).get('p4_cache')
                             for e in r.get('endpoints', [])]
    return value


def level_facts(admissions):
    """Per-frame RMS differences accompany the opt-in peak contract."""
    if not any(a and a.get('schema') == SCHEMA for a in admissions):
        return {}
    endpoints = []
    for admission in admissions:
        kinds = {m['id']: m.get('kind') for m in (admission or {}).get('modes', [])}
        endpoints.append([dict(mode=b['mode'], kind=kinds.get(b['mode']), fixture_seed=b['fixture_seed'],
                               rms=b.get('rms'), rms_offset_db=b.get('level_db'), peak=b.get('peak'),
                               peak_offset_db=b.get('peak_db'), peak_shortfall_db=b.get('peak_shortfall_db'))
                          for b in (admission or {}).get('bursts', [])])
    return dict(endpoint_fixture_levels=endpoints)


def observation_blocked_reasons(row):
    reasons=[f'{field}={row.get(field,"unknown")}' for field in ('infrastructure_status','cleanup_status')
             if row.get(field)!='ok']
    if not row.get('valid_protocol_observation'):
        reasons.append(f'valid_protocol_observation={row.get("valid_protocol_observation",False)}')
    if not requested_level_eligible(row):
        reasons.append('requested-level-not-delivered')
    return reasons


def summarize(rows,*,evidence_cache=None):
    evidence_cache=EvidenceCache() if evidence_cache is None else evidence_cache
    groups={};seen=set();ceilings={}
    for row in rows:
        c=row['condition'];r=c['resolved']
        comparison,blocked=comparison_group(c,evidence_cache=evidence_cache)
        condition=contract(c,group=comparison);key=digest(condition)
        seed=(c['channel']['root_seed_hex'],c['channel']['realization_group'],c['replicate'])
        if (key,seed) in seen:raise ValueError('duplicate realization; retries are not independent evidence')
        seen.add((key,seed))
        group=groups.setdefault(key,dict(condition=condition,rows=[],pairs={},blocked=set(),observation_blocked=set()))
        group['rows'].append(row)
        group['blocked'].update(blocked);group['blocked'].update(r['comparison']['blocked_reasons'])
        failures=observation_blocked_reasons(row)
        group['observation_blocked'].update(failures)
        if not failures:
            group['pairs'][seed]=row['useful_bits']*48000/r['observation_samples']
        if not blocked:
            comparison_key=digest(r['comparison']['group'])
            rate=max(m['rate_ceiling_bps'] for a in r['throughput_admissions'] for m in a['modes'])
            ceilings[comparison_key]=max(ceilings.get(comparison_key,0),rate)
    table=[];pair_rows=[];incompatible=[]
    for key,g in groups.items():
        condition=g['condition'];rr=g['rows'];c=rr[0]['condition'];r=c['resolved'];w=r['workload']
        valid=[x for x in rr if x.get('valid_protocol_observation') and requested_level_eligible(x)]
        measured=[x for x in rr if x.get('cpu_complete') and not observation_blocked_reasons(x)]
        cpu=sum(x['cpu_user_seconds']+x['cpu_system_seconds'] for x in measured) if measured else None
        endpoint_measured=[x for x in rr if x.get('cpu_endpoint_complete') and not observation_blocked_reasons(x)]
        endpoint_cpu=sum(x['cpu_a_seconds']+x['cpu_b_seconds'] for x in endpoint_measured) if endpoint_measured else None
        rate=ceilings.get(digest(r['comparison']['group'])) if not g['blocked'] else None
        full=w['profile']=='full';target=PLANS['throughput-hf/1' if full else 'characterize-hf/1']
        clean=not c['channel']['noise_enabled']
        if c['channel']['schema']=='hfinterop.channel/2':
            from propagation import clock_settings
            from interop_channel import spec_from_dict, PRESETS
            clean=clean and c['channel']['model'] not in PRESETS and not (c['channel']['path_profile']=='short+long/1' and c['channel']['echo_spread_hz']) and not any(s.drift_ppm for s in clock_settings(spec_from_dict(c['channel'])))
        # Faults and pacing make a noise-free channel neither clean nor repeatable.
        channel_clean=clean
        clean=clean and 'audio_faults' not in c and not (r.get('realtime') or {}).get('paced')
        precision=goodput_interval(list(g['pairs'].values()),ceiling=rate,requested=len(rr),target=target[1])
        status='deterministic repeatability' if clean and valid else precision['status']
        reasons=g['blocked']|g['observation_blocked']
        if g['observation_blocked']:status='insufficient evidence'
        a=aggregate(rr,requested=len(rr))
        connections=probability(sum(bool(x.get('connected')) for x in valid),len(valid))
        delivery=probability(sum(x.get('protocol_outcome')=='delivery' for x in valid),len(valid))
        # Conservative objective includes probability precision and complete observations.
        prob_met=bool(valid) and len(valid)==len(rr) and 1.959964/(2*(len(valid)+1.959964**2)**.5)<=target[0]
        if not clean:
            if w['profile']=='smoke':reasons.add('smoke workload is not comparison evidence')
            if not prob_met:reasons.add('probability precision objective not met')
            if not precision['objective_met']:reasons.add('goodput precision objective not met')
            if reasons:status='insufficient evidence'
        name='identity' if c['channel']['model']=='identity/1' else 'filtered-clean' if channel_clean else c['channel']['model']
        name+=' +faults'*('audio_faults' in c)+' +front-end'*('front_end' in c)+' +paced'*bool((r.get('realtime') or {}).get('paced'))
        t=dict(group_id=key,protocol=c['protocol'],pair=c['a']+' / '+c['b'],series=condition['series'],setting_hz=c['bandwidth_hz'],
               setting_identity=condition['setting_identity'],
               occupied_class_hz=condition['occupied_class_hz'],surface=' / '.join(condition['surfaces']),caller=c['caller'],
               direction=r['directions'][0],channel=name,snr_db=None if channel_clean else c['channel']['snr_db'],
               headroom_profile=c['channel']['headroom_profile'],receive_gain=c['channel']['receive_gain'],
               reverse_headroom_profile=(c['reverse_channel'] or c['channel'])['headroom_profile'],
               reverse_receive_gain=(c['reverse_channel'] or c['channel'])['receive_gain'],
               offset_hz=c['channel']['offset_hz'],drift_hz_per_s=c['channel']['drift_hz_per_s'],
               n=precision['n'],requested=len(rr),missing=len(rr)-len(valid),status=status,
               observation_seconds=sum(x.get('observation_samples',r['observation_samples']) for x in valid)/48000,
               useful_bits=sum(x.get('useful_bits',0) for x in valid),budget_goodput_bps=a['aggregate_budget_goodput_bps'],
               cpu_seconds=cpu,cpu_measured_count=len(measured),
               useful_bits_per_cpu_second=sum(x.get('useful_bits',0) for x in measured)/cpu if cpu else None,
               endpoint_cpu_seconds=endpoint_cpu,endpoint_cpu_measured_count=len(endpoint_measured),
               useful_bits_per_endpoint_cpu_second=sum(x.get('useful_bits',0) for x in endpoint_measured)/endpoint_cpu if endpoint_cpu else None,
               completion_goodput_bps=a['directions'][r['directions'][0]]['completion_conditioned_goodput_bps'],
               interval95=None if clean else precision['interval95'],half_width_bps=None if clean else precision['half_width_bps'],
               ceiling_bps=rate,connection=connections,delivery=delivery,
               objective_met=status=='objective met',workload_limited=sum(x.get('workload_limited',False) for x in rr),
               categories=dict(Counter(x.get('termination') or x.get('infrastructure_status') for x in rr)),
               infrastructure_categories=dict(Counter(x.get('infrastructure_status','unknown') for x in rr)),
               cleanup_categories=dict(Counter(x.get('cleanup_status','unknown') for x in rr)),
               blocked_reasons=sorted(reasons),condition=condition)
        t.update(spectrum_reference(c))
        t.update(demand_facts(r.get('throughput_admissions',[])))
        t.update(level_facts(r.get('throughput_admissions',[])))
        if 'propagation' in condition:
            t.update(propagation_id=digest(condition['propagation']),propagation_conditions=condition['propagation'])
        table.append(t);g['table']=t
    for left,right in itertools.combinations(groups.values(),2):
        mismatches=contract_mismatches(left['condition'],right['condition'])
        if mismatches:
            a,b=left['table'],right['table']
            if all(a[k]==b[k] for k in ('channel','snr_db','caller','direction','occupied_class_hz','series')):
                incompatible.append(dict(baseline=a['group_id'],comparison=b['group_id'],mismatches=mismatches))
            continue  # distinct facets, never pooled
        a,b=left['table'],right['table']
        if a['snr_db'] is None:continue
        ceiling=max(a['ceiling_bps'] or 0,b['ceiling_bps'] or 0) or None
        def admissible_pairs(g):
            return {} if g['blocked'] or g['condition']['workload']['profile']=='smoke' else g['pairs']
        pair=paired_interval(admissible_pairs(left),admissible_pairs(right),ceiling=ceiling,
                             requested=max(a['requested'],b['requested']),target=.15 if left['condition']['workload']['profile']=='full' else .5)
        reasons=set(a['blocked_reasons'])|set(b['blocked_reasons'])
        if pair['missing_pairs']:reasons.add('missing admissible pairs')
        if not pair['objective_met']:reasons.add('paired precision objective not met')
        if reasons:pair.update(status='insufficient evidence',objective_met=False)
        pair['blocked_reasons']=sorted(reasons)
        pair_rows.append(dict(baseline=a['group_id'],comparison=b['group_id'],**pair))
    return dict(schema='hfinterop.throughput-report/2' if any('propagation' in g['condition'] for g in groups.values()) else 'hfinterop.throughput-report/1',table=table,paired_differences=pair_rows,incompatible_comparisons=incompatible,
                interpretation='Pointwise bounds; controls describe repeatability. Missing observations are not assumed random.')


def export(directory,rows,*,deadline=None,evidence_cache=None):
    if deadline is not None and time.monotonic()>=deadline:raise TimeoutError('reporting allowance exhausted')
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    report=summarize(rows,evidence_cache=evidence_cache);exclusive_json(directory/'throughput.json',report)
    with (directory/'observations.jsonl').open('xb') as f:
        for row in rows:f.write(canonical(row|dict(spectrum=spectrum_reference(row['condition']),
            native_round_demand=demand_facts(row['condition']['resolved'].get('throughput_admissions',[]))))+b'\n')
    fields=list(dict.fromkeys(k for row in report['table'] for k in row if k!='condition'))
    with (directory/'throughput.csv').open('x',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
        for r in report['table']:writer.writerow({k:canonical(r[k]).decode() if isinstance(r.get(k),(list,dict)) else r.get(k) for k in fields})
    lines=['Throughput bench: local observations','Budget rate = verified unique application bits / full observation budget.',report['interpretation']]
    if report['schema']=='hfinterop.throughput-report/2':
        lines.extend('Unavailable: '+reason for reason in sorted({reason for r in report['table'] for reason in r['blocked_reasons']}))
        lines.extend('Incompatible: '+', '.join(c['mismatches']) for c in report['incompatible_comparisons'])
    lines.extend(f"{r['protocol']} {r['pair']} {r['setting_hz']} Hz [{r['setting_identity']}] {r['channel']} SNR{r['snr_reference_hz']}={r['snr_db']}: "
                 f"headroom A->B={r['headroom_profile']} (gain {r['receive_gain']}), B->A={r['reverse_headroom_profile']} (gain {r['reverse_receive_gain']}); "
                 f"{r['budget_goodput_bps']} bit/s; measured Bmax={r['occupied_bandwidth_hz']} Hz; "
                 f"native round demand A/B={r['endpoint_native_round_demand_bytes']} bytes; host high/reference-low={r['shared_host_high_watermark']}/{r['shared_host_low_watermark_reference']}; "
                 f"Shannon={r['shannon_capacity_bps']} bit/s ({r['shannon_status']}, SNR{r['snr_reference_hz']}={r['shannon_snr_db']}); "
                 f"n={r['n']}/{r['requested']}; {r['status']}; missing={r['missing']}" for r in report['table'])
    (directory/'summary.txt').write_text('\n'.join(lines)+'\n')
    plots(directory,report['table'],deadline=deadline)
    return report


def plots(directory,table,*,deadline=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    facets={}
    for row in table:
        facet=tuple(row.get(k,'disabled') for k in ('channel','occupied_class_hz','surface','caller','direction','offset_hz','drift_hz_per_s','series','propagation_id','headroom_profile','receive_gain','reverse_headroom_profile','reverse_receive_gain'))
        # Appended only off the default so existing plot names stay stable.
        if row['snr_reference_hz']!=2500:facet+=(row['snr_reference_hz'],)
        facets.setdefault(facet,[]).append(row)
    for facet,rows in facets.items():
        if deadline is not None and time.monotonic()>=deadline:raise TimeoutError('reporting allowance exhausted')
        fig,axes=plt.subplots(2,1,figsize=(9,7),layout='constrained')
        for metric,ax in zip(('budget_goodput_bps','completion_goodput_bps'),axes):
            series={}
            for row in rows:series.setdefault((row['protocol'],row['pair'],row['setting_hz'],row.get('setting_identity',str(row['setting_hz']))),[]).append(row)
            for j,(label,values) in enumerate(sorted(series.items())):
                values=sorted(values,key=lambda r:r['snr_db'] if r['snr_db'] is not None else -1)
                present=[r for r in values if r[metric] is not None]
                xx=[r['snr_db'] if r['snr_db'] is not None else j for r in present]
                yy=[r[metric] for r in present]
                errors=None
                if metric=='budget_goodput_bps' and present and all(r['interval95'] is not None for r in present):
                    errors=[[r[metric]-r['interval95'][0] for r in present],[r['interval95'][1]-r[metric] for r in present]]
                ax.errorbar(xx,yy,yerr=errors,fmt='o',capsize=4,label=f'{label[0]} {label[1]} / {label[2]} Hz' + (f' [{label[3]}]' if label[3] != str(label[2]) else ''))
            ax.set_ylabel(('Budget' if metric=='budget_goodput_bps' else 'Completion-conditioned')+' bit/s')
            ax.set_xlabel('Clean control (separate point)' if all(r['snr_db'] is None for r in rows) else f"SNR{rows[0]['snr_reference_hz']} (dB)")
            ax.grid(alpha=.25);ax.legend(fontsize=7)
        fig.suptitle(f'{facet[0]} | occupied ≤{facet[1]} Hz | {facet[2]}\ncaller {facet[3]} | {facet[4]} | offset {facet[5]} Hz | drift {facet[6]} Hz/s | {facet[7]}\nheadroom A->B {facet[9]} (gain {facet[10]}) | B->A {facet[11]} (gain {facet[12]})')
        fig.text(.01,.001,'Points only; gaps are not interpolated. See tables for n, missingness, failures and admission status.',fontsize=7)
        for suffix in ('svg','png'):fig.savefig(Path(directory)/(digest(facet)+'.'+suffix),dpi=120)
        plt.close(fig)
