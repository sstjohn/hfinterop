# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned causal 8/48 kHz conversion, 80/480 sample quantum, unity gain."""
import json
from pathlib import Path
import numpy as np
from scipy.signal import lfilter

COEFFICIENTS=np.array(json.loads(Path(__file__).with_name('conversion.json').read_text())['coefficients'])
DELAY_BUS=(len(COEFFICIENTS)-1)//2
UP_COEFFICIENTS=6*COEFFICIENTS

class Convert:
    def __init__(self):self.state=np.zeros(len(COEFFICIENTS)-1);self.offset=0
    def _filter(self,taps,samples):
        x=np.asarray(samples)
        if (x.ndim != 1 or x.dtype != np.dtype('float64') or
                not isinstance(self.state,np.ndarray) or
                self.state.shape != (len(taps)-1,) or self.state.dtype != x.dtype):
            out,self.state=lfilter(taps,[1.],samples,zi=self.state)
            return out
        # Match the pinned SciPy FIR convolution and overlap addition exactly,
        # including its partition boundaries and empty-input exception.
        out=np.convolve(taps,x)
        out[:len(self.state)]+=self.state
        self.state=out[len(x):]
        return out[:len(x)]
    def up(self,native):
        x=np.zeros(6*len(native));x[::6]=native
        return self._filter(UP_COEFFICIENTS,x)
    def down(self,bus):
        out=self._filter(COEFFICIENTS,bus)
        y=out[(-self.offset)%6::6];self.offset=(self.offset+len(bus))%6
        return y

def pcm16(x):
    x=np.asarray(x,dtype=float)
    if not np.isfinite(x).all():raise ValueError('nonfinite PCM')
    y=np.rint(x*32768)
    return np.clip(y,-32768,32767).astype('<i2'),int(np.count_nonzero((y < -32768)|(y > 32767)))
