# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned signum builds and explicitly selected conformance surfaces."""
from pathlib import Path
import importlib.metadata
import platform
import subprocess
import sys
from interop_kit import cache, rig, sha256, selection as read_receipt, write_receipt
from signum import build

HERE = Path(__file__).resolve().parent
CACHE = cache('signum')
THROUGHPUT_CAPABILITY = dict(status='ready', semantics='aggregate-host-pending-excludes-arq/1',
                             native_storage_bound=65536, encoded_storage_bound=67108864)

SHRIKE_PIN = 'v0.10.3'


def binary(threads=4):
    return CACHE / f'decode-{threads}' / 'signum-seam'


def receipt(threads=4):
    return CACHE / f'build-{threads}.json'


def inputs():
    files = [p for p in HERE.iterdir() if p.suffix in ('.py', '.cpp', '.hpp')]
    files += [HERE.parent / p for p in ('single_impl/audio.py', 'single_impl/conversion.json',
                                       'hf/build.py', 'hf/staged.py', 'hf/sampleclock.c',
                                       'shrike/staged.py', 'shrike/paths.py', 'shrike/contracts.py',
                                       'shrike/endpoint.py', 'sweep_runner.py', 'interop_channel.py',
                                       'interop_kit.py', 'interop_sweep.py', 'interop_sessions.py')]
    return {str(p.relative_to(HERE.parent)): sha256(p) for p in sorted(files)}


def current(threads):
    return dict(schema='hfinterop.signum-build/1', source_url=build.URL, source_tag=build.TAG,
                source_pin=build.PIN, binary_sha256=sha256(binary(threads)),
                native_binary_sha256=sha256(binary(threads).parent / 'src/build/signum'),
                fixtures_sha256=sha256(binary(threads).parent / 'signum-fixtures'),
                adapter_inputs=inputs(), decode_threads=threads, compute_threads=0,
                realtime=False, paced=False, platform=platform.platform(),
                dependencies={name: importlib.metadata.version(name) for name in ('numpy', 'scipy', 'greenlet')},
                compiler=subprocess.check_output(['g++', '--version'], text=True).splitlines()[0],
                build_log_sha256=sha256(CACHE / f'build-{threads}.log'))


def setup(source, threads=4):
    build.require_platform()
    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / f'build-{threads}.log').open('x') as log:
        subprocess.run([sys.executable, '-m', 'signum.cli', '_build', str(Path(source).resolve()),
                        '--decode-threads', str(threads)], cwd=HERE.parent,
                       stdout=log, stderr=subprocess.STDOUT, check=True)
    write_receipt(receipt(threads), current(threads))


def validate(threads=4):
    build.require_platform()
    if read_receipt(receipt(threads)) != current(threads):
        raise RuntimeError('signum setup receipt absent or stale')


LEVELS = dict(pactor1=1, pactor2=2, pactor3=3, gqtor=4)


def setting(protocol, threads=4):
    if protocol not in LEVELS:
        raise ValueError('signum supports PACTOR-1, PACTOR-2, PACTOR-3 and GQTor')
    if threads not in (0, 4):
        raise ValueError('decode threads must be 0 or 4')
    level = LEVELS[protocol]
    cfg = dict(protocol=protocol, bandwidth_hz=500 if level < 3 else 2400,
               identity=f'signum-{protocol}-jhost4-fifo-v2-decode-{threads}', level=level,
               sample_rate=48000, native_rate=9600, host_quantum=120,
               compression='OFF', native_commands=['JHOST4', 'MOde 0', 'LIsten 0'],
               keying=dict(policy='signal-threshold-hang/1', threshold_s16=500, hang_native_samples=192),
               clock_contract='staged-sample/1', realtime=False, paced=False,
               compute_threads=0, decode_threads=threads)
    if protocol == 'gqtor':
        # GQTor deflates every link and has no switch for it; MOde 0 still governs the P1/P3 phase.
        cfg.update(compression='OFF; GQTor link deflate', native_commands=[*cfg['native_commands'], 'GQTor 1'],
                   link_mode='GQTor')
    return cfg


def descriptor(protocol, threads=4, *, surface='adapter-default', receipt_path=None):
    cfg = setting(protocol, threads)
    if surface not in ('adapter-default', 'jhost4-sample-seam') or receipt_path:
        raise ValueError('signum requires local setup and the jhost4-sample-seam surface')
    validate(threads)
    return dict(status='ready', reason=None, surface='jhost4-sample-seam', setting=cfg,
                bandwidths_hz=[cfg['bandwidth_hz']], receipt_path=str(receipt(threads)),
                explicit_receipt=False, python=sys.executable,
                setting_identity=cfg['identity'], source_receipt=read_receipt(receipt(threads)),
                rig=rig('signum'), calibration=dict(policy='native-amplitude/1',
                    conversion='s16/32768; causal ratio-5 FIR; 192 bus samples each way'),
                worker=dict(kind='staged-pipe', protocol='pactor', host_stage=True,
                    same_sample_rounds=False, clock_contract='staged-sample/1', sample_quantum=1,
                    host_quantum=120, native_binary=str(binary(threads)),
                    environment=dict(SIGNUM_COMPUTE_THREADS='0', SIGNUM_WORKER_PRIO='0'),
                    throughput=dict(endpoint='signum-local/1', short_wall_seconds=18000,
                                    journal='native-events-and-flow-changes/1'),
                    argv=[sys.executable, str(HERE / 'staged.py'),
                    str(binary(threads)), protocol, '{call}', '{remote}']))


def shrike_descriptor(protocol):
    from shrike import paths
    if paths.PIN != SHRIKE_PIN or paths.verify_checkout() != paths.release_commit():
        raise RuntimeError(f'this lane requires hfmodem {SHRIKE_PIN} exactly')
    desc = paths.descriptor('pactor3' if protocol == 'pactor2' else protocol)
    if protocol == 'pactor2':
        desc['surface'] = 'p2-experimental-sample-seam'
        desc['setting'] = dict(desc['setting'], protocol=protocol, level=2, bandwidth_hz=500,
                               identity='p2-native-sample-seam-v1', speed_levels=[1, 2, 3],
                               receive_speed_levels=[1, 2, 3, 4],
                               native_option='pactor2_only', qualification='unqualified')
        desc['setting_identity'] = desc['setting']['identity']
        desc['worker'] = dict(desc['worker'], argv=[sys.executable, str(HERE / 'shrike_p2.py'),
                                                    '{call}', '{remote}'])
    return desc
