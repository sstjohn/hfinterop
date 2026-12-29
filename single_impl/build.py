# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Explicit, atomic setup; all compilation uses verified external sources."""
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from interop_kit import CAPS, lower_priority, rig, sha256, write_receipt
from single_impl.sources import ROOT, cache, pins, fetch, inventory, digest, adapter_identity


def run(argv, **kw):
    subprocess.run(list(map(str,argv)), check=True, **kw)


def package_runtime(names):
    """Bind installed code, extension libraries, wheel libraries and metadata."""
    from importlib.metadata import distribution
    result={}
    for name in names:
        package=distribution(name)
        if not package.files:raise RuntimeError(f'runtime package inventory missing: {name}')
        for item in package.files:
            path=Path(package.locate_file(item)).resolve()
            if path.suffix=='.pyc':continue
            result[str(path)]=sha256(path)
    return result


def build(kit, *, offline=False):
    if kit=='data2g':
        from data2g.build import build as build_data2g
        return build_data2g(offline=offline)
    if kit=='aether':
        from aether.build import build as build_aether
        return build_aether(offline=offline)
    if kit=='ion':
        from ion.build import build as build_ion
        return build_ion()
    from single_impl.contracts import KITS
    if kit not in KITS:raise ValueError('unknown kit')
    if platform.system()!='Linux':raise RuntimeError('platform-unqualified: Linux required')
    try:lower_priority()
    except OSError:pass
    os.environ.update(dict.fromkeys((*CAPS,'NUMBA_NUM_THREADS','RAYON_NUM_THREADS'),'1'))
    os.environ['PYTHONDONTWRITEBYTECODE']='1'
    base=cache()/kit;base.mkdir(parents=True,exist_ok=True)
    directory=Path(tempfile.mkdtemp(prefix='build-',dir=base))
    inputs=adapter_identity(kit)
    names=[kit] if kit=='mercury' else ['freedata','codec2']
    for name in names: shutil.copytree(fetch(name,offline=offline),directory/name)
    cc=shutil.which('gcc');cmake=shutil.which('cmake')
    if not cc:raise RuntimeError('gcc required')
    toolchain=dict(cc=cc,version=subprocess.check_output([cc,'--version'],text=True),python=sys.version,
                   machine=platform.machine(),flags=[],packages={})
    if kit=='mercury':
        from mercury.staging import stage
        source=directory/'mercury';stage(source)
        flags=['MERCURY_HOST=daemon','ARQ_CRYPTO=0','WS_TLS=0','HAVE_HAMLIB=0',
               'EXTRA_CFLAGS=-fPIC',f'INIPARSER_CFLAGS=-I{source}/common/iniparser']
        toolchain['flags']=flags
        run(['make','-j1','libmercury_host.a',*flags],cwd=source)
        includes=['host','common','common/iniparser','modem','modem/freedv','audioio',
                  'datalink_arq','data_interfaces','gui_interface','radio_io','datalink_broadcast']
        artifact=directory/'mercury.so'
        run([cc,'-shared','-fPIC','-O2',*[f'-I{source/i}' for i in includes],ROOT/'mercury/bridge.c',
             '-Wl,--whole-archive',source/'libmercury_host.a','-Wl,--no-whole-archive',
             source/'modem/freedv/libfreedvdata.a',source/'common/iniparser/iniparser.c',
             source/'common/iniparser/dictionary.c',source/'common/ring_buffer_posix.c',source/'common/shm_posix.c',
             '-lm','-lpthread','-o',artifact])
        reference=directory/'native-reference'
        shutil.copytree(fetch('mercury',offline=True),reference)
        ref_flags=[f.replace(str(source),str(reference)) for f in flags]
        run(['make','-j1','libmercury_host.a',*ref_flags],cwd=reference)
        probes=[]
        for name,tree in (('adapter',source),('native',reference)):
            probe=directory/(name+'-vectors')
            run([cc,'-O2',*[f'-I{tree/i}' for i in includes],ROOT/'mercury/reference.c',
                 '-Wl,--whole-archive',tree/'libmercury_host.a','-Wl,--no-whole-archive',
                 tree/'modem/freedv/libfreedvdata.a',tree/'common/iniparser/iniparser.c',
                 tree/'common/iniparser/dictionary.c',tree/'common/ring_buffer_posix.c',tree/'common/shm_posix.c',
                 '-lm','-lpthread','-o',probe])
            probes.append(probe)
        python=sys.executable
    else:
        source=directory/'freedata';codec=directory/'codec2';out=directory/'codec-build'
        flags=['-DCMAKE_BUILD_TYPE=Release','-DBUILD_SHARED_LIBS=ON','-DUNITTEST=OFF','-DLPCNET=OFF']
        toolchain['flags']=flags;toolchain['cmake']=subprocess.check_output([cmake,'--version'],text=True)
        run([cmake,'-S',codec,'-B',out,*flags]);run([cmake,'--build',out,'--target','codec2','-j1'])
        library=next(p for p in (out/'src').glob('libcodec2.so.*') if p.is_file() and not p.is_symlink())
        # Exactly one source-built codec library; no glob fallback to bundled/prebuilt objects.
        libdir=source/'freedata_server/lib';shutil.rmtree(libdir);libdir.mkdir()
        artifact=libdir/'libcodec2.so';shutil.copy2(library,artifact)
        venv=directory/'venv';run([sys.executable,'-m','venv','--copies',venv]);python=str(venv/'bin/python')
        wheels=cache()/'wheels';wheels.mkdir(exist_ok=True)
        lock=ROOT/'freedata/requirements.lock'
        if not offline:run([python,'-m','pip','download','--only-binary=:all:','--require-hashes','-r',lock,'-d',wheels])
        run([python,'-m','pip','install','--no-index','--find-links',wheels,'--require-hashes','-r',lock])
        toolchain['packages']=json.loads(subprocess.check_output([python,'-m','pip','list','--format=json'],text=True))
    # Native runtime dependencies are hashed, as is the selected Python executable.
    runtime={str(Path(p).resolve()):sha256(Path(p).resolve()) for p in (python,cc)}
    if kit=='mercury':runtime.update(package_runtime(('numpy','scipy')))
    for binary in (artifact,python):
        output=subprocess.check_output(['ldd',str(binary)],text=True)
        for word in output.split():
            if word.startswith('/') and Path(word).is_file():runtime[word]=sha256(word)
    # Trees include all source and generated build inputs, excluding dispensable
    # bytecode and symlink aliases made by CMake/venv. Hash files via their targets.
    trees={str(directory/name):digest(inventory(directory/name)) for name in names}
    if kit=='mercury':trees[str(reference)]=digest(inventory(reference))
    if kit=='freedata':
        site=next((directory/'venv/lib').glob('python*/site-packages'))
        for p in site.rglob('__pycache__'):shutil.rmtree(p)
        trees[str(site)]=digest(inventory(site))
    if inputs!=adapter_identity(kit):raise RuntimeError('adapter changed during build')
    record=dict(schema='hfinterop.single-build/1',kit=kit,rig=rig(kit),sources={n:pins()[n] for n in names},
                adapter=inputs,platform=platform.platform(),toolchain=toolchain,
                artifacts={str(artifact):sha256(artifact)},runtime_files=runtime,trees=trees,
                source=str(source),artifact=str(artifact),python=str(python),fidelity_path=None,
                launch=[str(python),'-I','-B',str(ROOT/'single_impl/worker.py'),kit,str(source),str(artifact)])
    if kit=='mercury':
        record['probes']=[str(p) for p in probes]
        record['artifacts'].update({str(p):sha256(p) for p in probes})
    record['binding']=digest({k:v for k,v in record.items() if k!='fidelity_path'})
    write_receipt(base/'candidate.json',record)
    return record

if __name__=='__main__':build(sys.argv[1],offline='--offline' in sys.argv)
