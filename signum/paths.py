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
SHRIKE_PIN = '7c48240ab695638db949e4e065a517be85b948ab'


def binary(threads=4):
    return CACHE / f'decode-{threads}' / 'signum-seam'


def receipt(threads=4):
    return CACHE / f'build-{threads}.json'


def inputs():
    files = [p for p in HERE.iterdir() if p.suffix in ('.py', '.cpp')]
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
                adapter_inputs=inputs(), decode_threads=threads, compute_threads=0,
                realtime=False, paced=False, platform=platform.platform(),
                dependencies={name: importlib.metadata.version(name) for name in ('numpy', 'scipy', 'greenlet')},
                compiler=subprocess.check_output(['g++', '--version'], text=True).splitlines()[0],
                build_log_sha256=sha256(CACHE / f'build-{threads}.log'))


def setup(source, threads=4):
    if sys.platform != 'linux':
        raise RuntimeError('signum setup requires Linux')
    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / f'build-{threads}.log').open('x') as log:
        subprocess.run([sys.executable, '-m', 'signum.cli', '_build', str(Path(source).resolve()),
                        '--decode-threads', str(threads)], cwd=HERE.parent,
                       stdout=log, stderr=subprocess.STDOUT, check=True)
    write_receipt(receipt(threads), current(threads))


def validate(threads=4):
    if read_receipt(receipt(threads)) != current(threads):
        raise RuntimeError('signum setup receipt absent or stale')


def setting(protocol, threads=4):
    if protocol not in ('pactor1', 'pactor2', 'pactor3'):
        raise ValueError('signum supports PACTOR-1, PACTOR-2 and PACTOR-3')
    return dict(protocol=protocol, bandwidth_hz=2400 if protocol == 'pactor3' else 500,
                identity=f'signum-jhost4-fifo-v1-decode-{threads}', level=int(protocol[-1]),
                sample_rate=48000, native_rate=9600, host_quantum=120,
                compression='OFF', native_commands=['JHOST4', 'MOde 0', 'LIsten 0'],
                keying=dict(policy='signal-threshold-hang/1', threshold_s16=500, hang_native_samples=192),
                clock_contract='staged-sample/1', realtime=False, paced=False,
                compute_threads=0, decode_threads=threads)


def descriptor(protocol, threads=4):
    validate(threads)
    cfg = setting(protocol, threads)
    return dict(status='ready', surface='jhost4-sample-seam', setting=cfg,
                setting_identity=cfg['identity'], source_receipt=read_receipt(receipt(threads)),
                rig=rig('signum'), calibration=dict(policy='native-amplitude/1',
                    conversion='s16/32768; causal ratio-5 FIR; 192 bus samples each way'),
                worker=dict(kind='staged-pipe', protocol='pactor', host_stage=True,
                    same_sample_rounds=False, clock_contract='staged-sample/1', sample_quantum=1,
                    host_quantum=120, argv=[sys.executable, str(HERE / 'staged.py'),
                    str(binary(threads)), protocol, '{call}', '{remote}']))


def shrike_descriptor(protocol):
    from shrike import paths
    if paths.PIN != SHRIKE_PIN:
        raise RuntimeError('this lane requires hfmodem v0.8.4 exactly')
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
