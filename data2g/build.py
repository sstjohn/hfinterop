# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Verified release acquisition and device-free native core build."""
import gzip
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from interop_kit import niceness,rig,sha256,write_receipt
from single_impl.sources import cache,digest,inventory,verify_tree

HERE=Path(__file__).resolve().parent


def pin():return json.loads((HERE/'pin.json').read_text())


def identity():
    from interop_sweep import harness_identity
    paths=[p for p in HERE.iterdir() if p.is_file()]
    paths += [HERE.parent/name for name in ('single_impl/audio.py','single_impl/conversion.json',
        'single_impl/ipc.py','single_impl/contracts.py','single_impl/sources.py','single_impl/build.py',
        'single_impl/campaign.py','ardop/isolation.py','ardop/sources.py','throughput_demand.py',
        'throughput_admission.py','tx_evidence.py','tests/test_data2g_admission.py','tests/test_staged_data2g.py',
        'tests/test_ideal_rigs.py','tests/test_freedata_ion_review.py','tests/test_throughput_bandwidth.py')]
    return harness_identity()|{str(p.relative_to(HERE.parent)):sha256(p) for p in sorted(paths)}


def native_environment():
    return {k:v for k,v in os.environ.items() if not k.startswith('DATA2G_')}|{'DATA2G_COMPRESS':'0','DATA2G_THREADS':'1','LC_ALL':'C','LANG':'C'}


def source(offline=False):
    p=pin();root=cache()/'sources/data2g'
    if root.exists():verify_tree(root,p['inventory_sha256']);return root
    archive=cache()/'archives'/p['archive'];archive.parent.mkdir(parents=True,exist_ok=True)
    if not archive.exists():
        if offline:raise ValueError('offline setup requires '+str(archive))
        # WHY: the pin hashes an unprefixed git archive, not a hosting service's differently wrapped tarball.
        with tempfile.TemporaryDirectory(dir=archive.parent) as d:
            repo=Path(d)/'repo'
            subprocess.run(['git','clone','--bare','--filter=blob:none',p['repository'],str(repo)],check=True)
            commit=subprocess.check_output(['git','-C',str(repo),'rev-parse',p['release']+'^{commit}'],text=True).strip()
            if commit!=p['commit']:raise ValueError('Data2G release tag differs')
            raw=subprocess.check_output(['git','-C',str(repo),'archive','--format=tar',p['commit']])
            tmp=Path(d)/p['archive'];tmp.write_bytes(gzip.compress(raw,compresslevel=p['gzip_compresslevel'],mtime=0))
            if sha256(tmp)!=p['archive_sha256']:raise ValueError('Data2G archive differs')
            tmp.replace(archive)
    if sha256(archive)!=p['archive_sha256']:raise ValueError('Data2G archive differs')
    root.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as d:
        tree=Path(d)/'source';tree.mkdir();seen=set()
        with tarfile.open(archive) as tar:
            for m in tar:
                path=Path(m.name)
                if path.is_absolute() or '..' in path.parts or str(path) in seen or not (m.isdir() or m.isfile()):
                    raise ValueError('unsafe Data2G archive entry')
                seen.add(str(path));target=tree/path
                if m.isdir():target.mkdir(parents=True,exist_ok=True)
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with tar.extractfile(m) as src,target.open('wb') as out:shutil.copyfileobj(src,out)
                    target.chmod(m.mode&0o777)
        verify_tree(tree,p['inventory_sha256']);tree.rename(root)
    return root


def build(offline=False):
    if platform.system()!='Linux' or platform.machine() not in ('aarch64','arm64'):
        raise ValueError('Data2G candidate requires Linux ARM64')
    if niceness()<19:raise ValueError('nice at least 19 required')
    cmake=shutil.which('cmake');compiler=shutil.which(os.environ.get('CXX','c++'))
    if not cmake or not compiler:raise ValueError('CMake and C++20 compiler required')
    root=cache()/'data2g';root.mkdir(parents=True,exist_ok=True)
    out=Path(tempfile.mkdtemp(prefix='candidate-',dir=root));inputs=identity();artifacts={};trees={}
    for variant in ('staged','ordinary'):
        tree=out/(variant+'-source');shutil.copytree(source(offline),tree)
        dest=out/variant
        subprocess.run([cmake,'-S',str(HERE),'-B',str(dest),'-DDATA2G_SOURCE='+str(tree),
            '-DCMAKE_CXX_COMPILER='+compiler,'-DCMAKE_BUILD_TYPE=Release'],check=True)
        targets=['bridge','probe'] if variant=='staged' else ['reference']
        subprocess.run([cmake,'--build',str(dest),'--parallel','1','--target',*targets],check=True)
        for name in targets:
            path=dest/('libbridge.so' if name=='bridge' else name);artifacts[str(path)]=sha256(path)
        trees[str(tree)]=digest(inventory(tree))
    from single_impl.build import package_runtime
    runtime=package_runtime(('numpy','scipy'));runtime[sys.executable]=sha256(sys.executable)
    libraries=subprocess.check_output(['ldd',str(out/'staged/libbridge.so')],text=True)
    for line in libraries.splitlines():
        for part in line.split():
            if part.startswith('/') and Path(part).is_file():runtime[part]=sha256(part)
    if inputs!=identity():raise ValueError('Data2G adapter changed during build')
    r=dict(schema='hfinterop.data2g-candidate/1',qualified=False,rig=rig('data2g'),pin=pin(),adapter=inputs,
        platform=platform.platform(),python=sys.executable,python_version=sys.version,runtime_files=runtime,
        toolchain={str(p):dict(sha256=sha256(p),version=subprocess.check_output([str(p),'--version'],text=True))
                   for p in (Path(cmake).resolve(),Path(compiler).resolve())},artifacts=artifacts,trees=trees,
        artifact=str(out/'staged/libbridge.so'),probe=str(out/'staged/probe'),reference=str(out/'ordinary/reference'))
    r['binding']=digest(r);write_receipt(root/'candidate.json',r);return r


def validate():
    r=json.loads((cache()/'data2g/candidate.json').read_text())
    if (r['pin']!=pin() or r['rig']!=rig('data2g') or r['adapter']!=identity() or r['platform']!=platform.platform()
        or r['python_version']!=sys.version or r['binding']!=digest({k:v for k,v in r.items() if k!='binding'})):
        raise ValueError('stale Data2G candidate')
    for path,h in (r['artifacts']|r['runtime_files']).items():
        if sha256(path)!=h:raise ValueError('Data2G artifact/runtime differs')
    for path,v in r['toolchain'].items():
        if sha256(path)!=v['sha256']:raise ValueError('Data2G toolchain differs')
    for path,h in r['trees'].items():verify_tree(path,h)
    return r
