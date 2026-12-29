# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Measure an audio path with a known 16QAM test signal: MER, EVM, error split and compression.

A seeded 16QAM burst on a 1,500 Hz carrier at 1,000 Bd sits between two known
markers. The receiver finds both markers, which fixes start, sample-clock
ratio and carrier offset, then fits a least-squares equalizer to the known
symbols. Additive noise scatters every constellation point alike; compression
pulls the outer ring in towards the inner one.
"""
import argparse
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sys

import numpy as np
from scipy import signal
from scipy.io import wavfile

import front_end

SCHEMA = 'hfinterop.audio-mer/1'
RATE = 48000
CARRIER_HZ = 1500.
BAUD = 1000
SPS = RATE//BAUD
ROLLOFF = .25
SPAN = 12
SEED = 16
DATA = 4000
MARKER = 64
GAP = 4800
LEVEL = .12
TAPS = 11
# 64 ms phase blocks follow rig drift and leave 1/128 of the noise in the fit.
BLOCK = 64
SEARCH_HZ = np.arange(-48., 49., 8.)
CLOCK_PPM = 1000
SNR_REFERENCE_HZ = 2500
COMPRESSION_DB = .05
FOUND = .5


def rrc():
    t = np.arange(-SPAN*SPS, SPAN*SPS+1)/SPS
    b = ROLLOFF
    with np.errstate(divide='ignore', invalid='ignore'):
        h = (np.sin(np.pi*t*(1-b))+4*b*t*np.cos(np.pi*t*(1+b)))/(np.pi*t*(1-(4*b*t)**2))
    h[t == 0] = 1-b+4*b/np.pi
    h[np.isclose(abs(t), 1/(4*b))] = b/math.sqrt(2)*((1+2/np.pi)*math.sin(np.pi/(4*b))+(1-2/np.pi)*math.cos(np.pi/(4*b)))
    return h/np.linalg.norm(h)


@lru_cache(maxsize=None)
def reference():
    """The symbols and the int16 test signal."""
    rng = np.random.default_rng(SEED)
    levels = np.array([-3., -1., 1., 3.])
    data = levels[rng.integers(4, size=DATA)]+1j*levels[rng.integers(4, size=DATA)]
    opening, closing = 3*(rng.choice([-1., 1.], (2, MARKER))+1j*rng.choice([-1., 1.], (2, MARKER)))
    symbols = np.concatenate((opening, data, closing))
    pulses = np.zeros(len(symbols)*SPS, complex)
    pulses[::SPS] = symbols
    base = np.convolve(pulses, rrc())
    x = np.real(base*np.exp(2j*np.pi*CARRIER_HZ*np.arange(len(base))/RATE))
    x = np.concatenate((np.zeros(GAP), x*LEVEL/np.sqrt(np.mean(x**2)), np.zeros(GAP)))
    pcm = np.round(x*32767).astype(np.int16)
    pcm.flags.writeable = symbols.flags.writeable = False
    return symbols, pcm


def waveform():
    return reference()[1]/32768


def describe():
    return dict(modulation='16qam', rate=RATE, carrier_hz=CARRIER_HZ, symbol_rate=BAUD,
                pulse=f'root raised cosine, rolloff {ROLLOFF}, {2*SPAN} symbols', seed=SEED,
                data_symbols=DATA, marker_symbols=MARKER, level_rms=LEVEL,
                pcm_sha256=hashlib.sha256(reference()[1].astype('<i2').tobytes()).hexdigest())


def baseband(x, offset_hz=0.):
    return signal.fftconvolve(2*x*np.exp(-2j*np.pi*(CARRIER_HZ+offset_hz)*np.arange(len(x))/RATE), rrc())


@lru_cache(maxsize=None)
def templates():
    """Each marker's matched-filter output in the reference, and where it starts."""
    z = baseband(waveform())
    first = GAP+2*SPAN*SPS
    out = []
    for k in (0, MARKER+DATA):
        at = first+k*SPS
        out.append((at, z[at:at+MARKER*SPS]))
    return tuple(out)


def correlate(z, template, offset_hz=0., step=1):
    """Where the template best matches z, in z's samples, and the normalized correlation there."""
    z, t = z[::step], template[::step]
    t = t*np.exp(2j*np.pi*offset_hz*np.arange(len(t))*step/RATE)
    c = np.abs(signal.correlate(z, t, mode='valid', method='fft'))
    energy = signal.fftconvolve(np.abs(z)**2, np.ones(len(t)), mode='valid')
    # Silence would otherwise divide rounding error by rounding error.
    rho = c/(np.linalg.norm(t)*np.sqrt(np.maximum(energy, 1e-6*energy.max())))
    i = int(np.argmax(rho))
    shift = 0.
    if 0 < i < len(c)-1:
        a, b, d = c[i-1:i+2]
        shift = .5*(a-d)/(a-2*b+d) if a-2*b+d else 0.
    return (i+shift)*step, float(rho[i])


