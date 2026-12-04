# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Build an independent unmodified managed reference and compare native seams."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from interop_ipc import run_command
import numpy as np
from ardop.sources import HERE,cache,environment,verify_source
from ardop.ipc import Process
from ardop.levels import DATA_FRAMES
from ardop.fidelity import write

def traces_equal(expected,actual):
    # Same-boundary transitions remain causally ordered. No multiset admission.
    return expected == actual

def run(record,out):
    dotnet=record['toolchain']['path'];source=cache()/'sources/m0lte';verify_source('m0lte',source)
    directory=out/'reference-build';directory.mkdir()
    (directory/'global.json').write_text(json.dumps({'sdk':{'version':record['toolchain']['sdk'],'rollForward':'disable'}}))
    project=(HERE/'m0lte/Adapter.csproj.in').read_text().replace('@SOURCE@',str(source)).replace('@ADAPTER@',str(HERE/'m0lte')).replace('/Program.cs','/Reference.cs').replace('net10.0',record['toolchain']['framework'])
    (directory/'Adapter.csproj').write_text(project);(directory/'packages.lock.json').write_text(json.dumps(record['toolchain']['lock']))
    env=dict(os.environ,DOTNET_CLI_TELEMETRY_OPTOUT='1',DOTNET_NOLOGO='1',DOTNET_CLI_HOME=str(directory/'home'),NUGET_PACKAGES=str(directory/'nuget-expanded'))
    with (out/'reference-build.txt').open('wb') as log:
        run_command([dotnet,'restore','Adapter.csproj','--source',str(cache()/'nuget'),'--locked-mode'],cwd=directory,env=env,stdout=log,stderr=log,check=True,timeout=180)
        run_command([dotnet,'build','Adapter.csproj','--no-restore','-c','Release','-m:1','-p:BuildInParallel=false','-p:UseSharedCompilation=false','--disable-build-servers'],cwd=directory,env=env,stdout=log,stderr=log,check=True,timeout=180)
    native=directory/f"bin/Release/{record['toolchain']['framework']}/hfinterop-ardop.dll"
    artifact=next(p for p in record['artifacts'] if p.endswith('/hfinterop-ardop.dll'))
    values={}
    for name,role in (('control','caller'),('turnaround','listener')):
        with (out/f'{name}-reference.txt').open('wb') as log:
            run_command([dotnet,str(native),str(out),role],stdout=log,stderr=log,env=env,check=True,timeout=60)
        scratch=out/f'{name}-candidate';scratch.mkdir()
        p=Process([dotnet,artifact],scratch/'log',env=environment(scratch),cwd=scratch)
        try:
            commands=[f'MYCALL N0{"BBB" if role=="listener" else "AAA"}','PROTOCOLMODE ARQ','LISTEN TRUE','ARQBW 500FORCED','ARQTIMEOUT 120','ARQBW 123FORCED','BOGUS']
            if role=='caller':commands+=['ARQCALL N0BBB 2']
            reply,_=p.request(dict(op='barrier',at=0,n=0,host=[dict(kind='command',hex=c.encode().hex()) for c in commands]))
            trace=[];audio=[];at=0
            def collect(reply):trace.extend(dict(at=reply['at'],message=s) for s in reply['events'] if s.startswith(('CMD ','DATA ')))
            collect(reply)
            heard=np.zeros(12000*45) if role=='caller' else np.fromfile(out/'control-native.pcm16le','<i2').astype(float)/32768
            while at<48000*45:
                due=reply.get('next_boundary');n=min(480-at%480,due-at if due and due>at else 480,48000*45-at)
                pull,pcm=p.request(dict(op='pull',n=n),size=n*2);collect(pull);audio.extend(np.frombuffer(pcm,'<f8'))
                raw=np.zeros(n,dtype='<f8');raw[:n//4]=heard[at//4:(at+n)//4];at+=n
                reply,_=p.request(dict(op='barrier',at=at,n=n,host=[]),raw.tobytes());collect(reply)
            np.rint(np.asarray(audio)*32768).astype('<i2').tofile(out/f'{name}-adapter.pcm16le');write(out/f'{name}-adapter.json',trace)
        finally:p.close_checked()
        expected=json.loads((out/f'{name}-native.json').read_text())
        v=dict(pcm_equal=(out/f'{name}-native.pcm16le').read_bytes()==(out/f'{name}-adapter.pcm16le').read_bytes(),
               trace_equal=traces_equal(expected,trace),response_observed=any('PTT TRUE' in r['message'] for r in trace),
               tolerance_pcm16=0,tolerance_bus_samples=0,same_boundary_mapping='exact native event order, including equal timestamps')
        write(out/('control-timing.json' if name=='control' else 'turnaround.json'),v);values[name]=v
    rows=[]
    for ft in DATA_FRAMES:
        scratch=out/f'data-{ft:02x}';scratch.mkdir();p=Process([dotnet,artifact],scratch/'log',env=environment(scratch),cwd=scratch)
        try:
            reply,_=p.request(dict(op='fixture',frame=ft));length=int(next(s[8:] for s in reply['events'] if s.startswith('FIXTURE ')));audio=[]
            for start in range(0,length,120):
                n=min(120,length-start);_,pcm=p.request(dict(op='pull',n=n*4),size=n*8);audio.extend(np.frombuffer(pcm,'<f8'))
            np.rint(np.asarray(audio)*32768).astype('<i2').tofile(out/f'{ft:02x}-adapter.pcm16le')
        finally:p.close_checked()
        rows.append(dict(frame=ft,pcm_equal=(out/f'{ft:02x}-native.pcm16le').read_bytes()==(out/f'{ft:02x}-adapter.pcm16le').read_bytes()))
    write(out/'data-pcm.json',dict(cases=rows,passed=all(r['pcm_equal'] for r in rows)))
    values['data_pcm']=all(r['pcm_equal'] for r in rows)
    return values
