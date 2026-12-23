# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Immutable external source staging and evidence-gated build receipts."""
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request

from interop_kit import ROOT, rig, sha256, CAPS, selected_commit, write_receipt
from ardop.contracts import ARDOP2_KITS, digest, KITS, local_kits
from ardop import retrieve

HERE = Path(__file__).resolve().parent
CHECKS = ('control-pcm', 'data-pcm', 'host', 'timer', 'turnaround', 'tx-completion', 'scheduling', 'isolation', 'level')


def cache():
    return Path(os.environ.get('HFINTEROP_ARDOP_CACHE', Path.home() / '.cache/hfinterop-ardop-030')).expanduser().resolve()


def pins(): return {**json.loads((HERE / 'pins.json').read_text()), **{k: v['pin'] for k, v in local_kits().items()}}


def pin(kit):
    """The selected source. HFMODEM_COMMIT at HFMODEM_TREE stands in for a kit with no commit pinned;
    otherwise a tag pin takes the commit and hashes its setup resolved."""
    if kit in ARDOP2_KITS: return retrieve.pin(kit)
    selected = pins()[kit]
    if selected['commit'] is not None: return selected
    staged = receipt(kit)
    if selected.get('tag') and 'HFMODEM_COMMIT' not in os.environ:
        return {**selected, **{k: staged[k] for k in RESOLVED}} if staged.get('tag') == selected['tag'] else selected
    commit = selected_commit(lambda: unpinned(kit))
    current = staged.get('commit') == commit and 'tag' not in staged
    return {**selected, 'commit': commit, 'selection': 'HFMODEM_COMMIT',
            **{k: staged[k] if current else None for k in ('inventory_sha256', 'file_count')}}


RESOLVED = ('commit', 'archive_sha256', 'inventory_sha256', 'file_count')


def receipt(kit):
    try: return json.loads((cache() / 'sources' / f'{kit}.json').read_text())
    except (OSError, ValueError): return {}


def unpinned(kit):
    raise RuntimeError(f'{kit}: no release is pinned; set HFMODEM_TREE to a clean hfmodem checkout and HFMODEM_COMMIT to its commit')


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
    selected = pin(kit)
    if kit in ARDOP2_KITS: return retrieve.verify(root, selected)
    actual = inventory(root)
    if digest(actual) != selected.get('inventory_sha256'): raise RuntimeError(f'{kit}: source inventory differs; run hfinterop --kit ardop setup {kit}')
    return actual


def stage_source(kit, build):
    source = cache() / 'sources' / kit
    verify_source(kit, source)
    dest = Path(build) / 'source'
    shutil.copytree(source, dest)
    verify_source(kit, dest)
    return dest


def export(kit, commit):
    """Stage the runtime packages of the selected commit, without hfmodem's own test suite, as an unpinned kit's source."""
    base = cache() / 'sources'; base.mkdir(parents=True, exist_ok=True); dest = base / kit
    paths = ('packages/hfmodem', 'packages/hfhost', 'packages/creance', ':(exclude)packages/hfmodem/hfmodem/tests')
    archive = subprocess.run(['git', '-C', str(ROOT), 'archive', commit, *paths], check=True, capture_output=True).stdout
    with tempfile.TemporaryDirectory(dir=base) as directory:
        root = Path(directory) / 'source'; root.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar: tar.extractall(root, filter='data')
        files = inventory(root)
        if dest.exists(): shutil.rmtree(dest)
        root.rename(dest)
    write_receipt(base / f'{kit}.json', dict(commit=commit, inventory_sha256=digest(files), file_count=len(files)))
    return dest


def download(url, archive, expected=None):
    if archive.exists(): return
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=archive.parent, delete=False) as f: temp = Path(f.name)
    try:
        with urllib.request.urlopen(url, timeout=120) as response, temp.open('wb') as out:
            shutil.copyfileobj(response, out)
        if expected and sha256(temp) != expected: raise RuntimeError(f'archive {url}: expected SHA-256 {expected}, detected {sha256(temp)}; restore the pinned archive and rerun setup')
        temp.rename(archive)
    finally: temp.unlink(missing_ok=True)