def near(z, template, at, width):
    lo = max(0, int(at)-width)
    hi = int(at)+width+len(template)
    if hi > len(z):
        raise ValueError('capture ends before the closing marker')
    c, rho = correlate(z[lo:hi], template)
    if rho < FOUND:
        raise ValueError(f'marker not found (correlation {rho:.2f})')
    return lo+c, rho


def interpolate(z, at):
    n = np.arange(len(z))
    return np.interp(at, n, z.real)+1j*np.interp(at, n, z.imag)


def carrier_phase(z, c1, ratio):
    """Block centres in symbols, and the carrier phase fitted to the known symbols in each block."""
    symbols = reference()[0]
    product = interpolate(z, c1+np.arange(len(symbols))*SPS*ratio)*np.conj(symbols)
    blocks = len(product)//BLOCK*BLOCK
    phase = np.unwrap(np.angle(product[:blocks].reshape(-1, BLOCK).sum(axis=1)))
    return np.arange(len(phase))*BLOCK+(BLOCK-1)/2, phase


def recover(x):
    """The equalized data symbols, and how they were recovered."""
    (p1, t1), (p2, t2) = templates()
    if len(x) < len(t1) or not np.any(x):
        raise ValueError('no test signal found')
    z = baseband(x)
    # The matched filter passes a carrier offset within the search grid; the
    # coarse search runs at 6 kHz, where the filtered baseband still fits.
    c1, rho1, offset = max((correlate(z, t1, f, step=8)+(f,) for f in SEARCH_HZ), key=lambda r: r[1])
    if rho1 < FOUND:
        raise ValueError(f'no test signal found (marker correlation {rho1:.2f})')
    span = p2-p1
    c2 = c1+span
    width = int(span*CLOCK_PPM*1e-6)+SPS
    for _ in range(3):
        # Mixing the offset out before the matched filter keeps the markers
        # symmetric, so their peaks, and the clock ratio, are unbiased.
        z = baseband(x, offset)
        c1, rho1 = near(z, t1, c1, width if _ == 0 else SPS)
        c2, rho2 = near(z, t2, c2, width if _ == 0 else SPS)
        ratio = (c2-c1)/span
        # A marker stretched by the clock peaks where its middle, not its start, aligns.
        start = c1-(ratio-1)*len(t1)/2
        centre, phase = carrier_phase(z, start, ratio)
        seconds = centre/BAUD
        line = np.polyfit(seconds, phase, 1)
        if _ < 2:
            offset += line[0]/(2*np.pi)

    # The equalizer fits under a phase track it cannot follow, and block phases
    # from unequalized symbols carry the path's ISI, so the two alternate.
    symbols = reference()[0]
    d = np.arange(MARKER, MARKER+DATA)
    s = symbols[d]
    tap = d[:, None]+(np.arange(TAPS)-TAPS//2)/2
    raw = interpolate(z, start+tap*SPS*ratio)
    blocks = DATA//BLOCK*BLOCK
    at = d[:blocks].reshape(-1, BLOCK).mean(axis=1)
    track = np.interp(at, centre, phase)
    for _ in range(3):
        rows = raw*np.exp(-1j*along(tap, at, track))
        r = rows@np.linalg.lstsq(rows, s, rcond=None)[0]
        # Least squares shrinks the fit towards zero under noise; MER is measured at unit gain.
        r *= np.vdot(s, s)/np.vdot(s, r)
        residual = np.unwrap(np.angle((r[:blocks]*np.conj(s[:blocks])).reshape(-1, BLOCK).sum(axis=1)))
        if _ < 2:
            track = track+residual
    track = track+residual
    seconds = at/BAUD
    wander = track-np.polyval(np.polyfit(seconds, track, 1), seconds)
    # Each block's phase estimate carries error/(2 B |s|^2) of variance from noise.
    noise = np.mean(np.abs(r-s)**2)/(2*BLOCK*np.mean(np.abs(s)**2))
    how = dict(marker_at_s=(start-SPAN*SPS)/RATE, marker_correlation=[rho1, rho2], clock_ppm=(ratio-1)*1e6,
               carrier_offset_hz=offset,
               carrier_drift_hz=np.polyfit(seconds, track, 2)[0]*np.ptp(seconds)/np.pi,
               phase_wander_rms_deg=math.degrees(math.sqrt(max(0., np.mean(wander**2)-noise))),
               phase_track=f'{BLOCK}-symbol blocks of equalized symbols, interpolated; wander is the RMS '
                           'departure from a constant offset, less the blocks\' expected noise',
               equalizer=f'{TAPS} taps at half-symbol spacing, least squares on the known symbols')
    return r, s, how


def along(at, x, y):
    """y(x) interpolated at `at`, extended linearly past both ends."""
    x = np.r_[2*x[0]-x[1], x, 2*x[-1]-x[-2]]
    y = np.r_[2*y[0]-y[1], y, 2*y[-1]-y[-2]]
    return np.interp(at, x, y)


def db(ratio):
    return 10*math.log10(ratio) if ratio > 0 else None


def measure(x):
    r, s, how = recover(np.asarray(x, dtype=float))
    e = r-s
    power = np.abs(s)**2
    es, error = power.mean(), np.mean(np.abs(e)**2)
    points, which = np.unique(s, return_inverse=True)
    centroid = np.array([e[which == j].mean() for j in range(len(points))])[which]
    scatter = np.mean(np.abs(e-centroid)**2)
    # Each point's mean error also carries scatter/n of noise; take that out.
    correlated = np.mean(np.abs(centroid)**2)-scatter*len(points)/len(s)
    rings = []
    for p in np.unique(power):
        ring = power == p
        radial = np.real(r[ring]*np.conj(s[ring]))/p
        rings.append(dict(gain=radial.mean(), error=radial.std()/math.sqrt(ring.sum())))
    inner, outer = rings[0], rings[-1]
    compression = 20*math.log10(outer['gain']/inner['gain'])
    uncertainty = 20/math.log(10)*math.hypot(outer['error']/outer['gain'], inner['error']/inner['gain'])
    return dict(
        mer_db=db(es/error),
        evm_rms_percent=100*math.sqrt(error/es),
        correlated_mer_db=db(es/correlated),
        uncorrelated_mer_db=db(es/scatter),
        uncorrelated_snr_db=db(es/scatter*BAUD/SNR_REFERENCE_HZ),
        snr_reference_hz=SNR_REFERENCE_HZ,
        compression=dict(outer_vs_inner_db=compression, standard_error_db=uncertainty,
                         ring_gain_db=[20*math.log10(g['gain']) for g in rings],
                         detected=compression < -max(COMPRESSION_DB, 4*uncertainty)),
        recovery=how)


def rig_path(x, tx='ideal/1', rx='ideal/1', snr_db=None, seed=1):
    """x through a TX rig, AWGN, and an RX rig. The noise is snr_db below 0.12 RMS in 2,500 Hz,
    the signal's level before the TX rig, whatever the rig's filter and ALC take off."""
    a, b = (front_end.Station(front_end.resolve(p)) for p in (tx, rx))
    y = a.tx(x)
    if snr_db is not None:
        sigma = LEVEL*math.sqrt(10**(-snr_db/10)*RATE/(2*SNR_REFERENCE_HZ))
        y = y+sigma*np.random.default_rng(seed).standard_normal(len(y))
    return b.rx(y)


def read_wav(path):
    rate, x = wavfile.read(path)
    if x.ndim > 1:
        x = x[:, 0]
    if x.dtype.kind in 'iu':
        info = np.iinfo(x.dtype)
        x = (x.astype(float)-(info.max+info.min+1)/2)/((info.max-info.min+1)/2)
    x = x.astype(float)
    if rate != RATE:
        g = math.gcd(rate, RATE)
        x = signal.resample_poly(x, RATE//g, rate//g)
    return x, rate


def rounded(value):
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [rounded(v) for v in value]
    return round(float(value), 3)+0. if isinstance(value, (float, np.floating)) else value


def main(argv=None):
    parser = argparse.ArgumentParser(prog='hfinterop audio-mer', description=__doc__.splitlines()[0])
    parser.add_argument('capture', nargs='?', type=Path, help='Recorded WAV of the test signal; first channel, any rate.')
    parser.add_argument('--write', type=Path, metavar='WAV', help='Write the test signal as 16-bit mono 48 kHz WAV.')
    parser.add_argument('--tx-rig', default='ideal/1', choices=sorted(front_end.PROFILES), help='Simulated TX front end. Default: ideal/1.')
    parser.add_argument('--rx-rig', default='ideal/1', choices=sorted(front_end.PROFILES), help='Simulated RX front end. Default: ideal/1.')
    parser.add_argument('--snr-db', type=float, help='AWGN between the simulated rigs, below 0.12 RMS before the TX rig, in 2,500 Hz.')
    parser.add_argument('--out', type=Path, help='Write the receipt here instead of standard output.')
    args = parser.parse_args(argv)
    if args.write:
        if args.capture:
            parser.error('--write takes no capture')
        wavfile.write(args.write, RATE, reference()[1])
        return 0
    try:
        if args.capture:
            if (args.tx_rig, args.rx_rig, args.snr_db) != ('ideal/1', 'ideal/1', None):
                parser.error('rig options apply only without a capture')
            x, rate = read_wav(args.capture)
            source = dict(capture=str(args.capture), rate=rate,
                          sha256=hashlib.sha256(args.capture.read_bytes()).hexdigest())
        else:
            x = rig_path(waveform(), args.tx_rig, args.rx_rig, args.snr_db)
            source = dict(tx_rig=args.tx_rig, rx_rig=args.rx_rig, awgn_snr_db=args.snr_db,
                          awgn_reference=f'{LEVEL} RMS before the TX rig, noise in {SNR_REFERENCE_HZ} Hz',
                          awgn_seed=1 if args.snr_db is not None else None)
        receipt = dict(schema=SCHEMA, signal=describe(), source=source, **measure(x))
    except (ValueError, OSError) as error:
        print(f'audio-mer: {error}', file=sys.stderr)
        return 2
    text = json.dumps(rounded(receipt), indent=2)+'\n'
    if args.out:
        args.out.write_text(text)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
