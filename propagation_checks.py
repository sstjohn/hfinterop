# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Independent synthetic propagation/clock contract checks."""
from dataclasses import asdict, replace
import json
import math
import numpy as np
import pytest
from interop_channel import Channel, ChannelSpec, Duplex, PRESETS, spec_from_dict
from propagation import ChannelSpec2, resolve_path

ROOT = '00000000000000000000000020261203'


def spec(**kw):
    return ChannelSpec2(root_seed_hex=ROOT, realization_group='propagation-tests/1', noise_enabled=False, **kw)


def render(c, x, block=480):
    return np.concatenate([c.process(x[i:i+block]) for i in range(0,len(x),block)])


def test_peer_free_geometry_quantization_and_refusals():
    for profile, distance in [('short-path/1',1000),('long-path/1',15000)]:
        p=resolve_path(spec(path_profile=profile,distance_km=distance))
        expected=(distance if profile=='short-path/1' else 2*math.pi*6371-distance)/299792.458
        assert p['requested_delay_seconds']==expected
        assert p['delay_samples']==round(expected*48000)
    for samples in (160.5,161.5):
        assert resolve_path(spec(path_profile='short-path/1',delay_seconds=samples/48000))['delay_samples']==round(samples)
    for kw in [dict(path_profile='short+long/1',distance_km=19000),dict(delay_seconds=-1),
               dict(model='identity/1',path_profile='long-path/1',distance_km=1000),
               dict(path_profile='long-path/1'),dict(distance_km=22000)]:
        with pytest.raises(ValueError):spec(**kw).validate()


@pytest.mark.parametrize('delay',[0,160,3840,6240])
def test_peer_free_delay_is_added_to_baseline(delay):
    x=np.r_[.1,np.zeros(18000)]
    c=Channel(spec(path_profile='short-path/1',delay_seconds=delay/48000))
    y=render(c,x)
    assert np.argmax(abs(y))==2400+delay
    assert c.receipt()['propagation']['latency']['physical_samples']==delay


@pytest.mark.parametrize('model',['awgn/1',*PRESETS])
def test_peer_free_zero_compatibility_and_echo_replay(model):
    x=.02*np.sin(np.arange(24001)*.1)
    old=Channel(ChannelSpec(model=model,root_seed_hex=ROOT,realization_group='propagation-tests/1',noise_enabled=False))
    assert np.array_equal(render(old,x),render(Channel(spec(model=model)),x))
    s=spec(model=model,path_profile='short+long/1',delay_seconds=.003,echo_excess_seconds=.1)
    c=Channel(s); expected=render(c,x)
    other=Channel(s); parts=[other.process(x[:413])]
    restored=Channel.restore(json.loads(json.dumps(other.checkpoint())))
    parts.append(render(restored,x[413:],137))
    assert np.array_equal(expected,np.concatenate(parts))
    assert np.array_equal(expected,render(Channel(replace(s,horizon_samples=48000*1000)),x,111))
    assert spec_from_dict(asdict(s))==s


def test_peer_free_asymmetric_duplex_delay():
    d=Duplex(spec(path_profile='short-path/1',delay_seconds=.01),spec(path_profile='long-path/1',delay_seconds=.08),staged=True)
    out=[[],[]]
    for i in range(30):
        x=np.r_[.1,np.zeros(479)] if i==0 else np.zeros(480)
        a,b=d.advance(x,x)
        out[0].extend(a);out[1].extend(b)
    assert np.argmax(np.abs(out[0]))==2400+3840
    assert np.argmax(np.abs(out[1]))==2400+480



