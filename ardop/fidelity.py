# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native-reference checks. Evidence is written only to an operator directory."""
import argparse
import ctypes as C
import hashlib
import json
from pathlib import Path
import subprocess
from interop_ipc import run_command
import sys
import wave
import numpy as np
from ardop.contracts import ARDOP2_KITS, BURST_KITS, local_kits, local_module
from ardop.sources import HERE, cache, pins, validate, CHECKS
from ardop.native import ArdopB
from interop_kit import sha256


def write(path,value): path.write_text(json.dumps(value,indent=2)+'\n')


def ardopb(record,out):
    source=Path(record['source_copy']);cc=record['toolchain']['path']
    core=sorted((source/'core').glob('*/*.c'))
    flags=['-O2','-std=c11','-I'+str(source),'-I'+str(source/'core')]
    reference=out/'native-tx'
    run_command([cc,*flags,str(source/'test/golden/shell_tx_wav.c'),*map(str,core),'-lm','-o',str(reference)],check=True)
    # Native data-frame reference covers every HF family and carrier count.
    frames={}
    from ardop.native import ArdopB
    station=ArdopB(next(iter(record['artifacts'])))
    f=station.lib.bench_frame;f.argtypes=[C.c_int,C.c_void_p,C.c_int,C.c_int];f.restype=C.c_int
    cases=[]
    # Use frame names from the pinned source catalog.
    text=(source/'core/codec/frame.c').read_text()
    import re
    for ft,name in re.findall(r'\[0x([0-9a-fA-F]+)\].*?"([^"\n]+)"',text):
        if any(name.startswith(m) for m in ('4FSK.','4PSK.','8PSK.','16QAM.')) and '.600' not in name and name.endswith('.E'):
            frames[int(ft,16)]=name
    for ft,name in frames.items():
        payload=bytes(range(8));wav=out/f'{ft:02x}-native.wav'
        proc=run_command([str(reference),name,'42',payload.hex(),str(wav)],capture_output=True,text=True)
        if proc.returncode: cases.append(dict(frame=ft,name=name,pass_check=False,error=proc.stderr));continue
        with wave.open(str(wav)) as w:native=np.frombuffer(w.readframes(w.getnframes()),'<i2').copy()
        length=f(ft,payload,len(payload),0x42)
        adapted=np.concatenate([station.output(min(37,length-i)) for i in range(0,length,37)]) if length>0 else np.array([])
        quantized=np.rint(adapted*32768).astype('<i2')
        (out/f'{ft:02x}-adapter.pcm16le').write_bytes(quantized.tobytes())
        cases.append(dict(frame=ft,name=name,samples=len(native),pass_check=np.array_equal(native,quantized),
                          native_sha256=hashlib.sha256(native.tobytes()).hexdigest(),adapter_sha256=hashlib.sha256(quantized.tobytes()).hexdigest(),tolerance_pcm16=0))
    write(out/'data-pcm.json',dict(cases=cases,passed=bool(cases) and all(c['pass_check'] for c in cases)))
    # The pinned native loop itself selects TX versus RX/timer service.
    # The reference substitutes only PCM device I/O; it has no copied scheduler.
    native=out/'native-runtime'
    src=[source/'shell/loop.c',source/'shell/wavwriter.c',source/'shell/runtime.c',source/'shell/host.c',source/'shell/telemetry.c',source/'shell/build.c',HERE/'ardopb/no_capture.c',HERE/'ardopb/reference.c']
    run_command([cc,*flags,*map(str,core+src),'-lm','-o',str(native)],check=True)
    write(out/'native-loop.json',dict(path='shell/loop.c',sha256=sha256(source/'shell/loop.c'),
        driver_sha256=sha256(HERE/'ardopb/reference.c'),block_native_samples=1))
    with (out/'native-runtime.txt').open('wb') as log:
        run_command([str(native),str(out/'control-native.pcm16le'),'-','caller'],stderr=log,check=True)
    # Match native sample-by-sample delivery. This intentionally differs from the
    # bus worker's block partition, making the adapter's timing/partitioning visible.
    station=ArdopB(next(iter(record['artifacts'])))
    commands=('MYCALL N0AAA','PROTOCOLMODE ARQ','LISTEN TRUE','ARQBW 500FORCED','ARQTIMEOUT 120','ARQBW 123FORCED','BOGUS','ARQCALL N0BBB 2')
    for c in commands:station.host(c,0)
    trace=[];audio=[]
    def collect(at):
        trace.extend(f'{at} {e}' for e in station.events() if e.startswith(('CMD ','PTT ','TX ')))
    collect(0)
    for at in range(0,12000*45):
        station.complete(at*4)
        if at:station.rx(np.zeros(1),at*4)
        if at:station.timer(at*4)
        collect(at);audio.append(station.output(1)[0])
    adapted=np.rint(np.asarray(audio)*32768).astype('<i2')
    native_pcm=np.fromfile(out/'control-native.pcm16le','<i2')
    (out/'control-adapter.pcm16le').write_bytes(adapted.tobytes())
    native_trace=(out/'native-runtime.txt').read_text().splitlines()
    (out/'adapter-runtime.txt').write_text('\n'.join(trace)+'\n')
    control=dict(pcm_equal=np.array_equal(native_pcm,adapted),trace_equal=native_trace==trace,
        native_trace_sha256=sha256(out/'native-runtime.txt'),adapter_trace_sha256=sha256(out/'adapter-runtime.txt'),
        samples=len(adapted),tolerance_pcm16=0,tolerance_native_samples=0)
    write(out/'control-timing.json',control)
    with (out/'native-turnaround.txt').open('wb') as log:
        run_command([str(native),str(out/'turnaround-native.pcm16le'),str(out/'control-native.pcm16le'),'listener'],stderr=log,check=True)
    station=ArdopB(next(iter(record['artifacts'])))
    commands=('MYCALL N0BBB',*commands[1:-1])
    for c in commands:station.host(c,0)
    trace=[];audio=[];collect(0)
    for at in range(0,12000*45):
        station.complete(at*4)
        if at:station.rx(native_pcm[at-1:at].astype(float)/32768,at*4)
        if at:station.timer(at*4)
        collect(at);audio.append(station.output(1)[0])
    adapted=np.rint(np.asarray(audio)*32768).astype('<i2')
    turn_native=np.fromfile(out/'turnaround-native.pcm16le','<i2')
    (out/'adapter-turnaround.txt').write_text('\n'.join(trace)+'\n')
    (out/'turnaround-adapter.pcm16le').write_bytes(adapted.tobytes())
    turnaround=dict(pcm_equal=np.array_equal(turn_native,adapted),trace_equal=(out/'native-turnaround.txt').read_text().splitlines()==trace,
        response_observed=any(' PTT 1' in line for line in trace),tolerance_native_samples=0)
    write(out/'turnaround.json',turnaround)
    return dict(data_pcm=all(c['pass_check'] for c in cases),control=control,turnaround=turnaround,reference_binary_sha256=sha256(native))


