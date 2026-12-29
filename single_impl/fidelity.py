# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native-reference evidence gate for the explicitly paced IPC surfaces."""
from contextlib import ExitStack
import json
from pathlib import Path
import time
import sys
import numpy as np
from interop_kit import sha256
from interop_ipc import run_command, cancellation, defer_termination
from single_impl.sources import validate, admit, inventory, CHECKS, HERE
from ardop.sources import environment
from single_impl.pair import Endpoint, flow_summary
from single_impl.contracts import capability


def host_equal(rows):
    return bool(rows) and all(r['native'] and r['native']==r['adapter'] for r in rows) and rows[-1]['native']==[{'native_tnc':'WRONG'}]


def receive_equal(actual,reference):
    keys=lambda rows:[(r['mode'],r['case'],r['frames']) for r in rows]
    return bool(reference) and keys(actual)==keys(reference)


def measure_pcm(samples,rate):
    """Finite-burst, unwindowed 99% equal-tail power bandwidth; PCM full scale 1."""
    x=np.asarray(samples,dtype=float)
    if not len(x) or not np.isfinite(x).all():raise ValueError('finite nonempty PCM required')
    power=np.abs(np.fft.rfft(x))**2
    power[1:len(power)-1 if len(x)%2==0 else len(power)]*=2
    total=float(power.sum());rms=float(np.sqrt(np.mean(x*x)));peak=float(np.max(np.abs(x)))
    low=high=None
    if total:
        cumulative=np.cumsum(power)/total
        low=float(np.searchsorted(cumulative,.005)*rate/len(x))
        high=float(np.searchsorted(cumulative,.995)*rate/len(x))
    db=lambda value:float(20*np.log10(value)) if value else None
    return dict(sample_rate=rate,samples=len(x),low_hz=low,high_hz=high,
                occupied_bandwidth_hz=high-low if total else None,energy_fraction=.99,
                rms_dbfs=db(rms),peak_dbfs=db(peak),crest_db=db(peak/rms) if rms else None,
                clipped_samples=int(np.count_nonzero((x>=32767/32768)|(x<=-1))),
                method='unwindowed-rfft-equal-tail/1',level_reference='PCM full scale 1; full finite burst including silence')


def mercury_measurements(directory,mode_log):
    from single_impl.audio import Convert
    names={int(line.split()[0]):line.split()[1] for line in mode_log.splitlines()
           if len(line.split())==5 and line.split()[0].isdigit()}
    rows=[]
    for path in sorted(directory.glob('*.pcm')):
        native=np.frombuffer(path.read_bytes(),dtype='<i2').astype(float)/32768
        # Include the pinned conversion filter tail, at unchanged unity gain.
        bus=Convert().up(np.pad(native,(0,64)))
        rows.append(dict(mode_index=int(path.stem),mode=names[int(path.stem)],
                         native=measure_pcm(native,8000),bus=measure_pcm(bus,48000),pcm_sha256=sha256(path)))
    return dict(rows=rows,scope='All retained HF reference vectors; not negotiated payload-level qualification.',
                throughput_eligible=False)