@pytest.mark.parametrize('mean,amplitude,phase',[(20,0,0),(-20,0,0),(0,25,17),(10,20,0)])
def test_peer_free_station_integral_and_inverse(mean,amplitude,phase):
    from station_clock import ClockLaw, ClockSpec
    law=ClockLaw(ClockSpec(mean_ppm=mean,drift_ppm=amplitude,initial_phase_seconds=phase),spec(), 'A')
    times=np.r_[0,np.arange(30,601,30)]
    # Integrate the explicit piecewise linear frequency law independently.
    for t in times:
        edges=np.r_[0,np.arange(60-phase,t,60),t]
        edges=np.unique(edges[(edges>=0)&(edges<=t)])
        expected=48000*np.trapezoid(1+law.ppm(edges)*1e-6,edges)
        assert abs(law.count(t)-expected)<1e-6
        assert abs(law.time(law.count(t))-t)<1e-10
    if mean==20 and not amplitude:assert round(law.count(600))-600*48000==576
    assert abs(law.count(0))==0


@pytest.mark.parametrize('a,b',[(20,0),(-20,0),(20,20),(20,-15)])
def test_peer_free_pcm_clock_mapping_and_chunk_resume(a,b):
    from station_clock import ClockSpec
    s=spec(path_profile='short-path/1',delay_seconds=.071,clock_a=asdict(ClockSpec(mean_ppm=a)),clock_b=asdict(ClockSpec(mean_ppm=b)))
    c=Channel(s)
    out=[]
    for start in range(0,48000*2,480):
        count=c.input_count(480)
        ix=np.arange(c.tx_clock.samples(start/48000),c.tx_clock.samples((start+480)/48000))
        assert len(ix)==count
        x=.05*np.exp(-.5*((ix-24000)/35)**2)*np.cos(2*np.pi*1300*ix/48000)
        out.append(c.process(x,bus_count=480))
        if start==24000:c=Channel.restore(json.loads(json.dumps(c.checkpoint())))
    y=np.concatenate(out)
    # Constant-clock envelope center, including separately declared bus processing latency.
    tx_time=24000/(48000*(1+a*1e-6))
    expected=(tx_time+.071+(2400+132)/48000)*48000*(1+b*1e-6)
    from scipy.signal import hilbert
    assert abs(np.argmax(abs(hilbert(y)))-expected)<=1
    assert len(y)==math.floor(2*48000*(1+b*1e-6))


def test_peer_free_station_identity_shared_and_adapter_mapping():
    from station_clock import ClockSpec
    clocks=dict(clock_a=asdict(ClockSpec(mean_ppm=20,drift_ppm=5)),clock_b=asdict(ClockSpec(mean_ppm=-10)))
    pair=Duplex(spec(**clocks),staged=True)
    assert pair.ab.tx_clock.key==pair.ba.rx_clock.key
    assert pair.ab.rx_clock.key==pair.ba.tx_clock.key
    with pytest.raises(ValueError,match='station clock'):
        Duplex(spec(**clocks),spec(clock_a=asdict(ClockSpec(mean_ppm=21))),staged=True)


def test_peer_free_clock_stream_replay_and_alias_rejection():
    from station_clock import ClockSpec, FractionalResampler
    s=spec(clock_a=asdict(ClockSpec(mean_ppm=-75,drift_ppm=10)),clock_b=asdict(ClockSpec(mean_ppm=50)))
    def run(s, blocks, resume=False):
        c=Channel(s);out=[];at=0;i=0
        while at<48000:
            n=min(blocks[i%len(blocks)],48000-at)
            first=c.tx_clock.samples(at/48000)
            x=.03*np.cos(2*np.pi*1500*np.arange(first,first+c.input_count(n))/48000)
            out.append(c.process(x,bus_count=n));at+=n;i+=1
            if resume and i==7:c=Channel.restore(json.loads(json.dumps(c.checkpoint())))
        return np.concatenate(out)
    expected=run(s,[480])
    assert np.array_equal(expected,run(s,[1,137,480,73],True))
    assert np.array_equal(expected,run(replace(s,horizon_samples=48000*1000),[199]))
    n=np.arange(48000)
    x=np.cos(2*np.pi*.499*n)
    y=FractionalResampler().process(x,np.arange(66,47900)-66+.3)
    assert np.sqrt(np.mean(y[1000:]**2))<1e-4