def ardopcf(record,out):
    import re
    source=Path(record['source_copy']);cc=record['toolchain']['path']
    names='ARDOPC ARDOPCommon ardopSampleArrays ARQ BusyDetect FEC FFT HostInterface Locator Modulate Packed6 RXO sdft SoundInput StationId txframe wav noise'.split()
    src=[source/'src/common'/f'{n}.c' for n in names]+[source/'lib/rockliff/rrs.c']+[HERE/'ardopcf'/f'{n}.c' for n in ('reference','platform','display')]
    native=out/'native-runtime'
    run_command([cc,*[f for f in record['build_flags'] if f not in ('-shared','-fPIC')],*map(str,src),'-lm','-o',str(native)],check=True)
    def case(name,role='caller',heard='-',command='-'):
        paths={k:out/f'{name}-{k}.pcm16le' for k in ('native','adapter')}
        for kind in paths:
            args=[str(native)] if kind=='native' else [sys.executable,'-I','-B',str(HERE/'reference_driver.py'),next(iter(record['artifacts']))]
            with (out/f'{name}-{kind}.txt').open('wb') as log:
                run_command([*args,str(paths[kind]),str(heard),role,command],stderr=log,check=True,timeout=180)
        pcm_equal=paths['native'].read_bytes()==paths['adapter'].read_bytes()
        trace_equal=(out/f'{name}-native.txt').read_bytes()==(out/f'{name}-adapter.txt').read_bytes()
        return dict(pcm_equal=pcm_equal,trace_equal=trace_equal,tolerance_pcm16=0,tolerance_native_samples=0,
                    native_sha256=sha256(paths['native']),adapter_sha256=sha256(paths['adapter']))
    control=case('control');write(out/'control-timing.json',control)
    turnaround=case('turnaround','listener',out/'control-native.pcm16le')
    turnaround['response_observed']='PTT 1' in (out/'turnaround-adapter.txt').read_text()
    write(out/'turnaround.json',turnaround)
    names=re.findall(r'"((?:4FSK|4PSK|8PSK|16QAM)\.[^"\n]*\.E)"',(source/'src/common/ARDOPC.c').read_text())
    rows=[]
    for name in dict.fromkeys(names):
        if '.600' in name:continue
        value=case(name,command=f'TXFRAME {name} 0001020304050607 0x42');value['name']=name
        rows.append(value)
    write(out/'data-pcm.json',dict(cases=rows,passed=bool(rows) and all(c['pcm_equal'] and c['trace_equal'] for c in rows)))
    return dict(control=control,turnaround=turnaround,data_pcm=bool(rows) and all(c['pcm_equal'] and c['trace_equal'] for c in rows))


