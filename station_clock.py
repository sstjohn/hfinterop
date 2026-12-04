# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Station-identity clocks and causal antialiased fractional resampling.

The bus clock remains 48 kHz. Clock laws integrate frequency, not a relative
ppm approximation. The fixed 66-bus-sample latency at each boundary leaves
room for a 129-point symmetric kernel across the entire permitted rate range.
"""
from dataclasses import asdict, dataclass
import math
import numpy as np
if __package__:
    from .channel_rng import key_for, philox, MASK, canonical
    from .channel_filters import RATE
else:
    from channel_rng import key_for, philox, MASK, canonical
    from channel_filters import RATE

RESAMPLER_DELAY = 66


@dataclass(frozen=True)
class ClockSpec:
    mean_ppm: float = 0.
    drift_ppm: float = 0.
    knot_interval_seconds: float = 60.
    initial_phase_seconds: float = 0.

    def validate(self):
        canonical(asdict(self))
        if (self.knot_interval_seconds!=60 or not 0<=self.initial_phase_seconds<60 or
            self.drift_ppm<0 or abs(self.mean_ppm)+self.drift_ppm>200 or 2*self.drift_ppm/60>1):
            raise ValueError('station clock requires 60 s knots, <=200 ppm and <=1 ppm/s slope')

    @property
    def enabled(self):
        return bool(self.mean_ppm or self.drift_ppm)


class ClockLaw:
    def __init__(self, spec, channel, station):
        spec.validate()
        if station not in ('A','B'):raise ValueError('fixed station identity required')
        self.spec,self.station=spec,station
        self.key=key_for(root_seed_hex=channel.root_seed_hex,realization_group=channel.realization_group,
                         replicate=channel.replicate,direction=station,component='station-drift',quadrature='uniform')
        # Indexed knots never depend on the requested horizon.
        n=math.ceil(channel.horizon_samples/RATE/60)+3
        if n>100000:raise ValueError('clock horizon exceeds bounded knot inventory')
        words=np.frombuffer(bytes.fromhex(self.key),dtype='<u4').astype(np.uint64)
        index=np.arange(n,dtype=np.uint64)
        counter=np.stack((index&MASK,index>>np.uint64(32),np.full(n,words[2]),np.full(n,words[3])),axis=-1)
        uniform=(philox(counter,words[:2])[:,0].astype(float)+.5)/4294967296.
        self.knots=spec.mean_ppm+spec.drift_ppm*(2*uniform-1)
        self.rates=RATE*(1+self.knots*1e-6)
        self.slopes=np.diff(self.rates)/60
        self.integrals=np.r_[0,np.cumsum(30*(self.rates[:-1]+self.rates[1:]))]
        phase=spec.initial_phase_seconds
        self.origin=self.rates[0]*phase+.5*self.slopes[0]*phase**2

    def ppm(self, t):
        u=np.asarray(t,dtype=float)+self.spec.initial_phase_seconds
        i=np.floor(u/60).astype(int);q=u-60*i
        if np.any(i<0) or np.any(i>=len(self.knots)-1):raise ValueError('clock time outside horizon')
        return self.knots[i]+(self.knots[i+1]-self.knots[i])*q/60

    def count(self, t):
        t=np.asarray(t,dtype=float)
        if not self.spec.drift_ppm:
            return t*RATE*(1+self.spec.mean_ppm*1e-6)
        u=t+self.spec.initial_phase_seconds
        i=np.floor(np.maximum(u,0)/60).astype(int);q=u-i*60
        if np.any(i>=len(self.slopes)):raise ValueError('clock time outside horizon')
        # Negative time is only a source coordinate for silence. Extend the
        # initial slope to keep the boundary kernel deterministic.
        return self.integrals[i]+self.rates[i]*q+.5*self.slopes[i]*q*q-self.origin

    def time(self, samples):
        samples=np.asarray(samples,dtype=float)
        if not self.spec.drift_ppm:return samples/(RATE*(1+self.spec.mean_ppm*1e-6))
        target=samples+self.origin
        i=np.clip(np.searchsorted(self.integrals,target,side='right')-1,0,len(self.slopes)-1)
        area=target-self.integrals[i]
        q=2*area/(self.rates[i]+np.sqrt(self.rates[i]**2+2*self.slopes[i]*area))
        return i*60+q-self.spec.initial_phase_seconds

    def samples(self, t):
        return math.floor(float(np.nextafter(self.count(t), np.inf)))

    def receipt(self):
        return dict(identity='station-clock/1',station=self.station,law=asdict(self.spec),key=self.key,
                    drift_distribution='indexed-Philox-uniform/1',origin_samples=0,
                    rate_bound_ppm=200,slope_bound_ppm_per_s=1,
                    count_policy='floor-integrated-clock/1')


class FractionalResampler:
    """Windowed-sinc interpolation with fixed antialias guard and bounded history."""
    radius=64
    cutoff=.45/1.001

    def __init__(self):
        self.history=np.empty(0)
        self.start=self.received=0
        self.last_position=None

    def process(self, samples, positions):
        x=np.asarray(samples,dtype=float);p=np.asarray(positions,dtype=float)
        if x.ndim!=1 or p.ndim!=1 or not np.isfinite(x).all() or not np.isfinite(p).all():
            raise ValueError('finite mono resampler input required')
        if len(p) and (np.any(np.diff(p)<=0) or self.last_position is not None and p[0]<=self.last_position):
            raise ValueError('resampler coordinates must advance monotonically')
        self.history=np.r_[self.history,x];self.received+=len(x)
        out=[]
        for begin in range(0,len(p),1024):
            q=p[begin:begin+1024]
            indices=np.floor(q).astype(np.int64)[:,None]+np.arange(-self.radius,self.radius+1)
            distance=q[:,None]-indices
            window=np.i0(8.6*np.sqrt(np.maximum(0,1-(distance/self.radius)**2)))/np.i0(8.6)
            weights=2*self.cutoff*np.sinc(2*self.cutoff*distance)*window*(abs(distance)<=self.radius)
            weights/=weights.sum(axis=1)[:,None]
            needed=(indices>=0)&(abs(distance)<=self.radius)&(q[:,None]>=0)
            if np.any(needed&((indices<self.start)|(indices>=self.received))):
                raise ValueError('resampler source history unavailable; clock-boundary count mismatch')
            values=np.zeros(indices.shape)
            valid=needed&(indices>=self.start)&(indices<self.received)
            values[valid]=self.history[(indices[valid]-self.start)]
            out.append(np.sum(values*weights,axis=1))
        if len(p):
            self.last_position=float(p[-1])
            keep=max(self.start,min(self.received,math.floor(p[-1])-self.radius))
            self.history=self.history[keep-self.start:].copy();self.start=keep
        return np.concatenate(out) if out else np.empty(0)

    def checkpoint(self):
        return dict(history=self.history.tolist(),start=self.start,received=self.received,last_position=self.last_position)

    def restore(self, state):
        self.history=np.asarray(state['history']);self.start=state['start'];self.received=state['received'];self.last_position=state['last_position']

    @classmethod
    def receipt(cls):
        return dict(identity='kaiser-sinc129-clock/1',radius=cls.radius,cutoff_cycles_per_sample=cls.cutoff,
                    kaiser_beta=8.6,processing_bus_samples=RESAMPLER_DELAY,antialias_policy='fixed-200ppm-guard/1')
