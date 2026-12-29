# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned sources, their builds and setup receipts."""
from functools import cache as once
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib

from interop_kit import cache as kit_cache, selection, sha256, write_receipt

HERE = Path(__file__).resolve().parent
SCHEMA = 'hfinterop.weak-signal-build/1'
WSPRD = 'lib/wsprd'
# glibc hides stpcpy and clock_gettime from strict C11, and decode_ft8 uses both.
FT8_FLAGS = ('-std=c11', '-D_GNU_SOURCE', '-O3', '-w')
WSPR_FLAGS = ('-O3', '-ffast-math', '-w')
SHIMS = {'ft8_lib': 'ft8_lib_bits.c', 'wsjtx': 'wsprd_bits.c'}


def cache(): return kit_cache('weak-signal')
def pins(): return tomllib.loads((HERE / 'pins.toml').read_text())
def digest(value): return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def inventory(root):
    return {path.relative_to(root).as_posix(): sha256(path) for path in sorted(Path(root).rglob('*')) if path.is_file()}


def download(pin, archive):
    import urllib.request
    archive.parent.mkdir(parents=True, exist_ok=True)
    if not archive.exists():
        with tempfile.NamedTemporaryFile(dir=archive.parent, delete=False) as out:
            partial = Path(out.name)
            try:
                request = urllib.request.Request(pin['archive_url'], headers={'User-Agent': 'hfinterop'})
                with urllib.request.urlopen(request, timeout=300) as response:
                    shutil.copyfileobj(response, out)
                out.flush()
                partial.replace(archive)
            finally:
                partial.unlink(missing_ok=True)
    if sha256(archive) != pin['archive_sha256']:
        raise RuntimeError(f'{archive}: SHA-256 differs from the pin; remove it and run setup again')
    return archive


def extract(pin, archive, target):
    with tarfile.open(archive) as tar:
        if tar.pax_headers.get('comment') != pin['commit']:
            raise RuntimeError(f'{archive}: not an archive of {pin["commit"]}')
        for member in tar:
            name = member.name.partition('/')[2]
            if not member.isfile() or not any(name == part or part.endswith('/') and name.startswith(part)
                                              for part in pin['files']):
                continue
            path = target / name
            if '..' in path.parts:
                raise RuntimeError(f'{archive}: unsafe member {member.name}')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(tar.extractfile(member).read())
    found = digest(inventory(target))
    if found != pin['inventory_sha256']:
        raise RuntimeError(f'{archive}: source inventory {found} differs from the pin')


def compile_ft8_lib(source, objects, out, run):
    library = [path for part in ('ft8', 'common', 'fft') for path in sorted((source / part).glob('*.c'))]
    build = ('gcc', *FT8_FLAGS, f'-I{source}')
    run(*build, source / 'demo/gen_ft8.c', *library, '-o', out / 'gen_ft8', '-lm')
    run(*build, source / 'demo/decode_ft8.c', *library, HERE / SHIMS['ft8_lib'], '-Wl,--wrap=ftx_message_decode',
        '-o', out / 'decode_ft8', '-lm')
    return 'gen_ft8', 'decode_ft8'


def compile_wsjtx(source, objects, out, run):
    tree = source / WSPRD
    shared = [tree / f'{name}.c' for name in ('wsprsim_utils', 'wsprd_utils', 'tab', 'fano', 'nhash')]
    for path in (source / 'lib/indexx.f90', tree / 'osdwspr.f90'):
        run('gfortran', '-O2', '-w', '-c', path, '-o', objects / f'{path.stem}.o')
    # wsprsim_utils calls unpk_ too, on messages that were never received.
    run('gcc', *WSPR_FLAGS, '-Dunpk_=weak_signal_unpk', '-c', tree / 'wsprd.c', '-o', objects / 'wsprd.o')
    run('gcc', *WSPR_FLAGS, tree / 'wsprsim.c', *shared, '-o', out / 'wsprsim', '-lm')
    run('gcc', *WSPR_FLAGS, *(objects / f'{name}.o' for name in ('wsprd', 'indexx', 'osdwspr')), tree / 'jelinek.c',
        *shared, HERE / SHIMS['wsjtx'], '-o', out / 'wsprd', '-lfftw3f', '-lgfortran', '-lm')
    return 'wsprsim', 'wsprd'