def isolation(record,out):
    import os
    from ardop.isolation import wrap
    from ardop.sources import environment
    scratch=out/'isolation';scratch.mkdir()
    read,write_fd=os.pipe();os.set_inheritable(read,True)
    try:
        proc=run_command(wrap([sys.executable,'-I','-B',str(HERE/'isolation_probe.py'),str(read)],scratch),env=environment(scratch),cwd=scratch,close_fds=True,capture_output=True,text=True,timeout=30)
    finally:os.close(read);os.close(write_fd)
    value=dict(returncode=proc.returncode,stdout=proc.stdout,stderr=proc.stderr,passed=proc.returncode==0)
    # Device/config arguments are rejected before loading any native station.
    refusal=run_command(wrap([*record['launch'],'--device=/dev/tty'],scratch),env=environment(scratch),cwd=scratch,close_fds=True,capture_output=True,text=True,timeout=30)
    value['startup_refusal']=refusal.returncode!=0 and 'requires kit and prepared artifact' in refusal.stderr
    value['passed'] &= value['startup_refusal']
    write(out/'isolation.json',value)
    return value['passed']


def scheduling(record,out):
    import time
    from ardop.pair import Endpoint
    traces=[]
    for trial in range(2):
        directory=out/f'scheduling-{trial}';directory.mkdir()
        ep=Endpoint(record,'A',directory)
        try:
            commands=('MYCALL N0AAA','PROTOCOLMODE ARQ','LISTEN TRUE','ARQBW 500FORCED','ARQCALL N0BBB 2')
            if record['kit'] in BURST_KITS:
                from ardop.burst import station_commands,WARM_SECONDS
                commands=station_commands(record['kit'],'N0AAA',1000)
            for command in commands:
                ep.host(command,0)
            ep.host('MYCALL',48000)
            if record['kit'] in BURST_KITS:ep.host('BURSTCALL N0BBB 3',WARM_SECONDS*48000)
            ep.process.write_chunk=17 if trial else None
            ep.barrier(0,np.array([]));ep.process.write_chunk=None
            at=0
            while at<45*48000:
                n=min(480-at%480,ep.next_due-at if ep.next_due and ep.next_due>at else 480)
                ep.output(n);at+=n
                if trial and at%48000==0:time.sleep(.001)
                ep.barrier(at,np.zeros(n))
            traces.append(dict(events=ep.events,admissions=ep.admissions,pcm_sha256=ep.txhash.hexdigest(),samples=ep.tx_count))
        finally:ep.process.close_checked()
    write(out/'scheduling.json',dict(trials=traces,passed=traces[0]==traces[1],perturbations=['17-byte IPC writes during host admission','1-ms wall delays at sample-second boundaries']))
    return traces[0]==traces[1]


def levels(out):
    from ardop.levels import calibration,DATA_FRAMES
    fixtures={'control':np.fromfile(out/'control-native.pcm16le','<i2').astype(float)/32768}
    files={'control':out/'control-native.pcm16le'}
    for ft,name in DATA_FRAMES.items():
        candidates=(out/f'{ft:02x}-native.wav',out/f'{ft:02x}-native.pcm16le',out/f'{name}-native.pcm16le')
        path=next((p for p in candidates if p.exists()),None)
        if path is None:return False
        if path.suffix=='.wav':
            with wave.open(str(path)) as w:x=np.frombuffer(w.readframes(w.getnframes()),'<i2').astype(float)/32768
        else:x=np.fromfile(path,'<i2').astype(float)/32768
        fixtures[f'{ft:02x}']=x;files[f'{ft:02x}']=path
    value=calibration(fixtures)
    for key,path in files.items():value['frames'][key].update(artifact=path.name,artifact_sha256=sha256(path))
    write(out/'level.json',value)
    return True


def burst_levels(out,peaks):
    from ardop.levels import peak_calibration
    write(out/'level.json',peak_calibration(peaks,{name:sha256(out/name) for name in peaks}))
    return True