def unpack(archive, parent):
    """Extract into a fresh directory under parent, dropping the archive's top directory."""
    root = Path(tempfile.mkdtemp(dir=parent)) / 'source'; root.mkdir()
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
    return root


def published(kit, pinned):
    """Fetch a tag pin's archive and record the commit and hashes it resolves to."""
    base = cache(); dest = base / 'sources' / kit; tag = pinned['tag']
    archive = base / 'archives' / f'{kit}-{tag}.tar.gz'
    try: download(pinned['archive_url'], archive)
    except urllib.error.HTTPError as error:
        if error.code == 404: raise RuntimeError(f"{Path(pinned['url']).name} {tag} is not published yet; to test a local commit, "
                                                    "set HFMODEM_TREE to a clean checkout and HFMODEM_COMMIT to its commit") from error
        raise
    with tarfile.open(archive) as tar: commit = tar.pax_headers.get('comment', '')
    if not re.fullmatch('[0-9a-f]{40}', commit): raise RuntimeError(f'{archive}: archive names no commit')
    dest.parent.mkdir(parents=True, exist_ok=True)
    root = unpack(archive, dest.parent)
    try:
        files = inventory(root)
        if dest.exists(): shutil.rmtree(dest)
        root.rename(dest)
    finally: shutil.rmtree(root.parent, ignore_errors=True)
    write_receipt(base / 'sources' / f'{kit}.json', dict(tag=tag, commit=commit, archive_sha256=sha256(archive),
                                                        inventory_sha256=digest(files), file_count=len(files)))
    verify_source(kit, dest)
    return dest


def fetch(kit, sources=()):
    """Fetch and verify pinned sources during setup; reuse an existing verified cache."""
    if kit in ARDOP2_KITS: return retrieve.fetch(cache(), kit, sources)
    if sources: raise RuntimeError(f'{kit}: setup fetches its pinned source; --from applies to {", ".join(ARDOP2_KITS)}')
    pinned = pins()[kit]; base = cache(); dest = base / 'sources' / kit
    if pinned['commit'] is None:
        selected = pin(kit)
        if selected['inventory_sha256'] and dest.exists(): verify_source(kit, dest); return dest
        if selected.get('selection'): return export(kit, selected['commit'])
        return published(kit, pinned)
    if dest.exists(): verify_source(kit, dest); return dest
    archive = base / 'archives' / f"{kit}-{pinned['commit']}.tar.gz"
    download(pinned['archive_url'], archive, pinned['archive_sha256'])
    if sha256(archive) != pinned['archive_sha256']: raise RuntimeError(f'{archive}: expected SHA-256 {pinned["archive_sha256"]}, detected {sha256(archive)}; restore the pinned archive and rerun setup')
    dest.parent.mkdir(parents=True, exist_ok=True)
    root = unpack(archive, dest.parent)
    try: verify_source(kit, root); root.rename(dest)
    finally: shutil.rmtree(root.parent, ignore_errors=True)
    return dest


def demand_probe(path):
    # Round-demand probes never run in the worker; captures bind them as probe_files.
    return 'demand' in path.name.lower()


def adapter_files():
    files = [*HERE.rglob('*'), *(p for kit in local_kits() for p in (HERE.parent / kit).rglob('*'))]
    return [p for p in sorted(files) if p.is_file() and '__pycache__' not in p.parts
            and p.suffix in ('.py', '.c', '.h', '.cs', '.json', '.in')]


def adapter_identity():
    return {Path(os.path.relpath(p, HERE)).as_posix(): sha256(p) for p in adapter_files() if not demand_probe(p)}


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
    if (record.get('source') != pin(kit) or record.get('adapter') != adapter_identity()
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
