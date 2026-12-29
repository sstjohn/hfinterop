# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Ion HF's IONOS port as a second channel."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess

import numpy as np

from interop_channel import LevelStats
from interop_kit import cache, git, sha256, write_receipt
from winlink.channel import BandFilter, DELAY, REFERENCE_RMS, filter_receipt
from winlink.standard import IONOS_SPREAD_SIGMAS, PASSBAND_HZ, SPREAD_DEFINITION

HERE = Path(__file__).resolve().parent/'ionos_box'
CACHE = cache('winlink-ionos')
RECEIPT = CACHE/'build.json'
PATHS = 2
BLOCK = 240
BOX_DELAY = 193
MODES = {'awgn/1': 'WGN', 'watterson-good/1': 'MPG', 'watterson-moderate/1': 'MPM', 'watterson-poor-midlat/1': 'MPP'}
MANIFEST = '''[package]
name = "ionos_box"
version = "0.0.0"
edition = "2024"
publish = false

[dependencies]
ion-dsp = { path = "../ion-dsp" }
'''
WORKSPACE = '''[workspace]
resolver = "2"
members = ["ion-dsp", "ionos_box"]

[profile.release]
lto = "thin"
codegen-units = 1
'''


def pin():
    return json.loads((HERE.parent.parent/'ion/pin.json').read_text())


def checkout(p, root):
    """Bring the managed clone to the pinned commit, whatever an earlier setup left there."""
    if not (root/'.git').is_dir():
        shutil.rmtree(root, ignore_errors=True)
        subprocess.run(['git', 'clone', '--quiet', '--no-checkout', p['repository'], str(root)], check=True, timeout=600)
    if subprocess.run(['git', '-C', str(root), 'cat-file', '-e', p['commit']+'^{commit}'],
                      capture_output=True).returncode:
        subprocess.run(['git', '-C', str(root), 'fetch', '--quiet', p['repository'], p['commit']], check=True, timeout=600)
    subprocess.run(['git', '-C', str(root), 'checkout', '--quiet', '--force', '--detach', p['commit']], check=True)


