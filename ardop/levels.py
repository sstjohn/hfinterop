# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Frame-family gains calibrated once from deterministic native fixtures."""
import hashlib
import numpy as np
from ardop.contracts import LEVEL, BURST_LEVEL

DATA_FRAMES=dict(zip((0x48,0x42,0x40,0x44,0x46,0x4c,0x4a,0x50,0x52,0x54,0x60,0x62,0x64,0x70,0x72,0x74),
    ('4FSK.200.50S.E','4PSK.200.100S.E','4PSK.200.100.E','8PSK.200.100.E','16QAM.200.100.E',
     '4FSK.500.100S.E','4FSK.500.100.E','4PSK.500.100.E','8PSK.500.100.E','16QAM.500.100.E',
     '4PSK.1000.100.E','8PSK.1000.100.E','16QAM.1000.100.E','4PSK.2000.100.E','8PSK.2000.100.E','16QAM.2000.100.E')))

def calibration(fixtures):
    rows={}
    for key,samples in fixtures.items():
        x=np.asarray(samples,dtype='<f8');mask=x!=0
        if not mask.any() or not np.isfinite(x).all():raise ValueError('invalid calibration fixture')
        rms=float(np.sqrt(np.mean(x[mask]**2)))
        gain=.12/rms
        if gain*max(abs(x))>=1:raise ValueError('calibration lacks headroom')
        rows[key]=dict(native_rms=rms,gain=gain,active_samples=int(mask.sum()),
                       sha256=hashlib.sha256(x.tobytes()).hexdigest(),peak=float(max(abs(x))))
    return dict(policy=LEVEL,target_rms=.12,mask='nonzero samples of complete native fixture',
                frames=rows,control_family='4FSK 50 baud; all control bandwidths',
                data_families='per even frame type; odd twin shares gain; includes bandwidth and carrier count')

def peak_calibration(peaks,artifacts):
    """One gain for every transmission of a station, from the peak of its fixtures."""
    if not peaks:raise ValueError('invalid calibration fixture')
    peak=max(peaks.values())/32768
    if not 0<peak<=1:raise ValueError('invalid calibration fixture')
    return dict(policy=BURST_LEVEL,target_peak=.19,native_peak=peak,gain=.19/peak,
                fixtures={name:dict(peak=value,sha256=artifacts[name]) for name,value in peaks.items()})

def gain_for(record,frame):
    if record['policy']!=LEVEL:raise ValueError('level policy differs')
    key=f'{frame&~1:02x}' if 0x40<=frame<=0x7f else 'control'
    try:return record['frames'][key]['gain']
    except KeyError as e:raise ValueError(f'uncalibrated native frame: {frame:02x}') from e
