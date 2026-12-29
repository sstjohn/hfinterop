# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Fetch, check and build the pinned FreeDV, recognizer and speech synthesizer, and their setup receipts."""
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib

from interop_kit import selection, sha256, write_receipt

HERE = Path(__file__).resolve().parent
SCHEMA = 'hfinterop.voice-setup/1'
JOBS = '2'


def cache():
    override = os.environ.get('HFINTEROP_VOICE_CACHE')
    return Path(override).expanduser().resolve() if override else Path.home() / '.cache' / 'hfinterop-voice'


def pins(): return tomllib.loads((HERE / 'pins.toml').read_text())


def download(url, digest, target):
    import urllib.request
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as out:
            partial = Path(out.name)
            try:
                request = urllib.request.Request(url, headers={'User-Agent': 'hfinterop'})
                with urllib.request.urlopen(request, timeout=600) as response:
                    shutil.copyfileobj(response, out)
                out.flush()
                partial.replace(target)
            finally:
                partial.unlink(missing_ok=True)
    if sha256(target) != digest:
        raise RuntimeError(f'{target}: SHA-256 differs from the pin; remove it and run setup again')
    return target


def archive(name):
    pin = pins()[name]
    path = download(pin['archive_url'], pin['archive_sha256'], cache() / 'archives' / f'{name}-{pin["tag"]}.tar.gz')
    return pin, path


def unpack(name, target):
    pin, path = archive(name)
    with tarfile.open(path) as tar:
        if 'commit' in pin and tar.pax_headers.get('comment') != pin['commit']:
            raise RuntimeError(f'{path}: not an archive of {pin["commit"]}')
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
        for member in tar:
            name_in = member.name.partition('/')[2]
            if not name_in or not (member.isfile() or member.isdir()):
                continue
            out = target / name_in
            if '..' in Path(name_in).parts:
                raise RuntimeError(f'{path}: unsafe member {member.name}')
            if member.isdir():
                out.mkdir(parents=True, exist_ok=True)
            else:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(tar.extractfile(member).read())
                out.chmod(0o755 if member.mode & 0o100 else 0o644)
    return path


class Builder:
    def __init__(self, name):
        self.home = cache() / name
        self.home.mkdir(parents=True, exist_ok=True)
        self.log = self.home / 'build.log'
        self.log.write_text('')
        self.commands = []

    def __call__(self, *argv, cwd=None):
        argv = [str(word) for word in argv]
        self.commands.append([word.replace(str(cache()), '{cache}').replace(str(HERE), '{kit}') for word in argv])
        with self.log.open('a') as log:
            try:
                subprocess.run(argv, cwd=cwd, check=True, stdout=log, stderr=log, timeout=3600)
            except subprocess.CalledProcessError as error:
                raise RuntimeError(f'build failed; see {self.log}') from error


def tools():
    found = {}
    for tool in ('cmake', 'cc', 'c++'):
        if shutil.which(tool):
            found[tool] = subprocess.check_output([tool, '--version'], text=True).splitlines()[0]
    return found


def setup_freedv():
    run = Builder('freedv')
    source = run.home / 'src'
    unpack('rade_c', source / 'rade_c')
    unpack('freedv-backend', source / 'freedv-backend')
    _, opus = archive('opus')
    model = pins()['rade_c']['model_sha256']
    for path, digest in model.items():
        if sha256(source / 'rade_c' / path) != digest:
            raise RuntimeError(f'rade_c {path}: SHA-256 differs from the pinned RADE V2 model')
    rade = run.home / 'rade-build'
    build = run.home / 'build'
    for directory in (rade, build):
        shutil.rmtree(directory, ignore_errors=True)
    run('cmake', '-S', source / 'rade_c', '-B', rade, '-DCMAKE_BUILD_TYPE=Release', f'-DOPUS_URL={opus}',
        f'-DOPUS_URL_HASH=SHA256={pins()["opus"]["archive_sha256"]}')
    run('cmake', '--build', rade, '--target', 'rade', '-j', JOBS)
    run('cmake', '-S', HERE, '-B', build, '-DCMAKE_BUILD_TYPE=Release', f'-DFREEDV_BACKEND_DIR={source / "freedv-backend"}',
        f'-DRADE_C_SOURCE_DIR={source / "rade_c"}', f'-DRADE_C_BINARY_DIR={rade}')
    run('cmake', '--build', build, '--target', 'freedv_voice', '-j', JOBS)
    products = [build / 'freedv_voice', *sorted((rade / 'src').glob('librade.*'))]
    return dict(pins={k: pins()[k] for k in ('freedv', 'freedv-backend', 'rade_c', 'opus')},
                adapter={p: sha256(HERE / p) for p in ('freedv_voice.cpp', 'CMakeLists.txt')},
                commands=run.commands, tools=tools(), products=files(products))


