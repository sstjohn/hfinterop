# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Per-trial measurements that the Winlink HF modem acceptance standard asks for.

The standard sets SNR as mean-square signal over noise in 300-3,300 Hz, checks
each point to within 1 dB at both receivers and caps 99% occupied bandwidth at
2.4 kHz. Throughput records and flags these; none gates a run.
"""
from functools import lru_cache
import math
from pathlib import Path

import numpy as np

from channel_filters import RATE, coefficients, filter_receipt
from sweep_runner import BLOCK
from winlink.spectrum import Bursts
from winlink.standard import OCCUPIED_CEILING_HZ, PASSBAND_HZ, SNR_TOLERANCE_DB, peak_referenced


@lru_cache(maxsize=1)
def noise_band():
    """Receiver noise integral over the standard's band and its share of all noise power."""
    from scipy import signal
    f, response = signal.freqz(coefficients().real, worN=262144, fs=RATE)
    lo, hi = PASSBAND_HZ
    grid = np.r_[lo, f[(f > lo) & (f < hi)], hi]
    integral = float(np.trapezoid(np.interp(grid, f, abs(response)**2), grid))
    return integral, integral/filter_receipt()['noise_enbw_hz']


def received_snr(receipt):
    """Measured mean-power SNR at one receiver, from the channel's level receipt.

    Signal is the received noise-free energy over the transmitter's active
    samples, so silence and filter tails do not dilute it and fading averages
    over the trial. Noise is the realized receiver noise scaled to the
    standard's band, exact for white noise through the known channel filter.
    """
    p, levels = receipt['parameters'], receipt['levels']
    tx, signal, noise = levels['tx'], levels['signal'], levels['noise']
    integral, share = noise_band()
    reference = filter_receipt()['reference_integrals_hz'][str(p['snr_reference_hz'])]
    result = dict(snr_reference_hz=p['snr_reference_hz'], noise_band_hz=list(PASSBAND_HZ),
                  tolerance_db=SNR_TOLERANCE_DB, set_snr_db=None, set_band_snr_db=None,
                  measured_snr_db=None, difference_db=None, within_tolerance=None,
                  signal_power=None, noise_power=None, transmit_papr_db=None, peak_referenced_snr_db=None)
    if not p['noise_enabled']:
        return result | dict(status='noise-free')
    result.update(set_snr_db=p['snr_db'], set_band_snr_db=p['snr_db']+10*math.log10(reference/integral))
    if not tx['active_count'] or not signal['energy'] or not noise['energy']:
        return result | dict(status='no-signal')
    s = signal['energy']/tx['active_count']
    n = noise['energy']/noise['count']*share
    measured = 10*math.log10(s/n)
    papr = 10*math.log10(tx['peak']**2*tx['active_count']/tx['energy'])
    difference = measured-result['set_band_snr_db']
    return result | dict(status='measured', measured_snr_db=measured, difference_db=difference,
                         within_tolerance=abs(difference) <= SNR_TOLERANCE_DB, signal_power=s, noise_power=n,
                         transmit_papr_db=papr, peak_referenced_snr_db=peak_referenced(measured, papr))


def transmit_bandwidth(path):
    """99% occupied bandwidth of each keyed burst in one station's recorded transmit audio."""
    path = Path(path)
    result = dict(ceiling_hz=OCCUPIED_CEILING_HZ, within_ceiling=None)
    if not path.is_file() or path.stat().st_size % 8:
        return result | dict(status='missing-audio')
    x = np.memmap(path, dtype='<f8', mode='r') if path.stat().st_size else np.empty(0)
    bursts = Bursts()
    for start in range(0, len(x), RATE):
        block = np.asarray(x[start:start+RATE])
        if not np.isfinite(block).all():
            return result | dict(status='nonfinite-audio')
        # Bursts splits at silence between calls, so feed it the bus block size the session uses.
        for i in range(0, len(block), BLOCK):
            bursts.add(block[i:i+BLOCK])
    receipt = bursts.receipt()
    if receipt['widest'] is None:
        return result | dict(status='silent')
    return result | receipt | dict(status='measured', within_ceiling=receipt['widest']['width_hz'] <= OCCUPIED_CEILING_HZ)


def transmit_bandwidths(directory):
    return {side: transmit_bandwidth(Path(directory)/f'tx-{side.lower()}.f64le') for side in 'AB'}
