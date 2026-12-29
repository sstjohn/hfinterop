# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Hash-strict setup inputs and read-only, fail-closed preflight."""
import hashlib
import importlib
import json
import os
from pathlib import Path
import platform
import shutil
import tarfile
import tempfile
import urllib.request
from interop_kit import cache as kit_cache, rig, sha256, write_receipt
from single_impl.contracts import NATIVE_QUALIFIED

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CHECKS = ('host', 'pcm', 'receive', 'flow', 'isolation', 'timing')


def cache(): return kit_cache('single-impl')
def pins(): return json.loads((HERE/'pins.json').read_text())
def digest(value): return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def inventory(root):
    result = {}
    for p in sorted(Path(root).rglob('*')):
        if p.is_symlink(): raise RuntimeError(f'symlink in inventory: {p}')
        if p.is_file(): result[p.relative_to(root).as_posix()] = sha256(p)
        elif not p.is_dir(): raise RuntimeError(f'special file in inventory: {p}')
    return result


def verify_tree(root, expected):
    if not Path(root).is_dir() or digest(inventory(root)) != expected:
        raise RuntimeError(f'source inventory differs: {root}')


def fetch(name, *, offline=False):
    pin=pins()[name]; base=cache(); root=base/'sources'/name
    if root.exists(): verify_tree(root,pin['inventory_sha256']); return root
    archive=base/'archives'/f"{name}-{pin['commit']}.tar.gz"
    archive.parent.mkdir(parents=True,exist_ok=True)
    if not archive.exists():
        if offline: raise RuntimeError(f'offline setup requires {archive}')
        with tempfile.NamedTemporaryFile(dir=archive.parent,delete=False) as f: temp=Path(f.name)
        try:
            with urllib.request.urlopen(pin['archive_url'],timeout=120) as src,temp.open('wb') as out: shutil.copyfileobj(src,out)
            if sha256(temp)!=pin['archive_sha256']: raise RuntimeError('source archive hash differs')
            temp.replace(archive)
        finally: temp.unlink(missing_ok=True)
    if sha256(archive)!=pin['archive_sha256']: raise RuntimeError('source archive hash differs')
    root.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent) as d:
        dest=Path(d)/'source';dest.mkdir();seen=set()
        with tarfile.open(archive) as tar:
            for m in tar:
                p=Path(m.name)
                if p.is_absolute() or '..' in p.parts or not p.parts: raise RuntimeError('unsafe archive member')
                p=Path(*p.parts[1:])
                if not p.parts: continue
                if str(p) in seen or not (m.isfile() or m.isdir()): raise RuntimeError('invalid archive member')
                seen.add(str(p));target=dest/p
                if m.isdir(): target.mkdir(parents=True,exist_ok=True)
                else:
                    target.parent.mkdir(parents=True,exist_ok=True)
                    with tar.extractfile(m) as src,target.open('wb') as out:shutil.copyfileobj(src,out)
                    target.chmod(m.mode & 0o777)
        verify_tree(dest,pin['inventory_sha256']);dest.rename(root)
    return root


def adapter_identity(kit):
    paths=[p for sub in ('single_impl',kit) for p in (ROOT/sub).rglob('*')
           if p.is_file() and p.suffix in ('.py','.c','.h','.json','.lock') and '__pycache__' not in p.parts]
    paths += [ROOT/'ardop/isolation.py', ROOT/'interop_ipc.py', ROOT/'portable.py', ROOT/'throughput_workload.py', ROOT/'channel_rng.py']
    if kit=='mercury':
        paths += [ROOT/name for name in ('throughput_admission.py','throughput_demand.py',
            'tests/test_mercury_admission.py','tests/test_mercury_seam_fixes.py',
            'tests/test_staged_mercury.py','tests/test_flow_mercury.py')]
    if kit=='freedata':
        from interop_sweep import harness_identity
        paths += [ROOT/name for name in harness_identity()]
        paths += [ROOT/name for name in ('throughput_admission.py','throughput_demand.py','throughput_runner.py',
            'ardop/sources.py','tests/test_flow_freedata.py','tests/test_staged_freedata.py',
            'tests/test_freedata_admission.py','tests/test_freedata_ion_review.py')]
    return {p.relative_to(ROOT).as_posix():sha256(p) for p in sorted(paths)}


def validate_evidence(evidence, binding, directory):
    if (evidence.get('schema')!='hfinterop.single-fidelity/1' or evidence.get('binding')!=binding
        or set(evidence.get('checks',{}))!=set(CHECKS) or not isinstance(evidence.get('differences'),list)):
        raise RuntimeError('missing or stale native-reference fidelity evidence')
    directory=Path(directory).resolve()
    for name, check in evidence['checks'].items():
        try:
            path=(directory/check['artifact']).resolve()
            valid=path.is_relative_to(directory) and check['pass'] is True and sha256(path)==check['sha256']
        except (KeyError,OSError):valid=False
        if not valid:raise RuntimeError(f'fidelity artifact failed: {name}')
    for name,checksum in evidence.get('artifacts',{}).items():
        path=(directory/name).resolve()
        if not path.is_relative_to(directory) or sha256(path)!=checksum:
            raise RuntimeError('retained native fidelity artifact differs')
    return evidence


def validate(kit, *, enabled=True, tree=verify_tree):
    if kit in NATIVE_QUALIFIED:
        if enabled:
            return importlib.import_module(kit+'.qualification').validate()[0]['source_receipt']
        return importlib.import_module(kit+'.build').validate()
    from single_impl.contracts import KITS
    if kit not in KITS: raise ValueError('unknown kit')
    path=cache()/kit/('build.json' if enabled else 'candidate.json')
    try:record=json.loads(path.read_text())
    except (OSError,ValueError) as e:raise RuntimeError(f'{kit}: explicit setup and fidelity required') from e
    if platform.system()!='Linux' or record['platform']!=platform.platform():raise RuntimeError('platform receipt differs')
    if record['adapter']!=adapter_identity(kit) or record.get('rig')!=rig(kit):raise RuntimeError('adapter receipt differs; rerun setup')
    for name,pin in record['sources'].items():
        if pin!=pins()[name]:raise RuntimeError('source pin differs')
        tree(cache()/'sources'/name,pin['inventory_sha256'])
    for path,checksum in record['artifacts'].items():
        if sha256(path)!=checksum:raise RuntimeError(f'build artifact differs: {path}')
    for path,checksum in record['runtime_files'].items():
        if sha256(path)!=checksum:raise RuntimeError(f'runtime artifact differs: {path}')
    for path,expected in record['trees'].items():tree(path,expected)
    expected=digest({k:v for k,v in record.items() if k not in ('binding','fidelity_path')})
    if record['binding']!=expected:raise RuntimeError('build binding differs')
    if enabled:
        try:
            p=Path(record['fidelity_path']);evidence=json.loads(p.read_text())
        except (KeyError,TypeError,OSError,ValueError) as e:raise RuntimeError('adapter disabled pending fidelity') from e
        validate_evidence(evidence,record['binding'],p.parent)
    return record


def admit(kit,path):
    record=validate(kit,enabled=False);path=Path(path).resolve()
    validate_evidence(json.loads(path.read_text()),record['binding'],path.parent)
    record['fidelity_path']=str(path);write_receipt(cache()/kit/'build.json',record)
    return record