def test_peer_free_clock_bounds():
    from station_clock import ClockSpec
    for kw in (dict(mean_ppm=201),dict(drift_ppm=31),dict(drift_ppm=-1),dict(knot_interval_seconds=30),dict(initial_phase_seconds=60)):
        with pytest.raises(ValueError):ClockSpec(**kw).validate()


@pytest.mark.parametrize('gate',['delays','sounding','coherent','clocks','clock_knot_markers','replay','echo_statistics','drift_statistics'])
def test_peer_free_propagation_validation(gate):
    import propagation_validation as validation
    result=getattr(validation,'validate_'+gate)()
    from channel_rng import canonical
    canonical(result)
    assert result['passed'],result


@pytest.mark.parametrize('mutation',['delay','echo_power','common_gain','ppm_reverse','ppm_omit','common_ppm_omit'])
def test_peer_free_propagation_mutations_fail(monkeypatch,mutation):
    from propagation_channel import PropagationChannel
    from station_clock import ClockLaw
    import propagation_validation as validation
    if mutation in ('delay','echo_power'):
        original=PropagationChannel.__init__
        def init(self,s):
            original(self,s)
            if mutation=='delay':self.physical.history=np.r_[self.physical.history,np.zeros(2,complex)]
            elif self.echo_delay:self.path['echo']['mean_power']*=10**.3
        monkeypatch.setattr(PropagationChannel,'__init__',init)
        result=validation.validate_delays() if mutation=='delay' else validation.validate_sounding()
    elif mutation=='common_gain':
        original=PropagationChannel._process_bus
        monkeypatch.setattr(PropagationChannel,'_process_bus',lambda self,x:original(self,x)*10**.15)
        result=validation.validate_sounding()
    else:
        original=ClockLaw.count
        def count(self,t):
            if mutation=='ppm_reverse':return 2*np.asarray(t)*48000-original(self,t)
            if mutation=='common_ppm_omit' and self.spec.mean_ppm!=20:return original(self,t)
            return np.asarray(t)*48000
        monkeypatch.setattr(ClockLaw,'count',count)
        result=validation.validate_clocks()
    assert not result['passed'],mutation


def test_peer_free_sounding_rejects_unidentifiable_tones():
    from propagation_validation import design_matrix
    # A steady pair of tones has identical phase at all specified echo delays.
    n=np.arange(48000)
    x=.03*(np.cos(2*np.pi*1000*n/48000)+np.cos(2*np.pi*2000*n/48000))
    # Exclude onset/tail information: duplicated columns must be rejected.
    from propagation_validation import require_identifiable
    z=np.column_stack((x,np.sin(2*np.pi*1000*n/48000),x,np.sin(2*np.pi*1000*n/48000)))
    with pytest.raises(ValueError,match='unidentifiable'):require_identifiable(z)




def test_peer_free_v2_plan_results_and_missing_comparison(tmp_path):
    from sweep_checks import plan
    from interop_sweep import expand,RunStore
    from sweep_runner import base_row
    from interop_metrics import comparison_conditions
    condition=dict(schema='hfinterop.channel/2',model='awgn/1',noise_enabled=False,path_profile='long-path/1',distance_km=15000)
    p=expand(plan(schema='hfinterop.sweep/2',channel={'conditions':[condition]}))
    assert p['schema']=='hfinterop.expanded-sweep/2'
    c=p['cells'][0];r=base_row(c,'validation-test')
    assert r['schema']=='hfinterop.observation/2'
    assert r['propagation_conditions']['A->B']['path']['delay_samples']==round((2*math.pi*6371-15000)/299792.458*48000)
    assert r['propagation_conditions']['B->A']['station_clocks']['A']['law']['mean_ppm']==0
    row=RunStore(tmp_path/'unrun',p).row(c)
    assert row['propagation_conditions']==r['propagation_conditions']
    assert row['simulator_validation_sha256'] is None
    assert row['simulator_validation_unavailable_reason']
    comparison_conditions(r)
    del c['resolved']['propagation_conditions']
    with pytest.raises(ValueError,match='propagation'):comparison_conditions(r)
    with pytest.raises(ValueError,match='/2'):expand(plan(channel={'conditions':[condition]}))


