# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Immutable channel/2 geometry and station controls; channel/1 stays literal."""
from dataclasses import dataclass, fields, field
from decimal import Context, Decimal
import math
if __package__:
    from .interop_channel import ChannelSpec
    from .channel_filters import RATE
else:
    from interop_channel import ChannelSpec
    from channel_filters import RATE

SCHEMA2 = 'hfinterop.channel/2'
PATHS = ('no-propagation/1','short-path/1','long-path/1','short+long/1')
EARTH_RADIUS_KM = 6371.
LIGHT_KM_PER_S = 299792.458


@dataclass(frozen=True)
class ChannelSpec2(ChannelSpec):
    schema: str = SCHEMA2
    path_profile: str = 'no-propagation/1'
    distance_km: float | None = None
    delay_seconds: float | None = None
    echo_excess_seconds: float | None = None
    echo_db: float = -10.
    echo_centroid_hz: float = .5
    echo_spread_hz: float = .5
    echo_phase_rad: float = 0.
    clock_a: dict = field(default_factory=dict)
    clock_b: dict = field(default_factory=dict)

    def legacy(self):
        return ChannelSpec(**{f.name: ('hfinterop.channel/1' if f.name=='schema' else getattr(self,f.name))
                              for f in fields(ChannelSpec)})

    def validate(self):
        if self.schema != SCHEMA2:
            raise ValueError('unsupported propagation schema')
        self.legacy().validate()
        resolve_path(self)
        if __package__:
            from .station_clock import ClockSpec
        else:
            from station_clock import ClockSpec
        ClockSpec(**self.clock_a).validate()
        ClockSpec(**self.clock_b).validate()
        if self.model == 'identity/1':
            raise ValueError('channel/2 requires filtered controls, never literal identity/1')


def power_ratio(db):
    """10**(db/10) correctly rounded: plans record it, and libm pow differs by platform."""
    return float(Context(prec=40).power(10, Decimal(db/10)))


def resolve_path(spec):
    if spec.path_profile not in PATHS:
        raise ValueError('unknown immutable path profile')
    d=spec.distance_km
    if d is not None and (not math.isfinite(d) or not 0 <= d <= math.pi*EARTH_RADIUS_KM):
        raise ValueError('distance must be the minor great-circle distance')
    requested=spec.delay_seconds
    if requested is not None and (not math.isfinite(requested) or not 0 <= requested <= 10):
        raise ValueError('physical delay outside bounded 0..10 seconds')
    if spec.path_profile=='no-propagation/1':
        if requested not in (None,0) or d is not None or spec.echo_excess_seconds is not None:
            raise ValueError('no-propagation has no distance, delay or echo')
        requested=0.
    elif requested is None:
        if d is None:raise ValueError('path requires distance or explicit delay override')
        requested=(2*math.pi*EARTH_RADIUS_KM-d if spec.path_profile=='long-path/1' else d)/LIGHT_KM_PER_S
    echo=spec.path_profile=='short+long/1'
    excess=spec.echo_excess_seconds
    if echo:
        if excess is None:
            if d is None:raise ValueError('echo requires geometry or labelled synthetic excess override')
            excess=(2*math.pi*EARTH_RADIUS_KM-2*d)/LIGHT_KM_PER_S
        if not math.isfinite(excess) or not .06 <= excess <= .13:
            raise ValueError('short+long excess must be 60..130 ms')
    elif excess is not None:
        raise ValueError('echo excess requires short+long/1')
    if not all(math.isfinite(v) for v in (spec.echo_db,spec.echo_centroid_hz,spec.echo_spread_hz,spec.echo_phase_rad)):
        raise ValueError('nonfinite echo controls')
    if not -60 <= spec.echo_db <= 20 or not 0 <= spec.echo_spread_hz <= 10 or abs(spec.echo_centroid_hz)>50:
        raise ValueError('echo power, centroid or spread outside bench bounds')
    if echo and (spec.signal_band_hz[0]+spec.echo_centroid_hz < 60 or spec.signal_band_hz[1]+spec.echo_centroid_hz >3150):
        raise ValueError('echo centroid leaves validated passband')
    n=round(requested*RATE)
    r=power_ratio(spec.echo_db) if echo else 0.
    return dict(profile=spec.path_profile,distance_input_km=d,earth_radius_km=EARTH_RADIUS_KM,
                speed_km_per_s=LIGHT_KM_PER_S,geometry_policy='spherical-minor-great-circle/1',
                delay_source='explicit-override' if spec.delay_seconds is not None else 'geometry' if d is not None else 'disabled',
                requested_delay_seconds=requested,delay_samples=n,realized_delay_seconds=n/RATE,
                quantization='nearest-bus-sample-ties-to-even/1',
                echo=dict(enabled=echo,excess_source='synthetic-override' if spec.echo_excess_seconds is not None else 'geometry' if echo else 'disabled',
                          requested_excess_seconds=excess if echo else 0.,excess_samples=round(excess*RATE) if echo else 0,
                          realized_excess_seconds=round(excess*RATE)/RATE if echo else 0.,
                          echo_main_ratio=r,echo_db=spec.echo_db if echo else None,
                          centroid_hz=spec.echo_centroid_hz if echo else 0.,spread_2sigma_hz=spec.echo_spread_hz if echo else 0.,
                          phase0_rad=spec.echo_phase_rad if echo else 0.,mean_power=r/(1+r)),
                main_mean_power=1/(1+r),normalization='sum-of-tap-mean-powers-unity/1')


