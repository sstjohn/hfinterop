# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Retrieve an ARDOP 2 release for this user, checked against pinned hashes. Each pinned release is its own kit."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from interop_kit import sha256

HERE = Path(__file__).resolve().parent
LIMIT = 256 * 1024 * 1024


def pins(): return json.loads((HERE / 'ardop2-pins.json').read_text())


def target(): return f'{sys.platform}-{platform.machine()}'


def pin(kit, name=None):
    """One kit's selection for one platform, or a statement of what is missing."""
    record = pins(); release = record['kits'][kit]; name = name or target()
    selected = release['platforms'].get(name)
    if selected is None:
        raise RuntimeError(f'{kit}: no build is registered for {name}; registered: {", ".join(release["platforms"])}')
    return dict(kit=kit, program=record['program'], version=release['version'], license=record['license'],
                url=record['directory_url'], platform=name, archive=selected['archive'], files=selected['files'])


def verify(root, selected):
    """Only the pinned files, with the pinned contents."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir(): raise RuntimeError(f'{selected["kit"]}: run explicit setup first')
    found = {}
    for path in sorted(root.rglob('*')):
        if path.is_symlink(): raise RuntimeError(f'symlink in the prepared program: {path}')
        if path.is_file(): found[path.relative_to(root).as_posix()] = sha256(path)
    if found != {name: file['sha256'] for name, file in selected['files'].items()}:
        raise RuntimeError(f'{selected["kit"]}: prepared files differ from the pinned {selected["version"]} {selected["platform"]} build')
    return found


def refusal(selected, reason):
    return RuntimeError(f'{reason}\nhfinterop does not work around the site\'s checks. Open {selected["url"]} in a browser, '
                        f'download {selected["archive"]["name"]}, and run: hfinterop --kit ardop setup {selected["kit"]} --from FILE')


def download(selected, directory):
    """One plain request. A refusal or a web page in place of the file ends it."""
    url = selected['url'] + urllib.parse.quote(selected['archive']['name'])
    path = Path(directory) / selected['archive']['name']
    request = urllib.request.Request(url, headers={'User-Agent': 'hfinterop'})
    try:
        with urllib.request.urlopen(request, timeout=120) as response, path.open('wb') as out:
            if response.headers.get_content_type() == 'text/html':
                raise refusal(selected, f'{url}: the site returned a web page instead of the file.')
            limit = selected['archive'].get('bytes', LIMIT)
            while block := response.read(1 << 20):
                if out.tell() + len(block) > limit:
                    raise RuntimeError(f'{url}: the file is larger than the pinned {limit:,} bytes, so hfinterop will not use it')
                out.write(block)
    except urllib.error.HTTPError as error:
        check = ' with a browser check' if error.headers.get('cf-mitigated') else ''
        raise refusal(selected, f'{url}: the site refused the download{check} (HTTP {error.code}).') from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        raise refusal(selected, f'{url}: {getattr(error, "reason", error)}.') from None
    if sha256(path) != selected['archive']['sha256']:
        raise RuntimeError(f'{url}: expected SHA-256 {selected["archive"]["sha256"]}, detected {sha256(path)}; '
                           f'the published file has changed, so hfinterop will not use it')
    return path


@contextmanager
def contents(path):
    """Yield (name, open function) for each regular file in a file, folder or archive."""
    path = Path(path).expanduser()
    if path.is_dir():
        yield [(str(p.relative_to(path)), lambda p=p: p.open('rb')) for p in sorted(path.rglob('*'))
               if p.is_file() and not p.is_symlink()]
    elif not path.is_file():
        raise RuntimeError(f'{path}: no such file or folder')
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            yield [(m.filename, lambda m=m: archive.open(m)) for m in archive.infolist() if not m.is_dir()]
    elif tarfile.is_tarfile(path):
        with tarfile.open(path) as archive:
            yield [(m.name, lambda m=m: archive.extractfile(m)) for m in archive.getmembers() if m.isfile()]
    else:
        yield [(path.name, lambda: path.open('rb'))]


def take(sources, selected, dest):
    """Copy the files whose contents are pinned. Names and layout do not matter."""
    wanted = {file['sha256']: name for name, file in selected['files'].items()}
    sizes = {file['bytes'] for file in selected['files'].values()}
    for source in sources:
        with contents(source) as files, tempfile.TemporaryDirectory(dir=dest) as scratch:
            for name, read in files:
                copy = Path(scratch) / 'file'
                with read() as stream, copy.open('wb') as out:
                    while (block := stream.read(1 << 20)) and out.tell() <= LIMIT: out.write(block)
                if copy.stat().st_size not in sizes: continue
                digest = sha256(copy)
                if digest in wanted:
                    target_path = Path(dest) / wanted[digest]
                    target_path.parent.mkdir(exist_ok=True)
                    copy.replace(target_path); target_path.chmod(0o555)
    missing = [name for name in selected['files'] if not (Path(dest) / name).is_file()]
    if missing:
        raise RuntimeError(f'{selected["kit"]}: {", ".join(map(str, sources))} holds no copy of {", ".join(missing)} with the pinned '
                           f'{selected["version"]} {selected["platform"]} contents; hfinterop runs the pinned build only')


def fetch(cache, kit, sources=()):
    """Prepare one kit's pinned files in its own cache directory, from the site or from a copy the user downloaded."""
    selected = pin(kit); dest = Path(cache) / 'sources' / kit
    if dest.exists() and not dest.is_symlink():
        try: verify(dest, selected); return dest
        except RuntimeError: pass  # a copy of an earlier pin, replaced below once the pinned build verifies
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as directory:
        root = Path(directory) / 'source'; root.mkdir()
        take(list(sources) or [download(selected, directory)], selected, root)
        verify(root, selected)
        if dest.is_symlink() or dest.is_file(): dest.unlink()
        elif dest.exists(): shutil.rmtree(dest)
        root.rename(dest)
    return dest


def record(path):
    """A downloaded build's entry for ardop2-pins.json, named as setup lays the files out."""
    path = Path(path).expanduser()
    result = dict(archive=None, files={})
    if path.is_file():
        result['archive'] = dict(name=path.name, sha256=sha256(path), bytes=path.stat().st_size)
    with contents(path) as files, tempfile.TemporaryDirectory() as scratch:
        for name, read in files:
            base = Path(name).name
            if base == 'ardop2-tnc': pinned = 'bin/ardop2-tnc'
            # The program loads its library by soname, libX.so.MAJOR, which the archive carries only as a symlink.
            elif base.startswith('libardop2_'): pinned = 'lib/' + re.sub(r'(\.so\.\d+)(\.\d+)*$', r'\1', base)
            else: continue
            copy = Path(scratch) / 'file'
            with read() as stream, copy.open('wb') as out: shutil.copyfileobj(stream, out)
            result['files'][pinned] = dict(sha256=sha256(copy), bytes=copy.stat().st_size)
    if 'bin/ardop2-tnc' not in result['files']:
        raise RuntimeError(f'{path}: no ardop2-tnc found')
    return result
