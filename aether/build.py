# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Hash-strict setup; imports and preflight never fetch or build."""
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from interop_kit import niceness,rig,sha256,write_receipt
from single_impl.sources import cache,digest,inventory,verify_tree

HERE=Path(__file__).resolve().parent


def pin():return json.loads((HERE/'pin.json').read_text())


def require_pin(p):
    if (not re.fullmatch('[0-9a-f]{40}',p.get('commit') or '') or
        any(not re.fullmatch('[0-9a-f]{64}',p.get(k) or '') for k in ('archive_sha256','inventory_sha256'))):
        raise ValueError('Aether release pin unresolved: full commit, archive and inventory digests required')
    if p['commit']!=p.get('requested_commit'):raise ValueError('Aether requested release differs')
    if p.get('archive')!=f"aether-{p['commit']}.tar.gz":
        raise ValueError('Aether archive name differs')
    if p.get('archive_format')!='git archive --format=tar COMMIT; gzip mtime=0':
        raise ValueError('Aether archive format differs')


def identity():
    from interop_sweep import harness_identity
    paths=[p for p in HERE.iterdir() if p.is_file()]
    paths += [HERE.parent/name for name in ('single_impl/contracts.py','single_impl/ipc.py',
        'single_impl/build.py','single_impl/sources.py','single_impl/fidelity.py','single_impl/campaign.py','ardop/isolation.py','ardop/sources.py','tx_evidence.py',
        'tests/test_aether_admission.py','tests/test_staged_aether.py','tests/test_ideal_rigs.py')]
    return harness_identity()|{str(p.relative_to(HERE.parent)):sha256(p) for p in sorted(paths)}


def source(*,offline=False):
    p=pin();require_pin(p);root=cache()/'sources/aether'
    if root.exists():verify_tree(root,p['inventory_sha256']);return root
    archive=cache()/'archives'/p['archive']
    if not archive.exists():
        raise ValueError('Aether offline archive absent: '+str(archive))
    if sha256(archive)!=p['archive_sha256']:raise ValueError('Aether archive digest differs')
    root.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as temp:
        tree=Path(temp)/'source';tree.mkdir();seen=set()
        with tarfile.open(archive) as tar:
            for member in tar:
                path=Path(member.name)
                if path.is_absolute() or '..' in path.parts or not (member.isfile() or member.isdir()):
                    raise ValueError('unsafe Aether archive entry')
                if not path.parts:raise ValueError('empty Aether archive entry')
                # The pinned git archive has no enclosing directory (Ion format).
                if str(path)=='.':raise ValueError('empty Aether archive entry')
                if str(path) in seen:raise ValueError('duplicate Aether archive entry')
                seen.add(str(path));target=tree/path
                if member.isdir():target.mkdir(parents=True,exist_ok=True)
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with tar.extractfile(member) as src,target.open('wb') as out:shutil.copyfileobj(src,out)
                    target.chmod(member.mode&0o777)
        verify_tree(tree,p['inventory_sha256']);tree.rename(root)
    return root


