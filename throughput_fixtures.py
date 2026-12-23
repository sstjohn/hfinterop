# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Retained deterministic TX fixtures and the opt-in peak admission gate."""
import hashlib
import math
from pathlib import Path

import numpy as np
from interop_kit import sha256
from throughput_admission import LEVEL_POLICY, PEAK_TARGET, burst_measurement, calibration_peak, pep_ceiling_errors

SEEDS = dict(data=(0, 1, 2, 3), control=(0,))


def payload(seed, size):
    """Deterministic payload, independent of library versions."""
    return hashlib.shake_256(b'hfinterop.fixture-payload/1:%d' % seed).digest(size)


def retain(directory, mode, seed, payload_bytes, bus, *, native_complete_burst, **facts):
    """Write one complete bus burst exclusively and measure it."""
    if native_complete_burst is not True:
        raise ValueError('complete native-marked burst required')
    path = Path(directory)/f'{mode}-{seed}.f64le'
    x = np.asarray(bus, dtype='<f8')
    m = burst_measurement(x)
    with path.open('xb') as f:
        f.write(x.tobytes())
    peak_db = 20*math.log10(m['peak']/PEAK_TARGET)
    return dict(mode=mode, fixture_seed=seed, payload_bytes=payload_bytes, path=str(path.resolve()),
                sha256=sha256(path), bytes=path.stat().st_size, native_complete_burst=True,
                level_db=m['level_db'], peak=m['peak'], peak_db=peak_db, peak_shortfall_db=max(0., -peak_db), width_hz=m['width_hz'],
                rms=m['rms'], lower_hz=m['lower_hz'], upper_hz=m['upper_hz'], **facts)


def level_errors(fixtures, modes):
    """The admission level gate, applied before any manifest exists."""
    kinds = {m['id']: m['kind'] for m in modes}
    if any(f['mode'] not in kinds for f in fixtures):
        raise ValueError('fixture outside native inventory')
    if any(kind not in ('data', 'control') for kind in kinds.values()):
        raise ValueError('missing native frame classification')
    return pep_ceiling_errors(fixtures) + [f"invalid capture level: {f['mode']} seed {f['fixture_seed']}"
            for f in fixtures
            if not (math.isfinite(f['rms']) and f['rms'] > 0 and 0 < f['peak'] < 1)]


def setting_calibration(directory, setting, captures, modes):
    """Retain unity-gain bursts, then freeze one scalar at their maximum peak."""
    kinds = {m['id']: m['kind'] for m in modes}
    peaks, references = [], []
    for mode, seed, samples in captures:
        if kinds.get(mode) not in ('data', 'control'):
            raise ValueError('calibration requires native frame classification')
        x = np.asarray(samples, dtype='<f8')
        peaks.append(calibration_peak(x))
        path = Path(directory)/f'{mode}-{seed}.f64le'
        with path.open('xb') as f:
            f.write(x.tobytes())
        references.append(dict(mode=mode, fixture_seed=seed,
                               capture=dict(path=str(path.resolve()), sha256=sha256(path), bytes=path.stat().st_size)))
    if not peaks:
        raise ValueError('empty setting calibration')
    # WHY: a PEP ceiling lets quieter frames retain their native level differences.
    return dict(policy=LEVEL_POLICY, setting_hz=setting, peak_target=PEAK_TARGET,
                gain=PEAK_TARGET/max(peaks), references=references)