def main(kit,out):
    sys.dont_write_bytecode=True
    out=Path(out);out.mkdir(parents=True,exist_ok=False)
    record=validate(kit,require_enabled=False)
    checks={name:dict(pass_check=False,reason='reference not yet established') for name in CHECKS}
    checks['isolation']=dict(pass_check=isolation(record,out),artifact='isolation.json',sha256=sha256(out/'isolation.json'))
    if kit in local_kits():measurements=local_module(kit,'reference').run(record,out)
    elif kit in ('besra','m0lte',*ARDOP2_KITS):
        import importlib
        module='ardop2' if kit in ARDOP2_KITS else kit
        measurements=importlib.import_module(f'ardop.{module}_reference').run(record,out)
    else:measurements=globals()[kit](record,out)
    for name in ('control-pcm','host','timer','tx-completion'):
        checks[name]=dict(pass_check=measurements['control']['pcm_equal'] and measurements['control']['trace_equal'],artifact='control-timing.json',sha256=sha256(out/'control-timing.json'))
    checks['turnaround']=dict(pass_check=all(measurements['turnaround'][k] for k in ('pcm_equal','trace_equal','response_observed')),artifact='turnaround.json',sha256=sha256(out/'turnaround.json'))
    checks['data-pcm']=dict(pass_check=measurements['data_pcm'],artifact='data-pcm.json',sha256=sha256(out/'data-pcm.json'))
    checks['scheduling']=dict(pass_check=scheduling(record,out),artifact='scheduling.json',sha256=sha256(out/'scheduling.json'))
    passed=burst_levels(out,measurements['peaks']) if kit in BURST_KITS else levels(out)
    checks['level']=dict(pass_check=passed,artifact='level.json',sha256=sha256(out/'level.json') if passed else None)
    write(out/'assessment.json',dict(schema='hfinterop.ardop-assessment/1',rig=record['rig'],binding=record['binding'],checks=checks,
                                   enabled=False))
    if all(c.get('pass_check') for c in checks.values()):
        evidence=dict(schema='hfinterop.ardop-fidelity/1',rig=record['rig'],binding=record['binding'],
            checks={name:dict(**{'pass':True},artifact=c['artifact'],sha256=c['sha256']) for name,c in checks.items()},
            artifacts={p.name:sha256(p) for p in out.iterdir() if p.is_file() and p.name not in ('assessment.json','fidelity.json')},
            differences=['native PCM16 /32768; shared 12-to-48 kHz FIR with 128 bus-sample delay in each conversion',
                         'one frozen gain per station puts its native peak at 0.19' if kit in BURST_KITS else
                         'frozen native frame-family gains from deterministic calibration fixtures target nominal RMS 0.12',
                         'sample clock replaces device clock; rendering and playback completion are separate'])
        evidence['differences']+=dict(
            ardopcf=['coroutine preserves native synchronous sound wait and 20-ms PTT tail as consumed silence; native RX stays gated for the preceding interval',
                     'host offers during a native wait are bounded and queued in sequence; actual parser admission is acknowledged after the wait'],
            ardopb=['native pull completion dispatched only after consumption; a prefetched sample is retained for the next interval',
                    'native shell/loop.c TX branch holds RX and timers; reference executes pinned ardop_loop_step with one-sample device blocks'],
            m0lte=['Task.Run/channel continuations and turnaround delay are serialized on the sample barrier; fidelity requires exact native event order including same timestamps',
                   'native external busy-input seam remains unset; no acoustic busy-detector claim'],
            besra=['native RollingDecoder consumes every RX interval at 12 kHz; 250 ms cadence, 6 s overlap, native padding and position/verdict deduplication',
                   'passive modem/session clock fields are set at each boundary without expiring timers before RX and host stages',
                   'native PTT notifications bracket rendering; playback completion is separately owned by the sample queue; native timers held during playback'],
            **dict.fromkeys(ARDOP2_KITS,['the program file is unmodified; a library loaded beside it supplies time, waits, random numbers and host descriptors',
                   'one thread runs at a time and computation takes no time, so the program behaves as on an unloaded, very fast computer',
                   'its audio is already 48 kHz; the shared conversion filters are replaced by their delay',
                   'transmissions match the program in real time sample for sample, except the measured values inside ConAck, DataACK and DataNAK',
                   'real-time starts are compared as gaps with a tolerance; playback begins at the next bus boundary']),
            **{k:v['fidelity_differences'] for k,v in local_kits().items()}
        )[kit]
        write(out/'fidelity.json',evidence)
        from ardop.sources import admit
        admit(kit,out/'fidelity.json')
    return checks
