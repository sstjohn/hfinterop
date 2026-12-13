# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Immutable external source staging and evidence-gated build receipts."""
import json
import os
from pathlib import Path
import platform
import shutil
import tarfile
import tempfile
import urllib.request

from interop_kit import rig, sha256, CAPS, write_receipt
from ardop.contracts import digest, KITS

HERE = Path(__file__).resolve().parent
CHECKS = ('control-pcm', 'data-pcm', 'host', 'timer', 'turnaround', 'tx-completion', 'scheduling', 'isolation', 'level')


def cache():
    return Path(os.environ.get('HFINTEROP_ARDOP_CACHE', Path.home() / '.cache/hfinterop-ardop-030')).expanduser().resolve()


def pins(): return json.loads((HERE / 'pins.json').read_text())


def inventory(root):
    root = Path(root)
    if root.is_symlink() or not root.is_dir(): raise RuntimeError('missing source directory')
    result = {}
    for p in sorted(root.rglob('*')):
        if p.is_symlink(): raise RuntimeError(f'symlink in source inventory: {p}')
        if p.is_file(): result[p.relative_to(root).as_posix()] = sha256(p)
        elif not p.is_dir(): raise RuntimeError('special source file')
    return result


def verify_source(kit, root):
    pin = pins()[kit]
    actual = inventory(root)
    if digest(actual) != pin['inventory_sha256']: raise RuntimeError(f'{kit}: source inventory differs')
    return actual


def stage_source(kit, build):
    source = cache() / 'sources' / kit
    verify_source(kit, source)
    dest = Path(build) / 'source'
    shutil.copytree(source, dest)
    verify_source(kit, dest)
    return dest


def fetch(kit):
    """Fetch and verify pinned sources during setup; reuse an existing verified cache."""
    pin = pins()[kit]; base = cache(); dest = base / 'sources' / kit
    if dest.exists(): verify_source(kit, dest); return dest
    (base / 'archives').mkdir(parents=True, exist_ok=True)
    archive = base / 'archives' / f"{kit}-{pin['commit']}.tar.gz"
    if not archive.exists():
        with tempfile.NamedTemporaryFile(dir=base / 'archives', delete=False) as f: temp = Path(f.name)
        try:
            with urllib.request.urlopen(pin['archive_url'], timeout=120) as response, temp.open('wb') as out:
                shutil.copyfileobj(response, out)
            if sha256(temp) != pin['archive_sha256']: raise RuntimeError(f'{kit} archive {pin["archive_url"]}: expected SHA-256 {pin["archive_sha256"]}, detected {sha256(temp)}; restore the pinned archive and rerun setup')
            temp.rename(archive)
        finally: temp.unlink(missing_ok=True)
    if sha256(archive) != pin['archive_sha256']: raise RuntimeError(f'{archive}: expected SHA-256 {pin["archive_sha256"]}, detected {sha256(archive)}; restore the pinned archive and rerun setup')
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as directory:
        root = Path(directory) / 'source'; root.mkdir()
        seen = set()
        with tarfile.open(archive) as tar:
            for m in tar:
                p = Path(m.name)
                if p.is_absolute() or '..' in p.parts or len(p.parts) < 1: raise RuntimeError('unsafe archive')
                name = Path(*p.parts[1:])
                if not name.parts: continue
                if not (m.isfile() or m.isdir()) or str(name) in seen: raise RuntimeError('invalid archive member')
                seen.add(str(name)); target = root / name
                if m.isdir(): target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with tar.extractfile(m) as src, target.open('wb') as out: shutil.copyfileobj(src, out)
        verify_source(kit, root); root.rename(dest)
    return dest


def adapter_identity():
    return {p.relative_to(HERE).as_posix(): sha256(p) for p in sorted(HERE.rglob('*'))
            if p.is_file() and p.suffix in ('.py', '.c', '.h', '.cs', '.json', '.in') and '__pycache__' not in p.parts}


