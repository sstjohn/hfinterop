# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned hf source, the local hfkernel build and its staged endpoint."""
from pathlib import Path
import shutil
import subprocess
import sys
from interop_kit import cache, rig, sha256, selection as read_receipt, write_receipt
from hf import build
from hf.staged import FRAGMENT, QUEUE, SETTING_IDENTITY

HERE = Path(__file__).resolve().parent

SOURCE_URL = 'https://github.com/DavidGriffith/hf'
CACHE = cache('hf')
RECEIPT = CACHE / 'build.json'
BINARY = CACHE / 'build' / 'hfkernel'
SETTING = dict(protocol='pactor1', bandwidth_hz=500, identity=SETTING_IDENTITY, connect='normal',
               surface='core-session', compression='OFF', clock_contract='staged-sample/1',
               sample_rate=48000, native_rate=8000, host_quantum=FRAGMENT, speed_levels=[100, 200],
               cycles=['short'])
THROUGHPUT_CAPABILITY = dict(status='ready', semantics='aggregate-host-pending-excludes-arq/1',
                             native_storage_bound=QUEUE, encoded_storage_bound=2 * QUEUE)
CALIBRATION = dict(policy='full-scale-sine-to-rms-012/1', target_rms=.12,
                   conversion='native int16 8 kHz <-> f64le 48 kHz through single_impl.audio.Convert')


def kit_inputs():
    return {p.name: sha256(p) for p in sorted(HERE.iterdir())
            if p.suffix in ('.c', '.h') or p.name == 'build.py'}


def current():
    return dict(schema='hfinterop.hf-build/1', source_url=SOURCE_URL, source_pin=build.COMMIT,
                binary=str(BINARY), binary_sha256=sha256(BINARY), kit_inputs=kit_inputs(),
                compiler=subprocess.check_output([build.CC, '--version'], text=True).splitlines()[0])


def setup(source):
    shutil.rmtree(CACHE / 'build', ignore_errors=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    with (CACHE / 'build.log').open('w') as log:
        subprocess.run([sys.executable, HERE / 'build.py', Path(source).resolve(), CACHE / 'build'],
                       stdout=log, stderr=subprocess.STDOUT, check=True)
    write_receipt(RECEIPT, current())


def selection():
    return read_receipt(RECEIPT)


def validate():
    if not BINARY.is_file() or selection() != current():
        raise RuntimeError('hf setup receipt absent or stale; run: hfinterop --kit hf setup <hf clone>')


def descriptor(protocol='pactor1', surface='adapter-default', receipt=None):
    if protocol != 'pactor1' or surface not in ('adapter-default', 'core-session') or receipt:
        raise ValueError('hf offers PACTOR-1 on the core-session surface from a local setup')
    validate()
    return dict(status='ready', reason=None, surface='core-session', bandwidths_hz=[SETTING['bandwidth_hz']],
                setting_identity=SETTING['identity'], setting=SETTING, source_receipt=selection(),
                calibration=CALIBRATION, rig=rig('hf'), receipt_path=str(RECEIPT), explicit_receipt=False,
                worker=dict(kind='staged-pipe', protocol='pactor', host_stage=True, same_sample_rounds=False,
                            clock_contract='staged-sample/1', sample_quantum=1, host_quantum=FRAGMENT,
                            argv=[sys.executable, str(HERE / 'staged.py'), str(BINARY), '{call}', '{remote}']),
                python=sys.executable)