def clock_settings(spec):
    if __package__:
        from .station_clock import ClockSpec
    else:
        from station_clock import ClockSpec
    return ClockSpec(**spec.clock_a),ClockSpec(**spec.clock_b)


def conditions(forward, reverse=None, endpoints=()):
    """Expanded conditions exist before launch, even for unavailable adapters."""
    from dataclasses import replace
    if __package__:
        from .station_clock import ClockLaw, FractionalResampler
        from .channel_filters import filter_receipt
        from .interop_channel import PRESETS
    else:
        from station_clock import ClockLaw, FractionalResampler
        from channel_filters import filter_receipt
        from interop_channel import PRESETS
    reverse=reverse or replace(forward,direction='B->A',offset_hz=-forward.offset_hz,
                               drift_hz_per_s=-forward.drift_hz_per_s,phase0_rad=-forward.phase0_rad)
    if forward.schema!=SCHEMA2 or reverse.schema!=SCHEMA2:
        raise ValueError('both directions require channel/2')
    for spec in (forward,reverse):spec.validate()
    if clock_settings(forward)!=clock_settings(reverse) or (forward.root_seed_hex,forward.realization_group,forward.replicate)!=(reverse.root_seed_hex,reverse.realization_group,reverse.replicate):
        raise ValueError('directions must share station clocks and seeds')
    result={}
    for direction,spec in [('A->B',forward),('B->A',reverse)]:
        path=resolve_path(spec);clocks=clock_settings(spec);enabled=any(c.enabled for c in clocks)
        extra=132 if enabled else 0
        adapters=[e.get('adapter_delay_samples') for e in endpoints]
        adapter=sum(adapters) if len(adapters)==2 and all(type(x) is int and x>=0 for x in adapters) else None
        relative=[0,PRESETS[spec.model]['delay_samples']] if spec.model in PRESETS else [0]
        result[direction]=dict(schema=SCHEMA2,path=path,
            main_taps=dict(relative_delay_samples=relative,mean_powers=[path['main_mean_power']/len(relative)]*len(relative),
                           spread_2sigma_hz=PRESETS[spec.model]['spread_hz'] if spec.model in PRESETS else 0.,centroid_hz=0.),
            station_clocks={side:ClockLaw(clock,spec,side).receipt() for side,clock in zip(('A','B'),clocks)},
            resampler=dict(enabled=enabled,identity=FractionalResampler.receipt()),filter=filter_receipt(),
            receiver_bandpass=dict(configurable=False,identity='existing-analytic-filter/1'),agc=dict(enabled=False),
            fixed_receive_gain=spec.receive_gain,snr_reference_point='unit-sum-tap-mean-power-before-fixed-gain/2',
            latency=dict(policy='impulse-peak-not-causal-onset/2',physical_samples=path['delay_samples'],
                         baseline_processing_samples=2400,resampler_samples=extra,receiver_extra_samples=0,
                         adapter_samples=adapter,adapter_unavailable_reason='adapter delay not measured' if adapter is None else None,
                         channel_total_samples=2400+extra+path['delay_samples'],
                         total_including_adapter_samples=2400+extra+path['delay_samples']+adapter if adapter is not None else None,
                         measured_peak_samples=None,measured_peak_unavailable_reason='session has no calibrated sounding observation'))
    return result


def checked_conditions(cell):
    """Reject missing or inconsistent expanded /2 fields, including unrun rows."""
    if __package__:
        from .interop_channel import OPTIONAL, spec_dict, spec_from_dict
    else:
        from interop_channel import OPTIONAL, spec_dict, spec_from_dict
    required=set(spec_dict(ChannelSpec2()))
    complete=lambda c:required<=set(c)<=required|OPTIONAL.keys()
    if not complete(cell['channel']) or cell['reverse_channel'] is not None and not complete(cell['reverse_channel']):
        raise ValueError('missing propagation channel fields')
    actual=cell['resolved'].get('propagation_conditions')
    expected=conditions(spec_from_dict(cell['channel']),spec_from_dict(cell['reverse_channel']) if cell['reverse_channel'] else None,cell['resolved']['endpoints'])
    if actual!=expected:raise ValueError('missing or inconsistent propagation conditions')
    return actual


def comparison_fields(cell):
    import copy
    values=copy.deepcopy(checked_conditions(cell))
    # Realization keys remain in each result and are paired separately; they
    # must not split one physical condition into one group per replicate.
    for direction in values.values():
        for clock in direction['station_clocks'].values():clock.pop('key')
    return values