def test_peer_free_ppm_adapter_unavailable():
    from sweep_checks import plan
    from interop_sweep import expand
    p=expand(plan(schema='hfinterop.sweep/2',channel={'conditions':[dict(schema='hfinterop.channel/2',clock_a={'mean_ppm':20})]}))
    assert p['cells'][0]['capability']['status']=='not-applicable'
    assert 'station-clock/1' in p['cells'][0]['capability']['reason']


def test_peer_free_throughput_extensions_require_revised_budget(monkeypatch):
    from throughput_plan import extension_schedule,build_plans
    conditions=extension_schedule('long-path/1')
    assert all(c['schema']=='hfinterop.channel/2' for c in conditions)
    assert any(c['path_profile']=='short+long/1' for c in extension_schedule('long-echo/1'))
    assert any(c['clock_a']['drift_ppm'] for c in extension_schedule('clock-drift/1'))
    with pytest.raises(ValueError,match='revised budget'):
        build_plans('characterize-hf/1',[],disk_budget=10**12,root_seed=ROOT,extension='long-path/1')


def test_peer_free_extension_expansion_and_seed_pairing(monkeypatch):
    import sweep_backends
    from throughput_plan import build_plans
    from interop_sweep import verify_plan
    def resolve(protocol,station,surface,receipt=None):
        return dict(status='ready',reason=None,surface='native-host-parser',bandwidths_hz=[500],
                    source_receipt={'fixture':station},calibration=None,worker={'clock_contract':'staged-sample/1','kind':'synthetic'})
    monkeypatch.setattr(sweep_backends,'resolve',resolve)
    selected=[dict(protocol=p,stations=[s],pairs=[[s,s]],bandwidths_hz=[500]) for p,s in [('vara','v'),('ardop1','a')]]
    budget=dict(maximum_sessions=244,wall_seconds=50000,disk_budget_bytes=10**12)
    bundle=build_plans('characterize-hf/1',selected,root_seed=ROOT,disk_budget=10**12,
                       extension='long-path/1',revised_budget=budget)
    assert bundle['schema']=='hfinterop.throughput-plan/2'
    assert bundle['counts']['sessions']==244
    assert sum(len(p['cells']) for p in bundle['plans'])==244
    for p in bundle['plans']:
        verify_plan(p)
        extension=[c for c in p['cells'] if c['channel']['schema']=='hfinterop.channel/2']
        assert len(extension)==60
        assert all(c['resolved']['observation_samples']==120*48000 for c in extension)
        for c in extension:
            from propagation import checked_conditions
            checked_conditions(c)
        base=[c for c in p['cells'] if c['channel']['model']=='awgn/1' and c['channel']['noise_enabled'] and c['channel']['schema']=='hfinterop.channel/1']
        added=[c for c in extension if c['channel']['model']=='awgn/1']
        assert [(c['channel']['root_seed_hex'],c['channel']['realization_group'],c['replicate']) for c in base]==[(c['channel']['root_seed_hex'],c['channel']['realization_group'],c['replicate']) for c in added]
    with pytest.raises(ValueError,match='session count'):
        build_plans('characterize-hf/1',selected,root_seed=ROOT,disk_budget=10**12,
                    extension='long-path/1',revised_budget=budget|{'maximum_sessions':124})


def test_peer_free_staged_local_counts_and_local_tx_completion():
    from sweep_runner import SampleClock
    pair=Duplex(spec(path_profile='short-path/1',delay_seconds=.08,clock_a={'mean_ppm':200},clock_b={'mean_ppm':-200}),staged=True)
    class Endpoint:
        next_event=None
        def __init__(self):self.tx=self.rx=0;self.completed=None
        def bind_sample_clock(self,law):
            self.law=law;self.next_event=math.ceil(float(law.time(48000))*48000)
        def command(self,cmd,at):pass
        def barrier(self,at):pass
        def stage(self,stage,at,samples=None):
            if stage=='TX-COMPLETE' and self.next_event==at:self.completed=at;self.next_event=None
            if stage=='RX':self.rx+=len(samples)
        def pull_tx(self,count,at):self.tx+=count;return np.zeros(count)
    ends={s:Endpoint() for s in ('A','B')};clock=SampleClock(ends,pair)
    while clock.now<96000:clock.step(96000)
    assert ends['A'].tx==ends['A'].rx==96019
    assert ends['B'].tx==ends['B'].rx==95980
    assert ends['A'].completed==math.ceil(48000/1.0002)
    assert ends['B'].completed==math.ceil(48000/.9998)
    assert ends['A'].completed<48000  # no remote flight-time completion delay


