# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Separate, offline sample-owner candidate. Never upgrades admission implicitly."""
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

from interop_kit import rig, sha256, write_receipt
from single_impl.sources import adapter_identity, cache, digest, fetch, inventory, validate, verify_tree

HERE = Path(__file__).resolve().parent


def runtime_probe(directory):
    cc = shutil.which('cc')
    if not cc:
        raise RuntimeError('C compiler required for sample runtime regression')
    output = Path(directory)/'sample-probe'
    subprocess.run([cc, '-D_DEFAULT_SOURCE=1', '-D_DARWIN_C_SOURCE=1', '-std=c11',
                    '-Wall', '-Wextra', '-Werror', '-Wno-deprecated-declarations', '-O2', '-I'+str(HERE),
                    str(HERE/'sample_runtime.c'), str(HERE/'sample_probe.c'),
                    '-pthread', '-o', str(output)], check=True)
    return output


def replace_once(path, old, new):
    text = path.read_text()
    if text.count(old) != 1:
        raise RuntimeError(f'staged source anchor differs: {path.name}: {old[:80]}')
    path.write_text(text.replace(old, new))


def stage_sample(source):
    """Retain native workers; split event dispatch from deadline service only."""
    from mercury.staging import stage
    stage(source)
    # No rewrites of mode selection, framing, decoder, or ARQ state transitions.
    arq = source/'datalink_arq/arq.c'
    replace_once(arq, '        /* Fire deadline */',
                 '        /* Resume this event batch in the same sample, after HOST. */\n'
                 '        pthread_mutex_unlock(&g_sess_lock);\n'
                 '        hfi_runtime_timers();\n'
                 '        pthread_mutex_lock(&g_sess_lock);\n'
                 '        /* Fire deadline */')
    from mercury.flow import stage_flow
    stage_flow(source, replace_once)
    replace_once(source/'modem/modem.c',
                 '        usleep((useconds_t)modem_get_tx_delay_ms() * 1000);',
                 '        int tx_delay_ms = modem_get_tx_delay_ms();\n'
                 '        if (tx_delay_ms > 0) usleep((useconds_t)tx_delay_ms * 1000);')
    shutil.copy2(HERE/'sample_runtime.h', source/'common/hfi_sample_runtime.h')


def build():
    record = validate('mercury')
    if platform.system() != 'Linux' or platform.machine() not in ('aarch64', 'arm64'):
        raise RuntimeError('staged candidate requires Linux ARM64')
    directory = Path(tempfile.mkdtemp(prefix='sample-build-', dir=cache()/'mercury'))
    source = directory/'source'
    shutil.copytree(fetch('mercury', offline=True), source)
    stage_sample(source)
    from mercury.tx import stage_tx
    stage_tx(source, replace_once)
    header = source/'common/hfi_sample_runtime.h'
    cc = record['toolchain']['cc']
    flags = ['MERCURY_HOST=daemon', 'ARQ_CRYPTO=0', 'WS_TLS=0', 'HAVE_HAMLIB=0',
             f'EXTRA_CFLAGS=-fPIC -include {header}', f'INIPARSER_CFLAGS=-I{source}/common/iniparser']
    subprocess.run(['make', '-j1', 'libmercury_host.a', *flags], cwd=source, check=True)
    includes = ['host', 'common', 'common/iniparser', 'modem', 'modem/freedv', 'audioio',
                'datalink_arq', 'data_interfaces', 'gui_interface', 'radio_io', 'datalink_broadcast']
    # Compile the runtime without its interposition macros; all native objects
    # (including the separately linked ring implementation) use those macros.
    runtime = directory/'runtime.o'
    subprocess.run([cc, '-fPIC', '-O2', '-c', str(HERE/'sample_runtime.c'), '-o', str(runtime)], check=True)
    artifact = directory/'mercury-sample.so'
    subprocess.run([cc, '-shared', '-fPIC', '-O2', '-include', str(header),
                    *[f'-I{source/i}' for i in includes], str(HERE/'bridge.c'), str(HERE/'sample_bridge.c'),
                    '-Wl,--whole-archive', str(source/'libmercury_host.a'), '-Wl,--no-whole-archive',
                    str(source/'modem/freedv/libfreedvdata.a'),
                    str(source/'common/iniparser/iniparser.c'), str(source/'common/iniparser/dictionary.c'),
                    str(source/'common/ring_buffer_posix.c'), str(source/'common/shm_posix.c'), str(runtime),
                    str(HERE/'storage.c'),
                    *['-Wl,--wrap='+name for name in ('malloc','calloc','realloc','free','strdup',
                                                     'memalign','aligned_alloc','posix_memalign','mmap')],
                    '-lm', '-lpthread', '-o', str(artifact)], check=True)
    # An independent driver calls the unchanged native backend APIs. This
    # detects DSP changes caused by the candidate build, separate from timing.
    reference_source = directory/'sample-vectors.c'
    reference_source.write_text((HERE/'reference.c').read_text().replace(
        '    if(argc!=2)return 2;',
        '    hfi_runtime_start(1700000000000ULL);\n    if(argc!=2)return 2;'))
    reference = directory/'sample-vectors'
    subprocess.run([cc, '-O2', '-include', str(header),
                    *[f'-I{source/i}' for i in includes], str(reference_source),
                    str(artifact), '-Wl,-rpath,'+str(directory), '-lm', '-lpthread',
                    '-o', str(reference)], check=True)
    unresolved = subprocess.check_output(['nm', '-u', str(artifact)], text=True)
    (directory/'undefined-symbols.txt').write_text(unresolved)
    forbidden = ('pthread_create', 'pthread_join', 'pthread_mutex_lock', 'pthread_mutex_trylock',
                 'pthread_mutex_unlock', 'pthread_cond_wait', 'pthread_cond_timedwait', 'usleep',
                 'nanosleep', 'clock_gettime', 'gettimeofday', 'sleep', 'time', 'getrandom')
    symbols = {line.split()[-1].split('@')[0] for line in unresolved.splitlines() if line.split()}
    if symbols.intersection(forbidden):
        raise RuntimeError(f'unowned native service: {sorted(symbols.intersection(forbidden))}')
    sizes=subprocess.check_output(['size','-A',str(artifact)],text=True)
    static_bytes=sum(int(line.split()[1]) for line in sizes.splitlines()
                     if line.split() and line.split()[0] in ('.bss','.data','.data.rel.ro','.rodata'))
    if static_bytes<=0:raise RuntimeError('native static storage inventory unavailable')
    result = dict(schema='hfinterop.mercury-staged-candidate/1', rig=rig('mercury'), base_binding=record['binding'],
                  adapter=adapter_identity('mercury'), platform=platform.platform(),
                  source=str(source), source_digest=digest(inventory(source)),
                  artifact=str(artifact), artifact_sha256=sha256(artifact),
                  probe=str(reference), probe_sha256=sha256(reference),
                  flags=flags, compiler=record['toolchain'],
                  storage=dict(native_heap_bound=2*1024**3,static_bytes=static_bytes,sections=sizes),
                  undefined_symbols=unresolved, qualified=False)
    result['binding'] = digest(result)
    write_receipt(cache()/'mercury/staged-candidate.json', result)
    return result