def build(*,offline=False):
    require_pin(pin())
    if platform.system()!='Linux' or platform.machine() not in ('aarch64','arm64'):
        raise ValueError('Aether candidate requires Linux ARM64')
    if niceness()<19:raise ValueError('nice at least 19 required')
    pristine=source(offline=offline);inputs=identity()
    root=cache()/'aether';root.mkdir(parents=True,exist_ok=True)
    out=Path(tempfile.mkdtemp(prefix='candidate-',dir=root));artifacts={};trees={};versions={}
    for tool in ('cargo','rustc'):
        path=shutil.which(tool)
        if not path:raise ValueError(tool+' required')
        versions[tool]=dict(path=path,sha256=sha256(path),version=subprocess.check_output([path,'--version'],text=True).strip())
    env={k:v for k,v in os.environ.items() if not k.startswith(('AETHER_','RUSTFLAGS','CARGO_ENCODED_RUSTFLAGS'))}
    env.update(CARGO_BUILD_JOBS='1',RUSTFLAGS='-C codegen-units=1',RAYON_NUM_THREADS='1')
    programs={}
    for variant in ('ordinary','staged'):
        tree=out/variant;shutil.copytree(pristine,tree);core=tree/'core';package=core/'hfinterop'
        package.mkdir()
        for name in ('native.rs','wire.rs','reference.rs','session.rs'):
            shutil.copyfile(HERE/name,package/name)
        manifest=(HERE/'Cargo.toml.in').read_text()
        if variant=='ordinary':
            manifest=manifest.replace('[lib]\npath = "bridge.rs"\ncrate-type = ["cdylib"]\n\n','')
            manifest=manifest.replace('[[bin]]\nname = "aether-fixtures"\npath = "fixtures.rs"\n\n','')
        else:
            for name in ('bridge.rs','fixtures.rs'):shutil.copyfile(HERE/name,package/name)
            with (core/'aether-link/src/granted.rs').open('a') as f:f.write('\n'+(HERE/'instrumentation.rs').read_text())
        (package/'Cargo.toml').write_text(manifest)
        workspace=core/'Cargo.toml';text=workspace.read_text();anchor='members = ["aether-fec", "aether-phy", "aether-phy-fm", "aether-link", "aether-packet", "aether-chat", "aetherd"]'
        if text.count(anchor)!=1:raise ValueError('Aether workspace anchor differs')
        workspace.write_text(text.replace(anchor,anchor[:-1]+', "hfinterop"]'))
        lock=core/'Cargo.lock'
        with lock.open('a') as f:
            f.write('\n[[package]]\nname = "hfinterop-aether"\nversion = "0.1.0"\ndependencies = [\n "aether-link",\n "aether-phy",\n "aetherd",\n "serde_json",\n]\n')
        target=out/(variant+'-target')
        command=[versions['cargo']['path'],'build','--locked','--release','--target-dir',str(target),'-p','hfinterop-aether']
        if offline:command.append('--offline')
        subprocess.run(command,cwd=core,env=env,check=True)
        for name in (('aether-reference','aether-native-session') if variant=='ordinary' else ('libhfinterop_aether.so','aether-fixtures')):
            path=target/'release'/name;artifacts[str(path)]=sha256(path);programs[variant+'-'+name]=str(path)
        trees[str(tree)]=digest(inventory(tree))
    from single_impl.build import package_runtime
    runtime=package_runtime(('numpy','scipy'));runtime[sys.executable]=sha256(sys.executable)
    if inputs!=identity():raise ValueError('Aether adapter changed during build')
    r=dict(schema='hfinterop.aether-candidate/1',qualified=False,rig=rig('aether'),pin=pin(),adapter=inputs,
        platform=platform.platform(),python=sys.executable,python_version=sys.version,runtime_files=runtime,
        compilers=versions,artifacts=artifacts,trees=trees,flags=env['RUSTFLAGS'],
        artifact=programs['staged-libhfinterop_aether.so'],fixtures=programs['staged-aether-fixtures'],
        reference=programs['ordinary-aether-reference'],native_session=programs['ordinary-aether-native-session'])
    r['binding']=digest(r);write_receipt(root/'candidate.json',r);return r


def validate():
    require_pin(pin())
    r=json.loads((cache()/'aether/candidate.json').read_text())
    if (platform.system()!='Linux' or platform.machine() not in ('aarch64','arm64') or
        r['rig']!=rig('aether') or r['pin']!=pin() or r['adapter']!=identity() or r['platform']!=platform.platform() or
        r['python_version']!=sys.version or r['binding']!=digest({k:v for k,v in r.items() if k!='binding'})):
        raise ValueError('stale Aether candidate')
    for group in ('artifacts','runtime_files'):
        for path,h in r[group].items():
            if sha256(path)!=h:raise ValueError('Aether artifact/runtime differs')
    for compiler in r['compilers'].values():
        if sha256(compiler['path'])!=compiler['sha256']:raise ValueError('Aether compiler differs')
    for path,h in r['trees'].items():verify_tree(path,h)
    return r