def qualify(kit,out):
    if kit=='data2g':raise ValueError('Data2G fidelity uses data2g native, tx and replay; admit the complete evidence explicitly')
    if kit=='aether':raise ValueError('Aether fidelity uses aether native, tx and replay; admit the complete evidence explicitly')
    if kit=='ion':raise ValueError('Ion fidelity uses ion.tx and ion.probes replay; admit the complete evidence explicitly')
    record=validate(kit,enabled=False);out=Path(out).resolve();out.mkdir(parents=True,exist_ok=False)
    checks={};differences=[]
    def save(name,value,passed):
        path=out/(name+'.json');path.write_text(json.dumps(value,indent=2)+'\n')
        checks[name]=dict(artifact=path.name,sha256=sha256(path),pass_=bool(passed))
        checks[name]['pass']=checks[name].pop('pass_')
    if kit=='mercury':
        for name,probe in zip(('adapter','native'),record['probes']):
            directory=out/name;directory.mkdir()
            with (out/(name+'.log')).open('wb') as log:
                run_command([sys.executable,'-I','-B',HERE/'reference_driver.py',probe,directory],stdout=log,stderr=log,timeout=180,check=True,cwd=directory,env=environment(directory))
        actual=inventory(out/'adapter');reference=inventory(out/'native')
        pcm={p:v for p,v in actual.items() if p.endswith('.pcm')}
        rx={p:v for p,v in actual.items() if p.endswith('.rx')}
        save('pcm',dict(adapter=pcm,native={p:reference.get(p) for p in pcm},native_mode_inventory=(out/'native.log').read_text()),
             bool(pcm) and actual.keys()==reference.keys() and all(reference[p]==v for p,v in pcm.items()))
        save('receive',dict(adapter=rx,native={p:reference.get(p) for p in rx},
                            policy='Native decode outcomes, including no-decode, must match exactly.'),
             bool(rx) and all(reference[p]==v for p,v in rx.items()))
        measurements=mercury_measurements(out/'adapter',(out/'adapter.log').read_text())
        (out/'spectrum-level.json').write_text(json.dumps(measurements,indent=2)+'\n')
        differences.append('Native reference runs pristine backend code; host reference uses the original line entry on the IPC I/O extraction. Neither reference enables device or TCP services.')
    with cancellation(),ExitStack() as cleanup:
        with defer_termination():
            endpoint=Endpoint(record,'A',out,500);cleanup.callback(endpoint.process.close)
        if kit=='freedata':
            reply,_=endpoint.process.request(dict(op='vectors'))
            save('pcm',reply['pcm'],all(r['pcm_equal'] for r in reply['pcm']) and len(reply['pcm'])>=10)
            with defer_termination():
                reference=Endpoint(record,'B',out,500);cleanup.callback(reference.process.close)
            actual_rx=[];native_rx=[]
            endpoint.process.timeout=reference.process.timeout=180
            for row in reply['pcm']:
                for silence in (True,False):
                    request=dict(op='receive-vector',mode_id=row['mode_id'],silence=silence)
                    actual_rx.append(endpoint.process.request(dict(request,reference=False))[0])
                    native_rx.append(reference.process.request(dict(request,reference=True))[0])
            save('receive',dict(adapter=actual_rx,native=native_rx,
                 policy='Exact native PHY outcomes and DSP block positions, including no-decode; '
                        'canonical mode order only within one native DSP block, preserving each mode FIFO; '
                        'independent paced callback reference with owned decoder continuations.'),
                 receive_equal(actual_rx,native_rx) and all(a['input_sha256']==b['input_sha256'] for a,b in zip(actual_rx,native_rx)))
            save('host',reply['host'],reply['host']['raw_equal'] and reply['host']['target']=='W9BBB-0')
            differences.append('Native raw command and modulator are unchanged; codec2 direct calls independently construct expected bursts. Worker RX is compared with a separately paced native callback process, including silence and decode failures. Receive probes own native decoder waits and canonicalize only inter-mode reports within one DSP block; cross-block positions and per-mode FIFO remain exact. Whole-message admission is not stream credit.')
        else:
            endpoint.process.request(dict(op='poll'))
            rows=[]
            for command in ('VERSION','BW500','BW2300','BW2750','NOTACOMMAND'):
                direct=endpoint.process.request(dict(op='native-host',hex=command.encode().hex()))[0]
                # Exercise actual native CR-fragment parser, not Python line reconstruction.
                fragmented=[]
                for fragment in ((command[:2]).encode(),(command[2:]+'\r').encode()):
                    fragmented+=endpoint.process.request(dict(op='command',hex=fragment.hex()))[0]
                rows.append(dict(command=command,native=direct,adapter=fragmented))
            save('host',rows,host_equal(rows))
        isolation=endpoint.process.request(dict(op='isolation'))[0]
        save('isolation',isolation,all(r['denied'] for r in isolation['sockets']) and isolation['device']['denied']
             and not any(r['target'].startswith('socket:') for r in isolation['descriptors']))
        before=endpoint.flow(0);start=time.monotonic();lags=[]
        for i in range(100):
            left=start+i*.01-time.monotonic()
            if left>0:time.sleep(left)
            lags.append(time.monotonic()-(start+i*.01))
            endpoint.step(np.zeros(480),i*480)
        after=endpoint.flow(48000)
        save('flow',dict(before=before,after=after,aggregate=flow_summary(kit,endpoint.flows,endpoint.events),admission='excluded; observations are not a free-space or aggregate bound proof'),
             before['throughput_eligible'] is False and after['throughput_eligible'] is False)
        timing=dict(capability=capability(kit),observed_wall_seconds=time.monotonic()-start,max_lag_seconds=max(lags),
                    native_timer_policy=('receive-probe decoder waits use owned continuations; other timers/backoff retain wall time'
                                         if kit=='freedata' else 'unchanged wall time; no virtual clock, wait or random-backoff substitution'),
                    replay='not-applicable: combined-native-step',playback='output partitions retire at their ending boundary')
        save('timing',timing,timing['capability']['reason_code']=='combined-native-step' and timing['observed_wall_seconds']>=.99)
    # Bind all retained reference artifacts as well as the check summaries.
    evidence=dict(schema='hfinterop.single-fidelity/1',kit=kit,rig=record['rig'],binding=record['binding'],checks=checks,
                  differences=differences+['Paced diagnostic only; no staged equivalence or deterministic throughput claim.'],
                  cleanup=endpoint.process.cleanup_result,
                  reference_cleanup=reference.process.cleanup_result if kit=='freedata' else None,
                  artifacts={p.relative_to(out).as_posix():sha256(p) for p in out.rglob('*') if p.is_file()})
    if any(e.process.cleanup_result.get('error') or e.process.cleanup_result['returncode']!=0 for e in ([endpoint,reference] if kit=='freedata' else [endpoint])):
        evidence['checks']['isolation']['pass']=False
    path=out/'fidelity.json';path.write_text(json.dumps(evidence,indent=2)+'\n')
    admit(kit,path)
    return evidence
