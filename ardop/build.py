# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit source builds. Run-time validation never calls this module."""
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from interop_kit import rig, sha256, write_receipt, CAPS
from ardop.sources import HERE, cache, fetch, stage_source, pin as source_pin, adapter_identity, inventory
from ardop.contracts import ARDOP2_KITS, capabilities, digest, local_kits


def run(argv, **kwargs):
    return subprocess.run(list(map(str, argv)), check=True, timeout=1800, **kwargs)


def compiler_identity(cc):
    version=subprocess.check_output([cc,'--version'],text=True)
    probe=subprocess.run([cc,'-print-resource-dir'],capture_output=True,text=True)
    resource=probe.stdout.strip() if probe.returncode==0 else ''
    return dict(path=cc,sha256=sha256(cc),version=version,
                resource_headers=inventory(Path(resource)/'include') if resource and (Path(resource)/'include').is_dir() else {})


def managed_target(platform_name):
    """Exact SDK and framework; macOS uses the working Microsoft cask runtime."""
    pin = json.loads((Path(__file__).with_name("sdk.json")).read_text())["platforms"][platform_name]
    return pin["version"], pin["framework"]


def build(kit, sources=()):
    for cap in CAPS: os.environ[cap]='1'
    if os.getpriority(os.PRIO_PROCESS,0)<19: os.nice(19-os.getpriority(os.PRIO_PROCESS,0))
    target=f'{sys.platform}-{platform.machine()}'
    if target not in capabilities()[kit]['targets']:
        raise RuntimeError(f'{kit}: undeclared build target {target}')
    fetch(kit, sources)
    base=cache()/kit; base.mkdir(parents=True,exist_ok=True)
    directory=Path(tempfile.mkdtemp(prefix='build-',dir=base))
    source=stage_source(kit,directory)
    inputs=adapter_identity()
    from ardop.runtime import identity
    runtime=identity()
    if kit in ('ardopb','ardopcf'):
        cc=shutil.which('clang') or shutil.which('cc')
        if not cc: raise RuntimeError('pre-provisioned C compiler required')
        artifact=directory/'libstation.dylib' if sys.platform=='darwin' else directory/'libstation.so'
        if kit=='ardopb':
            srcs=sorted((source/'core').glob('*/*.c'))
            srcs += [source/'shell/runtime.c',source/'shell/host.c',source/'shell/telemetry.c',source/'shell/build.c', HERE/'ardopb/bridge.c', HERE/'ardopb/no_capture.c']
            flags=['-O2','-std=c11','-fPIC','-shared','-I'+str(source),'-I'+str(source/'core')]
        else:
            names='ARDOPC ARDOPCommon ardopSampleArrays ARQ BusyDetect FEC FFT HostInterface Locator Modulate Packed6 RXO sdft SoundInput StationId txframe wav noise'.split()
            srcs=[source/'src/common'/f'{n}.c' for n in names]+[source/'lib/rockliff/rrs.c']+[HERE/'ardopcf'/f'{n}.c' for n in ('bridge','platform','display')]
            flags=['-O2','-std=gnu11','-fPIC','-shared','-Wno-deprecated-declarations','-Wno-pointer-sign','-Wno-incompatible-pointer-types','-I'+str(source/'src'),'-I'+str(source/'lib')]
            from ardop.ardopcf_limits import payload_limit
            flags.append(f'-DBENCH_MAX_PAYLOAD={payload_limit(source)}')
        run([cc,*flags,*srcs,'-lm','-o',artifact])
        toolchain=compiler_identity(cc)
        headers=subprocess.check_output([cc,*[f for f in flags if f not in ('-shared','-fPIC')],'-M',*map(str,srcs)],text=True)
        toolchain['headers']={p:sha256(p) for p in sorted(set(headers.replace('\\\n',' ').split())) if Path(p).is_file()}
        launch=[sys.executable,'-I','-B',str(HERE/'worker.py'),kit,str(artifact)]
    elif kit=='m0lte':
        from ardop.staging import m0lte
        m0lte(source)
        sdk_version, framework = managed_target(sys.platform)
        dotnet=os.environ.get('HFINTEROP_DOTNET') or ('/usr/local/share/dotnet/dotnet' if sys.platform == 'darwin' else str(cache()/'dotnet-10.0.107/dotnet'))
        if not Path(dotnet).is_file(): raise RuntimeError(f'.NET SDK expected at {dotnet}, detected no file; install SDK {sdk_version} and set HFINTEROP_DOTNET to its dotnet path')
        dotnet=str(Path(dotnet).resolve())
        (directory/'global.json').write_text(json.dumps({'sdk':{'version':sdk_version,'rollForward':'disable'}}))
        flags=['--configuration','Release','--no-restore','-p:BuildInParallel=false','-p:UseSharedCompilation=false','--disable-build-servers','-m:1']
        project=(HERE/'m0lte/Adapter.csproj.in').read_text().replace('@SOURCE@',str(source)).replace('@ADAPTER@',str(HERE/'m0lte')).replace('net10.0', framework)
        (directory/'Adapter.csproj').write_text(project)
        packages=json.loads((HERE/'m0lte-packages.json').read_text())
        for name, pin in packages.items():
            pkg=cache()/'nuget'/f'{name}.{pin["version"]}.nupkg'
            if not pkg.exists():
                import urllib.request
                pkg.parent.mkdir(parents=True,exist_ok=True)
                temp=pkg.with_suffix('.download')
                try:
                    with urllib.request.urlopen(f'https://api.nuget.org/v3-flatcontainer/{name}/{pin["version"]}/{pkg.name}',timeout=60) as response,temp.open('wb') as output:shutil.copyfileobj(response,output)
                    if sha256(temp)!=pin['sha256']:raise RuntimeError(f'{name} {pin["version"]} at {temp}: expected SHA-256 {pin["sha256"]}, detected {sha256(temp)}; restore the pinned package and rerun setup')
                    temp.replace(pkg)
                finally:temp.unlink(missing_ok=True)
            if sha256(pkg)!=pin['sha256']: raise RuntimeError(f'{pkg}: expected SHA-256 {pin["sha256"]}, detected {sha256(pkg)}; restore the pinned package and rerun setup')
        env=dict(os.environ,DOTNET_CLI_TELEMETRY_OPTOUT='1',DOTNET_NOLOGO='1',DOTNET_CLI_HOME=str(directory/'dotnet-home'),NUGET_PACKAGES=str(directory/'nuget-expanded'))
        sdk=subprocess.check_output([dotnet,'--version'],cwd=directory,env=env,text=True).strip()
        if sdk!=sdk_version: raise RuntimeError(f'{dotnet}: expected SDK {sdk_version}, detected {sdk}; select the required SDK with HFINTEROP_DOTNET')
        lock=HERE/'m0lte/packages.lock.json'
        locked=json.loads(lock.read_text())
        locked['dependencies'][framework]=locked['dependencies'].pop('net10.0')
        (directory/'packages.lock.json').write_text(json.dumps(locked))
        run([dotnet,'restore','Adapter.csproj','--source',cache()/'nuget','--locked-mode'],cwd=directory,env=env)
        run([dotnet,'build','Adapter.csproj',*flags],cwd=directory,env=env)
        artifact=directory/f'bin/Release/{framework}/hfinterop-ardop.dll'
        toolchain=dict(path=dotnet,sdk=sdk,framework=framework,roll_forward='disable',packages=packages,lock=json.loads((directory/'packages.lock.json').read_text()))
        toolchain['runtime_files']={str(p):sha256(p) for root in ('host/fxr','shared/Microsoft.NETCore.App') for p in sorted((Path(dotnet).parent/root).rglob('*')) if p.is_file()}
        if not toolchain['runtime_files']:raise RuntimeError('managed runtime inventory is absent')
        toolchain['runtime_files'][dotnet]=sha256(dotnet)
        launch=[sys.executable,'-I','-B',str(HERE/'worker.py'),kit,str(artifact)]
    elif kit in ARDOP2_KITS:
        cc=shutil.which('clang') or shutil.which('cc')
        if not cc: raise RuntimeError('pre-provisioned C compiler required')
        artifact=directory/'clock.so'
        flags=['-O2','-std=gnu11','-fPIC','-shared']
        run([cc,*flags,HERE/'ardop2/clock.c','-ldl','-o',artifact])
        run([cc,*flags,'-DNATIVE_TIME',HERE/'ardop2/clock.c','-ldl','-o',directory/'ports.so'])
        toolchain=compiler_identity(cc)
        launch=[sys.executable,'-I','-B',str(HERE/'worker.py'),kit,str(directory)]
    elif kit=='besra' or local_kits().get(kit,{}).get('build')=='besra':
        import importlib.metadata
        lock=json.loads((HERE/'python-lock.json').read_text())
        versions={n:importlib.metadata.version(n) for n in lock['packages']}
        # runtime.identity() already verified the shared Python/package lock.
        # The three runtime trees are selected together, without any installed fallback.
        from interop_kit import source_identity
        identity=source_identity(source)
        artifact=source/'packages/hfmodem/hfmodem/besra/arq/modem.py'
        flags=['passive','threaded=False'];toolchain=dict(python=sys.version,packages=versions,source_identity=identity)
        launch=[sys.executable,'-I','-B',str(HERE/'worker.py'),kit,str(source)]
    else: raise RuntimeError('build recipe not defined')
    if inputs!=adapter_identity(): raise RuntimeError('adapter changed during build')
    artifacts={str(artifact):sha256(artifact)}
    if kit in ARDOP2_KITS: artifacts={str(p):sha256(p) for p in (artifact,directory/'ports.so',*sorted(source.rglob('*'))) if p.is_file()}
    if kit=='m0lte': artifacts={str(p):sha256(p) for p in artifact.parent.iterdir() if p.is_file()}
    binding=dict(source=digest(source_pin(kit)),adapter=digest(inputs),artifact=digest(artifacts),platform=platform.platform(),
                 runtime=digest(runtime),toolchain=digest(toolchain),rig=digest(rig(kit)))
    receipt=dict(schema='hfinterop.ardop-build/1',kit=kit,rig=rig(kit),source=source_pin(kit),source_copy=str(source),
        source_copy_inventory=digest(inventory(source)),adapter=inputs,platform=platform.platform(),
        toolchain=toolchain,runtime=runtime,build_flags=flags,artifacts=artifacts,launch=launch,binding=binding,
        fidelity_path=None,excluded=['device backends','UI','host sockets','saved settings','file capture'])
    write_receipt(base/'candidate.json',receipt)
    return receipt

if __name__=='__main__': build(sys.argv[1])