def setup(source=None):
    p = pin()
    if not shutil.which('cargo'):
        raise ValueError('a Rust toolchain with edition 2024 is needed; install it, then repeat setup')
    RECEIPT.unlink(missing_ok=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    root = Path(source).resolve() if source else CACHE/'ion-hf'
    if source is None:
        checkout(p, root)
    if git(root, 'rev-parse', 'HEAD') != p['commit'] or git(root, 'status', '--porcelain', '--untracked-files=no'):
        raise ValueError(f'{root} must be a clean checkout of {p["commit"]}')
    env = os.environ | dict(CARGO_TARGET_DIR=str(CACHE/'target'), CARGO_BUILD_JOBS='1')
    work = CACHE/'workspace'
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(root/'crates/ion-dsp', work/'ion-dsp')
    (work/'ionos_box/src').mkdir(parents=True)
    shutil.copyfile(HERE/'src/main.rs', work/'ionos_box/src/main.rs')
    (work/'ionos_box/Cargo.toml').write_text(MANIFEST)
    (work/'Cargo.toml').write_text(WORKSPACE)
    checked = subprocess.run(['cargo', 'test', '--offline', '-p', 'ion-dsp', '--release', 'ionos'], cwd=work, env=env,
                             text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800)
    (CACHE/'self-check.log').write_text(checked.stdout)
    if checked.returncode:
        raise ValueError(f"the port's own checks failed; see {CACHE/'self-check.log'}")
    subprocess.run(['cargo', 'build', '--offline', '--release', '-p', 'ionos_box'], cwd=work, env=env, check=True,
                   timeout=1800)
    value = dict(commit=p['commit'], repository=p['repository'], license=p['license'],
                 firmware='HFSim_BFD_2_05_Proto, rev 2.05', toolchain=subprocess.check_output(
                     ['rustc', '--version'], text=True).strip(),
                 binary=str(CACHE/'target/release/ionos_box'), binary_sha256=sha256(CACHE/'target/release/ionos_box'),
                 adapter_sha256=sha256(HERE/'src/main.rs'), self_check_log=str(CACHE/'self-check.log'),
                 self_check_sha256=sha256(CACHE/'self-check.log'),
                 self_check=[line for line in checked.stdout.splitlines() if line.startswith(('test ', 'test result'))])
    write_receipt(RECEIPT, value)
    return value


def selection():
    if not RECEIPT.exists():
        raise ValueError('run hfinterop winlink setup-ionos first')
    value = json.loads(RECEIPT.read_text())
    if value['commit'] != pin()['commit'] or value['adapter_sha256'] != sha256(HERE/'src/main.rs') \
            or value['binary_sha256'] != sha256(value['binary']):
        raise ValueError('the IONOS build is stale; repeat hfinterop winlink setup-ionos')
    return value


def identity():
    return dict(selection(), paths=PATHS, bandwidth_hz=3000, processing_rate_hz=44100, filter=filter_receipt(),
                passband_hz=list(PASSBAND_HZ), reference='mean power of the transmit audio; the port also offers peak',
                delay_samples=DELAY,
                spread_definition=SPREAD_DEFINITION,
                nominal_spread_sigmas=list(IONOS_SPREAD_SIGMAS))


class IonosChannel:
    def __init__(self, spec):
        spec.validate()
        self.spec, self.at, self.process_ = spec, 0, None
        key = f'{spec.root_seed_hex}:{spec.realization_group}:{spec.replicate}:{spec.direction}'
        self.seed = int.from_bytes(hashlib.sha256(key.encode('ascii')).digest()[:8], 'little')
        self.filters = [BandFilter(BLOCK), BandFilter(BLOCK)]
        pad = DELAY-BOX_DELAY-self.filters[0].delay
        self.pads = [np.zeros(pad), np.zeros(pad)]
        self.stats = {k: LevelStats() for k in ('tx', 'signal', 'noise', 'output')}
        self.blackout_signal_samples = 0
        snr = repr(spec.snr_db) if spec.noise_enabled else 'none'
        self.argv = [selection()['binary'], MODES[spec.model], str(PATHS), str(self.seed), repr(REFERENCE_RMS**2), snr]
        self.process_ = subprocess.Popen(self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def exchange(self, x):
        pipe = self.process_
        pipe.stdin.write(struct.pack('<I', len(x))+x.astype('<f8').tobytes())
        pipe.stdin.flush()
        raw = pipe.stdout.read(len(x)*16)
        if len(raw) != len(x)*16:
            raise ValueError('the IONOS process ended')
        return np.frombuffer(raw, '<f8').reshape(2, -1)

    def process(self, samples):
        x = np.asarray(samples, dtype=float)
        if x.ndim != 1 or self.at+len(x) > self.spec.horizon_samples:
            raise ValueError('channel needs mono samples within the declared horizon')
        if not len(x):
            return x.copy()
        self.stats['tx'].add(x)
        parts = []
        for i, raw in enumerate(self.exchange(x)):
            joined = np.concatenate((self.pads[i], self.filters[i].process(raw).real))
            parts.append(joined[:len(x)])
            self.pads[i] = joined[len(x):]
        signal, noise = parts
        out = (signal+noise)*self.spec.receive_gain
        for name, value in (('signal', signal), ('noise', noise), ('output', out)):
            self.stats[name].add(value)
        self.at += len(x)
        return out

    def receipt(self):
        from winlink.channel import measured
        clean = not any(self.stats[k].clipping_count or self.stats[k].nonfinite_count for k in ('tx', 'output'))
        return dict(implementation='hfinterop-winlink-ionos/1', seed=self.seed, argv=self.argv[1:],
                    parameters=dict(vars(self.spec)), samples=self.at, linear_valid=clean,
                    levels={k: v.receipt() for k, v in self.stats.items()}, measured=measured(self.stats))

    def close(self):
        if self.process_ is not None:
            self.process_.stdin.close()
            self.process_.stdout.close()
            self.process_.wait(timeout=10)
            self.process_ = None