def environment(scratch):
    scratch = Path(scratch)
    for p in ('home', 'tmp', 'cache', 'config'): (scratch / p).mkdir(parents=True, exist_ok=True)
    return dict(PATH=os.defpath, LANG='C', LC_ALL='C', HOME=str(scratch / 'home'),
                TMPDIR=str(scratch / 'tmp'), XDG_CACHE_HOME=str(scratch / 'cache'),
                XDG_CONFIG_HOME=str(scratch / 'config'), PYTHONNOUSERSITE='1',
                PYTHONDONTWRITEBYTECODE='1', DOTNET_EnableDiagnostics='0', DOTNET_CLI_TELEMETRY_OPTOUT='1', **dict.fromkeys(CAPS, '1'))


def validate_evidence(evidence, binding, directory=None):
    if (evidence.get('schema') != 'hfinterop.ardop-fidelity/1' or evidence.get('binding') != binding
            or set(evidence.get('checks', {})) != set(CHECKS) or not isinstance(evidence.get('differences'), list)):
        raise RuntimeError('missing or stale adapter fidelity evidence')
    if directory is None: raise RuntimeError('fidelity artifacts not supplied')
    directory = Path(directory).resolve()
    for name, check in evidence['checks'].items():
        try:
            path = (directory / check['artifact']).resolve()
            valid = path.is_relative_to(directory) and check['pass'] is True and sha256(path) == check['sha256']
        except (KeyError, OSError): valid = False
        if not valid: raise RuntimeError(f'fidelity artifact absent or failed: {name}')
    for name,checksum in evidence.get('artifacts',{}).items():
        path=(directory/name).resolve()
        if not path.is_relative_to(directory) or sha256(path)!=checksum:raise RuntimeError('retained fidelity artifact differs')
    return evidence


def validate(kit, *, require_enabled=True):
    path = cache() / kit / ('build.json' if require_enabled else 'candidate.json')
    try: record = json.loads(path.read_text())
    except (OSError, ValueError) as e: raise RuntimeError(f'{kit}: run explicit setup first') from e
    verify_source(kit, cache() / 'sources' / kit)
    if (record.get('source') != pins()[kit] or record.get('adapter') != adapter_identity()
            or record.get('platform') != platform.platform() or record.get('rig') != rig(kit)): raise RuntimeError(f'{kit}: stale source/adapter/platform receipt')
    if digest(inventory(Path(record['source_copy']))) != record.get('source_copy_inventory'):
        raise RuntimeError(f'{kit}: copied build source changed')
    for file, checksum in record['artifacts'].items():
        if sha256(file) != checksum: raise RuntimeError(f'{kit}: artifact changed')
    from ardop.runtime import identity
    if record.get('runtime')!=identity():raise RuntimeError(f'{kit}: interpreter/numeric runtime differs')
    expected=dict(source=digest(record['source']),adapter=digest(record['adapter']),artifact=digest(record['artifacts']),
                  platform=record['platform'],runtime=digest(record['runtime']),toolchain=digest(record['toolchain']),
                  rig=digest(record['rig']))
    if record.get('binding')!=expected:raise RuntimeError(f'{kit}: build binding differs')
    import sys
    if record['launch'][:5]!=[sys.executable,'-I','-B',str(HERE/'worker.py'),kit]:
        raise RuntimeError(f'{kit}: launch belongs to another installation; run setup here')
    for file,checksum in record['toolchain'].get('runtime_files',{}).items():
        if sha256(file)!=checksum:raise RuntimeError(f'{kit}: managed runtime differs')
    if record['toolchain'].get('sdk'):
        dotnet=Path(record['toolchain']['path'])
        files={str(p) for root in ('host/fxr','shared/Microsoft.NETCore.App') for p in (dotnet.parent/root).rglob('*') if p.is_file()}|{str(dotnet)}
        if files!=set(record['toolchain']['runtime_files']):raise RuntimeError(f'{kit}: managed runtime selection changed')
    if require_enabled:
        evpath = Path(record.get('fidelity_path') or '/absent')
        try: evidence = json.loads(evpath.read_text())
        except (OSError, ValueError) as e: raise RuntimeError(f'{kit}: adapter disabled pending fidelity evidence') from e
        validate_evidence(evidence, record['binding'], evpath.parent)
    return record


def admit(kit, evidence_path):
    record=validate(kit,require_enabled=False)
    path=Path(evidence_path).resolve()
    evidence=json.loads(path.read_text())
    validate_evidence(evidence,record['binding'],path.parent)
    record['fidelity_path']=str(path)
    write_receipt(cache()/kit/'build.json',record)
    return record