_built = set()


def built_tree(root, expected):
    """Hash a source tree once per process; every check rehashes the artifacts built from it."""
    if (str(root), expected) not in _built:
        verify_tree(root, expected)
        _built.add((str(root), expected))


def validate_candidate():
    base = validate('mercury', tree=built_tree)
    path = cache()/'mercury/staged-candidate.json'
    record = json.loads(path.read_text())
    if (record['base_binding'] != base['binding'] or record['adapter'] != adapter_identity('mercury')
            or record['platform'] != platform.platform()
            or record['artifact_sha256'] != sha256(record['artifact'])
            or record['probe_sha256'] != sha256(record['probe'])
            or record['binding'] != digest({k:v for k,v in record.items() if k!='binding'})):
        raise RuntimeError('staged candidate binding differs')
    built_tree(record['source'], record['source_digest'])
    return base, record


def vectors(directory):
    base, candidate = validate_candidate()
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    inventories = []
    for name, probe in (('native', base['probes'][1]), ('staged', candidate['probe'])):
        out = directory/name
        out.mkdir()
        with (directory/(name+'.log')).open('xb') as log:
            subprocess.run([probe, str(out)], stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=180)
        inventories.append(inventory(out))
    if not inventories[0] or inventories[0] != inventories[1]:
        raise RuntimeError('candidate backend PCM/decode vectors differ from native reference')
    result = dict(schema='hfinterop.mercury-staged-vectors/1', rig=rig('mercury'), candidate_binding=candidate['binding'],
                  artifacts=inventories[0], timing_qualified=False, throughput_qualified=False)
    write_receipt(directory/'vectors.json', result)
    return result


def tx_reference(directory):
    """Independent ordinary native renderer with the same capture-only hook."""
    base,_=validate_candidate()
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=False)
    source=directory/'source';shutil.copytree(base['source'],source)
    from mercury.tx import stage_tx
    stage_tx(source,replace_once)
    flags=['MERCURY_HOST=daemon','ARQ_CRYPTO=0','WS_TLS=0','HAVE_HAMLIB=0',
           'EXTRA_CFLAGS=-fPIC',f'INIPARSER_CFLAGS=-I{source}/common/iniparser']
    subprocess.run(['make','-j1','libmercury_host.a',*flags],cwd=source,check=True)
    includes=['host','common','common/iniparser','modem','modem/freedv','audioio',
              'datalink_arq','data_interfaces','gui_interface','radio_io','datalink_broadcast']
    artifact=directory/'tx-reference.so'
    subprocess.run([base['toolchain']['cc'],'-shared','-fPIC','-O2',
        *['-I'+str(source/p) for p in includes],str(HERE/'bridge.c'),
        '-Wl,--whole-archive',str(source/'libmercury_host.a'),'-Wl,--no-whole-archive',
        str(source/'modem/freedv/libfreedvdata.a'),str(source/'common/iniparser/iniparser.c'),
        str(source/'common/iniparser/dictionary.c'),str(source/'common/ring_buffer_posix.c'),
        str(source/'common/shm_posix.c'),'-lm','-lpthread','-o',str(artifact)],check=True)
    write_receipt(directory/'reference.json',dict(rig=rig('mercury'),base_binding=base['binding'],
        source=str(source),source_digest=digest(inventory(source)),artifact=str(artifact),artifact_sha256=sha256(artifact),
        flags=flags,compiler=base['toolchain'],fixture_sha256=sha256(HERE/'tx_level.c')))
    return artifact


if __name__ == '__main__':
    if len(sys.argv) == 1:
        print(json.dumps(build(), indent=2))
    elif len(sys.argv) == 3 and sys.argv[1] == 'vectors':
        print(json.dumps(vectors(sys.argv[2]), indent=2))
    else:
        raise SystemExit('usage: python -m mercury.staged_build [vectors OUTPUT]')