BUILDS = {'ft8_lib': compile_ft8_lib, 'wsjtx': compile_wsjtx}


def adapter(name):
    return {path: sha256(HERE / path) for path in ('sources.py', 'pins.toml', SHIMS[name])}


def libraries(binaries):
    found = {}
    for binary in binaries:
        for path in re.findall(r'=> (/\S+)', subprocess.check_output(['ldd', binary], text=True)):
            found[Path(path).name] = sha256(path)
    return dict(sorted(found.items()))


def setup(name):
    if platform.system() != 'Linux':
        raise RuntimeError('setup needs Linux')
    missing = [tool for tool in ('gcc', *(['gfortran'] if name == 'wsjtx' else [])) if not shutil.which(tool)]
    if missing:
        raise RuntimeError(f'{name}: setup needs {", ".join(missing)}')
    pin, home = pins()[name], cache() / name
    archive = download(pin, cache() / 'archives' / f'{name}-{pin["tag"]}.tar.gz')
    home.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(prefix='build-', dir=home))
    source, objects, out = (fresh / part for part in ('source', 'objects', 'bin'))
    for directory in (source, objects, out):
        directory.mkdir()
    extract(pin, archive, source)
    commands = []
    with (home / 'build.log').open('w') as log:
        def run(*argv):
            argv = list(map(str, argv))
            commands.append([word.replace(f'{fresh}/', '').replace(str(HERE), '{kit}') for word in argv])
            try:
                subprocess.run(argv, check=True, stdout=log, stderr=log, timeout=600)
            except subprocess.CalledProcessError as error:
                raise RuntimeError(f'{name}: build failed; see {log.name}') from error
        products = BUILDS[name](source, objects, out, run)
    for part in ('source', 'bin'):
        shutil.rmtree(home / part, ignore_errors=True)
        (fresh / part).rename(home / part)
    shutil.rmtree(fresh)
    binaries = [home / 'bin' / product for product in products]
    receipt = dict(schema=SCHEMA, name=name, pin=pin, adapter=adapter(name), commands=commands,
                   compiler={tool: subprocess.check_output([tool, '--version'], text=True).splitlines()[0]
                             for tool in ('gcc', 'gfortran') if shutil.which(tool)},
                   platform=platform.platform(), libraries=libraries(binaries),
                   products={path.name: sha256(path) for path in binaries})
    write_receipt(home / 'build.json', receipt)
    return receipt


def validate(name):
    home = cache() / name
    receipt = selection(home / 'build.json')
    try:
        current = (receipt['pin'] == pins()[name] and receipt['adapter'] == adapter(name)
                   and digest(inventory(home / 'source')) == pins()[name]['inventory_sha256']
                   and all(sha256(home / 'bin' / product) == value for product, value in receipt['products'].items()))
    except (KeyError, OSError):
        current = False
    if not current:
        raise RuntimeError(f'{name} is not prepared, or changed since; run: hfinterop weak-signal setup')
    return receipt


def product(name, binary):
    return cache() / name / 'bin' / binary


GENERATORS = {
    'ft8_lib/source/ft4_ft8_public/generator.dat': lambda text: [int(row, 2) for row in re.findall('^[01]{91}$', text, re.MULTILINE)],
    'wsjtx/source/lib/ft8/ldpc_174_91_c_generator.f90': lambda text: [int(row, 16) >> 1 for row in re.findall('"([0-9a-f]{23})"', text)],
}


@once
def generator():
    """The LDPC parity rows from whichever prepared source holds them, required to agree when both do."""
    found = {}
    for path, read in GENERATORS.items():
        try:
            found[path] = tuple(read((cache() / path).read_text()))
        except FileNotFoundError:
            continue
        if len(found[path]) != 83:
            raise RuntimeError(f'{path}: expected 83 FT8 generator rows, found {len(found[path])}')
    if not found:
        raise RuntimeError('FT8 needs the generator from ft8_lib or wsjtx; run: hfinterop weak-signal setup')
    if len(set(found.values())) > 1:
        raise RuntimeError('the two copies of the FT8 generator differ')
    return next(iter(found.values()))
