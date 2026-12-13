# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned offline core build, with a separate instrumented candidate."""
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from interop_kit import rig,sha256,write_receipt
from single_impl.sources import cache,digest,inventory,verify_tree

HERE=Path(__file__).resolve().parent


def pin():return json.loads((HERE/'pin.json').read_text())


def identity():
    from interop_sweep import harness_identity
    paths=[p for p in HERE.glob('*') if p.is_file()]
    paths += [HERE.parent/name for name in ('single_impl/ipc.py','single_impl/contracts.py',
        'single_impl/sources.py','ardop/isolation.py','ardop/sources.py','throughput_demand.py',
        'tests/test_staged_ion.py','tests/test_ion_admission.py','tests/test_freedata_ion_review.py')]
    return harness_identity() | {str(p.relative_to(HERE.parent)):sha256(p) for p in sorted(paths)}


def source():
    p=pin();root=cache()/'sources/ion'
    if root.exists():verify_tree(root,p['inventory_sha256']);return root
    archive=cache()/'archives'/p['archive']
    if sha256(archive)!=p['archive_sha256']:raise ValueError('Ion offline archive differs')
    root.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        tmp=Path(temp)/'ion';tmp.mkdir()
        with tarfile.open(archive) as tar:
            seen=set()
            for m in tar:
                path=Path(m.name)
                if path.is_absolute() or '..' in path.parts or str(path) in seen or not (m.isdir() or m.isfile()):
                    raise ValueError('unsafe Ion archive entry')
                seen.add(str(path));target=tmp/path
                if m.isdir():target.mkdir(parents=True,exist_ok=True)
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with tar.extractfile(m) as src,target.open('wb') as out:shutil.copyfileobj(src,out)
        verify_tree(tmp,p['inventory_sha256']);tmp.rename(root)
    return root


def build():
    if platform.system()!='Linux' or platform.machine() not in ('aarch64','arm64'):
        raise ValueError('Ion candidate requires Linux ARM64')
    if os.getpriority(os.PRIO_PROCESS,0)<19:raise ValueError('nice at least 19 required')
    compiler=shutil.which('rustc')
    if not compiler:raise ValueError('offline Rust compiler required')
    version=subprocess.check_output([compiler,'--version'],text=True).strip()
    if not version.startswith(pin()['toolchain']+' '):raise ValueError('Ion pinned Rust compiler differs: '+version)
    root=cache()/'ion';root.mkdir(parents=True,exist_ok=True)
    out=Path(tempfile.mkdtemp(prefix='candidate-',dir=root));inputs=identity();artifacts={};trees={}
    flags=['--edition=2024','-C','opt-level=2','-C','codegen-units=1','-C','panic=abort']
    for variant in ('ordinary','staged'):
        tree=out/variant;shutil.copytree(source(),tree)
        if variant=='staged':
            for rel,extra in (('station.rs','instrumentation.rs'),('station/stream.rs','stream_instrumentation.rs'),
                              ('station.rs','fixture_station.rs'),('node.rs','node_instrumentation.rs'),
                              ('audio.rs','audio_instrumentation.rs'),('stream/acq.rs','acq_instrumentation.rs')):
                path=tree/'crates/ion/src/link'/rel
                with path.open('a') as f:f.write('\n'+(HERE/extra).read_text())
            path=tree/'crates/ion/src/link/node.rs'
            text=path.read_text();anchor='        let b = self.station.poll_tx(now)?;'
            if text.count(anchor)!=1:raise ValueError('Ion native renderer anchor differs')
            path.write_text(text.replace(anchor,anchor+'\n        hfinterop_note(&b);'))
        lib=out/(variant+'-lib');lib.mkdir()
        env={k:v for k,v in os.environ.items() if not k.startswith('ION_')}|{'CARGO_PKG_VERSION':'0.1.0'}
        for name in ('ion-dsp','ion'):
            target=lib/('lib'+name.replace('-','_')+'.rlib')
            args=[compiler,*flags,'--crate-type=rlib','--crate-name',name.replace('-','_'),
                  str(tree/f'crates/{name}/src/lib.rs'),'-o',str(target)]
            if name=='ion':args+=['--extern','ion_dsp='+str(lib/'libion_dsp.rlib'),'-L','dependency='+str(lib)]
            subprocess.run(args,check=True,env=env)
            artifacts[str(target)]=sha256(target)
        programs = [('demand','bin'),('fixtures','bin'),('rx','bin'),('bridge','cdylib')] if variant=='staged' else [('reference','bin'),('rx','bin'),('bridge','cdylib')]
        for name,kind in programs:
            target=out/(('ordinary-' if variant=='ordinary' else '')+name+('.so' if kind=='cdylib' else ''))
            args=[compiler,*flags,'--crate-type='+kind,str(HERE/(name+'.rs')),
                '--extern','ion='+str(lib/'libion.rlib'),'--extern','ion_dsp='+str(lib/'libion_dsp.rlib'),
                '-L','dependency='+str(lib),'-o',str(target)]
            if variant=='ordinary':args+=['--cfg','ordinary']
            subprocess.run(args,check=True,env=env)
            artifacts[str(target)]=sha256(target)
        trees[str(tree)]=digest(inventory(tree))
    from single_impl.build import package_runtime
    runtime=package_runtime(('numpy','scipy'));runtime[sys.executable]=sha256(sys.executable)
    if inputs!=identity():raise ValueError('Ion adapter changed during build')
    r=dict(schema='hfinterop.ion-candidate/1',qualified=False,rig=rig('ion'),pin=pin(),adapter=inputs,platform=platform.platform(),
           runtime_files=runtime,python_version=sys.version,compiler=compiler,compiler_sha256=sha256(compiler),version=version,flags=flags,
           artifacts=artifacts,trees=trees,artifact=str(out/'bridge.so'),demand=str(out/'demand'),fixtures=str(out/'fixtures'),reference=str(out/'ordinary-reference'),
           ordinary_artifact=str(out/'ordinary-bridge.so'),ordinary_rx=str(out/'ordinary-rx'),staged_rx=str(out/'rx'),python=sys.executable)
    r['binding']=digest(r);write_receipt(root/'candidate.json',r)
    return r


def validate():
    r=json.loads((cache()/'ion/candidate.json').read_text())
    if (r.get('rig')!=rig('ion') or r['adapter']!=identity() or r['pin']!=pin() or r['platform']!=platform.platform() or
        r['binding']!=digest({k:v for k,v in r.items() if k!='binding'}) or sha256(r['compiler'])!=r['compiler_sha256']):
        raise ValueError('stale Ion candidate')
    if r['python_version']!=sys.version:raise ValueError('Ion Python runtime differs')
    for path,h in r['runtime_files'].items():
        if sha256(path)!=h:raise ValueError('Ion numerical runtime differs')
    for path,h in r['artifacts'].items():
        if sha256(path)!=h:raise ValueError('Ion artifact differs')
    for path,h in r['trees'].items():verify_tree(path,h)
    return r

if __name__=='__main__':build()
