# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Pinned causal 8/48 kHz conversion, 80/480 sample quantum, unity gain."""
import json
from pathlib import Path
import numpy as np
from scipy.signal import lfilter

COEFFICIENTS=np.array(json.loads(Path(__file__).with_name('conversion.json').read_text())['coefficients'])
DELAY_BUS=(len(COEFFICIENTS)-1)//2

class Convert:
    def __init__(self):self.state=np.zeros(len(COEFFICIENTS)-1);self.offset=0
    def up(self,native):
        x=np.zeros(6*len(native));x[::6]=native
        out,self.state=lfilter(6*COEFFICIENTS,[1.],x,zi=self.state)
        return out
    def down(self,bus):
        out,self.state=lfilter(COEFFICIENTS,[1.],bus,zi=self.state)
        y=out[(-self.offset)%6::6];self.offset=(self.offset+len(bus))%6
        return y

def pcm16(x):
    x=np.asarray(x,dtype=float)
    if not np.isfinite(x).all():raise ValueError('nonfinite PCM')
    y=np.rint(x*32768)
    return np.clip(y,-32768,32767).astype('<i2'),int(np.count_nonzero((y < -32768)|(y > 32767)))