def setup_whisper():
    run = Builder('whisper')
    source, build = run.home / 'src', run.home / 'build'
    unpack('whisper-cpp', source)
    shutil.rmtree(build, ignore_errors=True)
    # CPU only and without host-specific instructions, so transcripts agree across machines of one architecture.
    run('cmake', '-S', source, '-B', build, '-DCMAKE_BUILD_TYPE=Release', '-DGGML_METAL=OFF', '-DGGML_BLAS=OFF',
        '-DGGML_NATIVE=OFF', '-DWHISPER_SDL2=OFF', '-DBUILD_SHARED_LIBS=OFF')
    run('cmake', '--build', build, '--target', 'whisper-cli', '-j', JOBS)
    pin = pins()['whisper-model']
    model = download(pin['file_url'], pin['file_sha256'], cache() / 'models' / pin['file'])
    return dict(pins={k: pins()[k] for k in ('whisper-cpp', 'whisper-model')}, commands=run.commands, tools=tools(),
                products=files([build / 'bin' / 'whisper-cli', model]))


def setup_piper():
    run = Builder('piper')
    venv = run.home / 'venv'
    shutil.rmtree(venv, ignore_errors=True)
    run(sys.executable, '-m', 'venv', venv)
    run(venv / 'bin' / 'python', '-m', 'pip', 'install', '--disable-pip-version-check', '--require-hashes',
        '--only-binary', ':all:', '-r', HERE / pins()['piper']['lock'])
    pin = pins()['piper-voice']
    model = download(pin['file_url'], pin['file_sha256'], cache() / 'models' / pin['file'])
    config = download(pin['config_url'], pin['config_sha256'], cache() / 'models' / f'{pin["file"]}.json')
    frozen = subprocess.check_output([venv / 'bin' / 'python', '-m', 'pip', 'freeze', '--all'], text=True).split()
    return dict(pins={k: pins()[k] for k in ('piper', 'piper-voice')}, lock_sha256=sha256(HERE / pins()['piper']['lock']),
                adapter={'tts_worker.py': sha256(HERE / 'tts_worker.py')}, commands=run.commands,
                packages=frozen, products=files([model, config]))


SETUP = {'freedv': setup_freedv, 'whisper': setup_whisper, 'piper': setup_piper}


def files(paths):
    return {str(Path(p).relative_to(cache())): sha256(p) for p in paths}


def setup(name):
    receipt = dict(schema=SCHEMA, name=name, platform=platform.platform(), machine=platform.machine(), **SETUP[name]())
    write_receipt(cache() / name / 'setup.json', receipt)
    return receipt


def prepared(name):
    """The setup receipt, after checking the pins and every product still match it."""
    receipt = selection(cache() / name / 'setup.json')
    try:
        current = (receipt['schema'] == SCHEMA and all(receipt['pins'][k] == pins()[k] for k in receipt['pins'])
                   and all(sha256(HERE / p) == v for p, v in receipt.get('adapter', {}).items())
                   and receipt.get('lock_sha256', '') in ('', sha256(HERE / pins()['piper']['lock']))
                   and all(sha256(cache() / p) == v for p, v in receipt['products'].items()))
    except (KeyError, OSError):
        current = False
    if not current:
        raise RuntimeError(f'{name} is not prepared, or changed since; run: hfinterop voice setup {name}')
    return receipt


def path(name):
    return {'freedv_voice': cache() / 'freedv' / 'build' / 'freedv_voice',
            'whisper-cli': cache() / 'whisper' / 'build' / 'bin' / 'whisper-cli',
            'whisper-model': cache() / 'models' / pins()['whisper-model']['file'],
            'piper-python': cache() / 'piper' / 'venv' / 'bin' / 'python',
            'piper-model': cache() / 'models' / pins()['piper-voice']['file']}[name]
