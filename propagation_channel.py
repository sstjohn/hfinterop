# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Streaming physical paths, independent echo and versioned replay."""
from dataclasses import asdict
import hashlib
import math
import numpy as np
if __package__:
    from .interop_channel import Channel, Tap, PRESETS
    from .channel_filters import Delay, RATE
    from .channel_rng import canonical
    from .propagation import ChannelSpec2, resolve_path
    from .station_clock import ClockSpec, ClockLaw, FractionalResampler, RESAMPLER_DELAY
else:
    from interop_channel import Channel, Tap, PRESETS
    from channel_filters import Delay, RATE
    from channel_rng import canonical
    from propagation import ChannelSpec2, resolve_path
    from station_clock import ClockSpec, ClockLaw, FractionalResampler, RESAMPLER_DELAY


class PropagationChannel(Channel):
    def __new__(cls, spec):
        return object.__new__(cls)

    def __init__(self, spec):
        spec.validate()
        super().__init__(spec.legacy())
        self.spec=spec
        self.path=resolve_path(spec)
        self.physical=Delay(self.path['delay_samples'],complex)
        echo=self.path['echo']
        self.echo_delay=Delay(echo['excess_samples'],complex) if echo['enabled'] else None
        self.echo_tap=Tap(spec, 'echo', spread=spec.echo_spread_hz, component='long-echo') if echo['enabled'] and spec.echo_spread_hz else None

        self.clock_a=ClockLaw(ClockSpec(**spec.clock_a),spec,'A')
        self.clock_b=ClockLaw(ClockSpec(**spec.clock_b),spec,'B')
        self.tx_clock,self.rx_clock=(self.clock_a,self.clock_b) if spec.direction=='A->B' else (self.clock_b,self.clock_a)
        self.clock_enabled=self.clock_a.spec.enabled or self.clock_b.spec.enabled
        self.tx_resampler=FractionalResampler() if self.clock_enabled else None
        self.rx_resampler=FractionalResampler() if self.clock_enabled else None

    def input_count(self, bus_count):
        return self.tx_clock.samples((self.at+bus_count)/RATE)-self.tx_clock.samples(self.at/RATE)

    def process(self, samples, *, bus_count=None):
        if not self.clock_enabled:
            if bus_count is not None and bus_count!=len(samples):raise ValueError('bus count mismatch')
            return self._process_bus(samples)
        if bus_count is None:raise ValueError('station clock processing requires explicit bus_count')
        if type(bus_count) is not int or bus_count<0 or self.at+bus_count>self.spec.horizon_samples:
            raise ValueError('invalid bus count')
        if len(samples)!=self.input_count(bus_count):raise ValueError('station clock TX count mismatch')
        self.stats['tx'].add(np.asarray(samples,dtype=float))
        begin=self.at
        positions=self.tx_clock.count((np.arange(begin,begin+bus_count)-RESAMPLER_DELAY)/RATE)
        bus=self.tx_resampler.process(samples,positions)
        output=self._process_bus(bus)
        indices=np.arange(self.rx_clock.samples(begin/RATE),self.rx_clock.samples(self.at/RATE))
        positions=self.rx_clock.time(indices)*RATE-RESAMPLER_DELAY
        rx=self.rx_resampler.process(output,positions)
        # RX samples are local-clock samples, distinct from the bus output.
        self.stats['rx'].add(rx)
        return rx

    def _process_bus(self, samples):
        x=np.asarray(samples,dtype=float)
        if x.ndim!=1 or self.at+len(x)>self.spec.horizon_samples:
            raise ValueError('channel needs mono samples within the declared horizon')
        if not len(x):return x.copy()
        if not np.isfinite(x).all():raise ValueError('nonfinite TX invalidates channel')
        if not self.clock_enabled:self.stats['tx'].add(x)
        z=self.physical.process(self.padding.process(self.fir.process(x)))
        original=z
        if self.taps:
            z=(self.taps[0].samples(self.at,len(x))*z+self.taps[1].samples(self.at,len(x))*self.excess.process(z))/np.sqrt(2)
        t=np.arange(self.at,self.at+len(x),dtype=float)/RATE
        if self.echo_delay is not None:
            g=self.echo_tap.samples(self.at,len(x)) if self.echo_tap else 1.
            e=self.echo_delay.process(original)*g*np.exp(1j*(self.spec.echo_phase_rad+2*np.pi*self.spec.echo_centroid_hz*t))
            z=math.sqrt(self.path['main_mean_power'])*z+math.sqrt(self.path['echo']['mean_power'])*e
        phase=self.spec.phase0_rad+2*np.pi*(self.spec.offset_hz*t+.5*self.spec.drift_hz_per_s*t*t)
        s=np.real(z*np.exp(1j*phase))
        for start,end in self.spec.blackouts:
            lo,hi=max(start-self.at,0),min(end-self.at,len(x))
            if hi>lo:
                self.blackout_signal_samples+=int(np.count_nonzero(abs(s[lo:hi])>1e-10))
                s[lo:hi]=0
        n=self.noise.samples(self.at,len(x))*math.sqrt(self.noise_variance) if self.spec.noise_enabled else np.zeros(len(x))
        out=(s+n)*self.spec.receive_gain
        self.last_signal,self.last_noise=s*self.spec.receive_gain,n*self.spec.receive_gain
        for name,value in (('signal',s),('noise',n)):self.stats[name].add(value)
        self.stats['output'].add(out, duplicate=None if self.clock_enabled else self.stats['rx'])
        self.at+=len(x)
        return out

    def receipt(self):
        receipt=super().receipt()
        receipt.update(schema=self.spec.schema,implementation='hfinterop-channel/2',propagation=dict(self.path,
            latency=dict(policy='impulse-peak-not-causal-onset/2',physical_samples=self.path['delay_samples'],
                         baseline_processing_samples=2400,resampler_samples=2*RESAMPLER_DELAY if self.clock_enabled else 0,receiver_extra_samples=0,
                         adapter_samples=None,adapter_unavailable_reason='adapter latency is supplied by the session',
                         channel_total_samples=2400+self.path['delay_samples']+(2*RESAMPLER_DELAY if self.clock_enabled else 0))))
        receipt['station_clocks']={s:law.receipt() for s,law in (('A',self.clock_a),('B',self.clock_b))}
        receipt['resampler']=dict(enabled=self.clock_enabled,filter=FractionalResampler.receipt(),
                                  tx_state=self.tx_resampler.checkpoint() if self.clock_enabled else None,
                                  rx_state=self.rx_resampler.checkpoint() if self.clock_enabled else None)
        receipt['keys']['echo']=self.echo_tap.keys if self.echo_tap else None
        if receipt['expanded_preset']:
            receipt['expanded_preset']['mean_tap_powers']=[self.path['main_mean_power']/2]*2
        receipt['randomness_used'] |= self.echo_tap is not None or any(
            law.spec.drift_ppm > 0 for law in (self.clock_a, self.clock_b))
        return receipt

    def checkpoint(self):
        state=super().checkpoint()['state']
        encode=lambda x:dict(real=x.real.tolist(),imag=x.imag.tolist())
        state.update(schema='hfinterop.channel-checkpoint/2',physical=encode(self.physical.history),
                     echo_delay=encode(self.echo_delay.history) if self.echo_delay else None,
                     tx_resampler=self.tx_resampler.checkpoint() if self.clock_enabled else None,
                     rx_resampler=self.rx_resampler.checkpoint() if self.clock_enabled else None)
        return dict(state=state,sha256=hashlib.sha256(canonical(state)).hexdigest())

    @classmethod
    def restore(cls, checkpoint):
        state=checkpoint['state']
        if state['schema']!='hfinterop.channel-checkpoint/2' or hashlib.sha256(canonical(state)).hexdigest()!=checkpoint['sha256']:
            raise ValueError('checkpoint identity mismatch')
        obj=cls(ChannelSpec2(**state['spec']))
        decode=lambda x:np.array(x['real'])+1j*np.array(x['imag'])
        obj.at=state['at'];obj.padding.history=decode(state['padding'])
        obj.physical.history=decode(state['physical'])
        if obj.excess:obj.excess.history=decode(state['excess'])
        if obj.echo_delay:obj.echo_delay.history=decode(state['echo_delay'])
        for k,v in state['fir'].items():setattr(obj.fir,k,decode(v) if isinstance(v,dict) else np.array(v))
        for k,v in state['stats'].items():vars(obj.stats[k]).update(v)
        obj.blackout_signal_samples=state['blackout_signal_samples']
        if obj.clock_enabled:
            obj.tx_resampler.restore(state['tx_resampler']);obj.rx_resampler.restore(state['rx_resampler'])
        return obj