def test_peer_free_declared_delay_axis_preserves_other_gates():
    from sweep_checks import plan
    from interop_sweep import expand
    from sweep_runner import base_row
    from interop_metrics import compare_observations
    base=dict(schema='hfinterop.channel/2',path_profile='short-path/1',delay_seconds=.01,noise_enabled=False)
    p=expand(plan(schema='hfinterop.sweep/2',channel={'conditions':[base,base|{'delay_seconds':.08}]}))
    rows=[base_row(c,'validation') for c in p['cells']]
    result=compare_observations(rows,axes=['physical-delay'])
    assert result['compatible'],result['mismatches']
    from copy import deepcopy
    wrong=deepcopy(rows)
    wrong[1]['condition']['channel']['snr_db']=21.
    result=compare_observations(wrong,axes=['physical-delay'])
    assert not result['compatible']
    missing=deepcopy(rows);del missing[0]['condition']['channel']['echo_db']
    with pytest.raises(ValueError,match='propagation'):compare_observations(missing,axes=['physical-delay'])


@pytest.mark.parametrize('workload', [False, True])
@pytest.mark.parametrize('mutation', ['missing', 'null', 'nested-missing', 'different', 'schema-missing', 'schema-old', 'schema-wrong-kind'])
def test_peer_free_comparison_requires_result_propagation(workload, mutation):
    from copy import deepcopy
    from sweep_checks import plan
    from interop_sweep import expand
    from sweep_runner import base_row
    from interop_metrics import compare_observations
    channel = dict(schema='hfinterop.channel/2', noise_enabled=False,
                   path_profile='short-path/1', delay_seconds=.01)
    cells = expand(plan(schema='hfinterop.sweep/2', channel={'conditions':
        [channel, channel | {'delay_seconds': .08}]}))['cells']
    if workload:
        for cell in cells: cell['resolved']['workload'] = {}
    rows = [base_row(cell, 'validation') for cell in cells]
    assert compare_observations(rows, axes=['physical-delay'])['compatible']
    rows = deepcopy(rows)
    # Identically missing evidence on both sides must not become compatible.
    for row in rows:
        row['propagation_conditions'] = deepcopy(row['propagation_conditions'])
        if mutation == 'missing': del row['propagation_conditions']
        elif mutation == 'null': row['propagation_conditions'] = None
        elif mutation == 'nested-missing': del row['propagation_conditions']['B->A']['latency']['policy']
        elif mutation == 'different': row['propagation_conditions']['A->B']['path']['delay_samples'] += 1
        elif mutation == 'schema-missing': del row['schema']
        elif mutation == 'schema-old': row['schema'] = row['schema'].replace('/2', '/1')
        else: row['schema'] = 'hfinterop.observation/2' if workload else 'hfinterop.throughput-observation/2'
    with pytest.raises(ValueError, match='propagation|schema'):
        compare_observations(rows, axes=['physical-delay'])


@pytest.mark.parametrize('a,b,expected', [(0, 0, False), (5, 0, True), (0, 5, True), (5, 5, True)])
def test_peer_free_drift_randomness_receipt(a, b, expected):
    channel = Channel(spec(clock_a={'mean_ppm': 10, 'drift_ppm': a},
                           clock_b={'mean_ppm': -10, 'drift_ppm': b}))
    assert channel.receipt()['randomness_used'] is expected
    assert Channel.restore(channel.checkpoint()).receipt()['randomness_used'] is expected
