# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Independent channel/2 PCM measurements and fixed synthetic statistical gates.

Reference filtering is evaluated directly from the published kernel equation;
clock counts integrate independently generated, declared knot laws. Simulator
receipts are never the expected-value oracle.
"""
from dataclasses import asdict, replace
from types import SimpleNamespace
import hashlib
import json
import math
import numpy as np
from scipy import signal, stats
from scipy.special import ndtr
if __package__:
    from .interop_channel import Channel, Duplex, Tap
    from .propagation import ChannelSpec2
    from .station_clock import ClockLaw, ClockSpec, FractionalResampler
    from .channel_rng import canonical, key_for, philox
else:
    from interop_channel import Channel, Duplex, Tap
    from propagation import ChannelSpec2
    from station_clock import ClockLaw, ClockSpec, FractionalResampler
    from channel_rng import canonical, key_for, philox

RATE=48000
ROOT='00000000000000000000000020261203'
REFERENCE_TAPS={'awgn/1':[0],'watterson-good/1':[0,24],'watterson-moderate/1':[0,48],
                'watterson-poor-midlat/1':[0,96],'watterson-poor-f520/1':[0,96],'watterson-flutter/1':[0,24],
                'watterson-lowlat-quiet/1':[0,24],'watterson-lowlat-disturbed/1':[0,288],'watterson-midlat-nvis/1':[0,336],
                'watterson-highlat-moderate/1':[0,144],'watterson-highlat-disturbed/1':[0,336],'watterson-2ms-0.5hz/1':[0,96],
                'watterson-2ms-5hz/1':[0,96],'watterson-5ms-1hz/1':[0,240],'watterson-5ms-5hz/1':[0,240]}


def fixture(**kw):
    return ChannelSpec2(**(dict(root_seed_hex=ROOT,realization_group='propagation-validation/1',noise_enabled=False)|kw))


def render(channel,x,block=480):
    return np.concatenate([channel.process(x[i:i+block]) for i in range(0,len(x),block)])


def fixed(channel, gains):
    """Replace only fading multipliers, preserving production tap weights."""
    if channel.taps:
        channel.taps=[SimpleNamespace(samples=lambda start,n,g=g:np.full(n,g,complex)) for g in gains[:-1]]
    elif not gains[0]:
        # An isolated-echo fixture mutes the main path; its expected unmuted
        # normalization is still derived independently from the requested dB.
        channel.path['main_mean_power']=0.
    if channel.echo_delay is not None:
        channel.echo_tap=SimpleNamespace(samples=lambda start,n:np.full(n,gains[-1],complex))


def reference_filter():
    n=np.arange(3585)-1792
    h=2*1665/48000*np.sinc(2*1665/48000*n)*np.kaiser(3585,8.6)
    return 2*h/h.sum()*np.exp(2j*np.pi*1665/48000*n)


def sounding():
    rng=np.random.Generator(np.random.Philox(330033))
    bins=np.zeros(24001,complex)
    bins[250:2751]=rng.standard_normal(2501)+1j*rng.standard_normal(2501)
    burst=np.fft.irfft(bins,n=48000)
    burst*=.03/np.sqrt(np.mean(burst**2))
    return np.r_[burst,np.zeros(16000)]


def design_matrix(x, delays):
    base=signal.fftconvolve(x,reference_filter())
    columns=[]
    for delay in delays:
        z=np.r_[np.zeros(608+delay,complex),base][:len(x)]
        columns.extend((z.real,-z.imag))
    matrix=np.column_stack(columns)
    rank,condition=require_identifiable(matrix)
    return matrix,rank,condition


def require_identifiable(matrix):
    rank=int(np.linalg.matrix_rank(matrix));condition=float(np.linalg.cond(matrix))
    if rank!=matrix.shape[1] or condition>10:
        raise ValueError('unidentifiable sounding: full gain-column rank and condition <=10 required')
    return rank,condition


def validate_delays():
    rows=[];x=np.r_[.1,np.zeros(16000)]
    baseline=int(np.argmax(abs(render(Channel(fixture()),x))))
    for requested in (0,160.5/48000,161.5/48000,.00334,.08,.13):
        y=render(Channel(fixture(path_profile='short-path/1',delay_seconds=requested)),x)
        peak=int(np.argmax(abs(y)));expected=round(requested*48000)
        rows.append(dict(requested_seconds=requested,peak=peak,baseline=baseline,added=peak-baseline,
                         passed=abs(peak-baseline-expected)<=1 and baseline==2400))
    for excess in (.06,.10,.13):
        c=Channel(fixture(path_profile='short+long/1',delay_seconds=.003,echo_excess_seconds=excess,echo_centroid_hz=0))
        fixed(c,[0,1]);y=render(c,x)
        peak=int(np.argmax(abs(y)))
        rows.append(dict(echo_excess_seconds=excess,echo_peak=peak,passed=abs(peak-(2400+144+round(excess*48000)))<=1))
    # Synthetic request/ACK endpoints react to the measured impulse peak. A
    # fresh local ACK traverses the reverse channel; no remote-arrival TX event.
    def exchange(ab,ba):
        pair=Duplex(fixture(path_profile='short-path/1',delay_seconds=ab),
                    fixture(path_profile='long-path/1',delay_seconds=ba),staged=True)
        # Offline peak detection is equivalent to a calibrated sounding receiver.
        forward=render(pair.ab,x)
        arrival=int(np.argmax(abs(forward)))
        ack=np.zeros(len(x));ack[arrival]=.1
        reverse=render(pair.ba,ack)
        return int(np.argmax(abs(reverse)))
    base=exchange(0,0);added=exchange(.01,.08)
    rows.append(dict(check='request-ACK-deadline',baseline_roundtrip=base,roundtrip=added,
                     deadline=7000,baseline_meets_deadline=base<7000,delayed_meets_deadline=added<7000,
                     local_tx_complete=1,passed=base==4800 and added-base==4320 and base<7000<added))
    return dict(passed=all(r['passed'] for r in rows),rows=rows,observable='impulse-peak; not causal onset')


def validate_sounding():
    x=sounding();rows=[]
    for model,relative in REFERENCE_TAPS.items():
        for excess in (.06,.10,.13):
            delays=[144+d for d in relative]+[144+round(excess*48000)]
            matrix,rank,condition=design_matrix(x,delays)
            # Reuse the independent least-squares operator for isolated and
            # summed fixtures; retain absolute power, never normalize fitted gains.
            inverse=np.linalg.pinv(matrix)
            r=10**(-10/10);expected=np.r_[np.full(len(relative),1/(1+r)/len(relative)),r/(1+r)]
            for selected in [None,*range(len(delays))]:
                s=fixture(model=model,path_profile='short+long/1',delay_seconds=.003,echo_excess_seconds=excess,
                          echo_centroid_hz=0,echo_phase_rad=0)
                c=Channel(s)
                phasors=[1,.6+.8j,-.8+.6j] if len(delays)==3 else [1,.6+.8j]
                gains=[phasors[i] if selected is None or i==selected else 0 for i in range(len(delays))]
                fixed(c,gains)
                y=render(c,x)
                fitted=inverse@y
                powers=fitted[::2]**2+fitted[1::2]**2
                wanted=expected*abs(np.asarray(gains))**2
                active=wanted>0
                error_db=float(np.max(abs(10*np.log10(np.maximum(powers[active],1e-30)/wanted[active]))))
                residual=float(np.linalg.norm(y-matrix@fitted)/max(np.linalg.norm(y),1e-30))
                ratio_db=float(10*np.log10(powers[-1]/sum(powers[:-1]))) if selected is None else None
                rows.append(dict(model=model,excess_seconds=excess,selected=selected,rank=rank,condition_number=condition,
                    measured_powers=powers.tolist(),expected_powers=wanted.tolist(),absolute_error_db=error_db,
                    echo_main_db=ratio_db,residual=residual,
                    passed=error_db<=.2 and residual<1e-8 and (ratio_db is None or abs(ratio_db+10)<=.2) and
                           bool(np.all(powers[~active]<1e-16))))
    return dict(passed=all(r['passed'] for r in rows),fixture_sha256=hashlib.sha256(x.astype('<f8').tobytes()).hexdigest(),
                fixture='Philox330033; one-second 250..2750 Hz pseudorandom burst; 16000-sample silent tail',rows=rows)


def validate_coherent():
    rows=[];n=np.arange(96000);f=1237.;x=.03*np.cos(2*np.pi*f*n/48000)
    baseline=render(Channel(fixture()),x)[20000:]
    p0=float(np.mean(baseline**2))
    for excess in (.06,.1,.13):
        for phase in (2*np.pi*f*excess,2*np.pi*f*excess+np.pi):
            s=fixture(path_profile='short+long/1',delay_seconds=0,echo_excess_seconds=excess,
                      echo_spread_hz=0,echo_centroid_hz=0,echo_phase_rad=phase)
            y=render(Channel(s),x)[20000:]
            measured=float(np.mean(y*y)/p0)
            expected=float(abs((1+np.sqrt(.1)*np.exp(1j*phase-2j*np.pi*f*excess))/np.sqrt(1.1))**2)
            rows.append(dict(excess=excess,phase=phase,measured=measured,expected=expected,
                             passed=bool(abs(10*np.log10(measured/expected))<=.02)))
    return dict(passed=all(r['passed'] for r in rows),rows=rows)


def reference_knots(settings, station, count, replicate=0):
    """Derive uniforms directly from the declared indexed Philox key contract."""
    fields=dict(root_seed_hex=ROOT,realization_group='propagation-validation/1',replicate=replicate,
                direction=station,component='station-drift',quadrature='uniform')
    key=hashlib.sha256(canonical(dict(schema='hfinterop.channel/1',**fields))).hexdigest()
    words=np.frombuffer(bytes.fromhex(key),dtype='<u4')
    counter=np.array([[i,0,int(words[2]),int(words[3])] for i in range(count)],dtype=np.uint64)
    u=(philox(counter,words[:2])[:,0].astype(float)+.5)/2**32
    return settings.mean_ppm+settings.drift_ppm*(2*u-1)


def reference_count(settings, station, t):
    # Independent trapezoidal integration at every knot boundary.
    if t<0:return -1.
    if not settings.drift_ppm:
        from decimal import Decimal
        return float(Decimal(str(t))*48000*(1+Decimal(str(settings.mean_ppm))/1000000))
    phase=settings.initial_phase_seconds
    edges=np.unique(np.r_[0,np.arange(60-phase,t,60),t])
    edges=edges[(edges>=0)&(edges<=t)]
    knots=reference_knots(settings,station,math.ceil((t+phase)/60)+2)
    values=np.interp(edges+phase,np.arange(len(knots))*60,knots)
    return float(48000*np.trapezoid(1+values*1e-6,edges))


def validate_clocks():
    rows=[]
    cases=[(20,0,0),(-20,0,0),(20,20,0),(20,-15,0),(10,-10,20)]
    for a,b,drift in cases:
        settings=[ClockSpec(mean_ppm=a,drift_ppm=drift,initial_phase_seconds=17 if drift else 0),ClockSpec(mean_ppm=b,drift_ppm=drift)]
        s=fixture(path_profile='short-path/1',delay_seconds=.071,clock_a=asdict(settings[0]),clock_b=asdict(settings[1]))
        laws=[ClockLaw(settings[0],s,'A'),ClockLaw(settings[1],s,'B')]
        for side,law,declared in zip(('A','B'),laws,settings):
            for t in (0,30,43,60,90,120,600):
                expected=reference_count(declared,side,t);measured=float(law.count(t))
                rows.append(dict(check='station-count',station=side,mean_ppm=declared.mean_ppm,drift_ppm=drift,
                                 seconds=t,expected=expected,measured=measured,passed=abs(measured-expected)<=1))
        # Both directions, with asymmetric physical delays. The source marker
        # occupies a fixed station-local sample index, independent of channel metadata.
        for direction,delay in [('A->B',.071),('B->A',.023)]:
            c=Channel(replace(s,direction=direction,delay_seconds=delay))
            tx,rx=(settings[0],settings[1]) if direction=='A->B' else (settings[1],settings[0])
            tx_side,rx_side=direction.split('->')
            marker=4*48000
            out=[]
            try:
                for begin in range(0,5*48000,480):
                    first=math.floor(reference_count(tx,tx_side,begin/48000))
                    last=math.floor(reference_count(tx,tx_side,(begin+480)/48000))
                    ix=np.arange(first,last)
                    x=.03*np.exp(-.5*((ix-marker)/35)**2)*np.cos(2*np.pi*1300*ix/48000)
                    out.append(c.process(x,bus_count=480))
                y=np.concatenate(out)
                lo,hi=3.,5.
                for _ in range(50):
                    mid=(lo+hi)/2
                    if reference_count(tx,tx_side,mid)<marker:lo=mid
                    else:hi=mid
                expected=reference_count(rx,rx_side,(lo+hi)/2+round(delay*48000)/48000+2532/48000)
                measured=int(np.argmax(abs(signal.hilbert(y))))
                rows.append(dict(check='PCM-marker',direction=direction,means=[a,b],drift_ppm=drift,
                                 expected=expected,measured=measured,passed=abs(measured-expected)<=1))
                # Independent phase-increment tone scaling after the initial transient.
                c=Channel(replace(s,direction=direction,delay_seconds=delay));parts=[]
                for begin in range(0,48000,480):
                    first=math.floor(reference_count(tx,tx_side,begin/48000))
                    last=math.floor(reference_count(tx,tx_side,(begin+480)/48000))
                    parts.append(c.process(.03*np.cos(2*np.pi*1300*np.arange(first,last)/48000),bus_count=480))
                analytic=signal.hilbert(np.concatenate(parts))[10000:-10000]
                fit=np.polyfit(np.arange(len(analytic)),np.unwrap(np.angle(analytic)),1)[0]*48000/(2*np.pi)
                ratio=(1+tx.mean_ppm*1e-6)/(1+rx.mean_ppm*1e-6)
                rows.append(dict(check='tone-scale',direction=direction,measured_hz=float(fit),
                                 expected_hz=1300*ratio,passed=bool(abs(fit-1300*ratio)<.1)))
            except ValueError as exc:
                rows.append(dict(check='PCM-mapping',direction=direction,means=[a,b],drift_ppm=drift,passed=False,reason=str(exc)))
    n=np.arange(48000);r=FractionalResampler()
    alias=r.process(np.cos(2*np.pi*.499*n),np.arange(47900)-66+.3)
    rms=float(np.sqrt(np.mean(alias[1000:]**2)))
    rows.append(dict(check='antialias',rms=rms,passed=rms<1e-4))
    return dict(passed=all(r['passed'] for r in rows),rows=rows,tolerance_samples=1)


def validate_clock_knot_markers():
    """Markers straddle a drift knot; the receiver clock is evaluated 10 s later."""
    tx=ClockSpec(mean_ppm=20,drift_ppm=30)
    rx=ClockSpec(mean_ppm=-15,drift_ppm=25,initial_phase_seconds=17)
    s=fixture(path_profile='long-path/1',delay_seconds=10,clock_a=asdict(tx),clock_b=asdict(rx))
    c=Channel(s);markers=[60*48000-2500,60*48000+2500];parts=[]
    for begin in range(0,72*48000,4800):
        first=math.floor(reference_count(tx,'A',begin/48000))
        last=math.floor(reference_count(tx,'A',(begin+4800)/48000))
        ix=np.arange(first,last)
        x=sum(.03*np.exp(-.5*((ix-marker)/35)**2)*np.cos(2*np.pi*1450*ix/48000) for marker in markers)
        parts.append(c.process(x,bus_count=4800))
        if begin+4800==60*48000:
            c=Channel.restore(json.loads(json.dumps(c.checkpoint())))
    emitted=np.concatenate(parts);rows=[]
    for marker in markers:
        lo,hi=59.,61.
        for _ in range(50):
            mid=(lo+hi)/2
            if reference_count(tx,'A',mid)<marker:lo=mid
            else:hi=mid
        expected=reference_count(rx,'B',(lo+hi)/2+10+2532/48000)
        start=round(expected)-500
        measured=start+int(np.argmax(abs(signal.hilbert(emitted[start:start+1001]))))
        rows.append(dict(source_marker=marker,expected_rx=expected,measured_rx=measured,
                         passed=abs(measured-expected)<=1))
    return dict(passed=all(r['passed'] for r in rows),rows=rows,checkpoint_bus_sample=60*48000,
                physical_delay_seconds=10,simulated_seconds=72)


def validate_replay():
    rows=[]
    x=.03*np.sin(np.arange(18000)*.17)
    for model in REFERENCE_TAPS:
        s=fixture(model=model,noise_enabled=True)
        same=np.array_equal(render(Channel(s),x),render(Channel(s.legacy()),x))
        rows.append(dict(check='zero-impairment-channel/1-compatibility',model=model,passed=same))
    for clocks in (False,True):
        s=fixture(model='watterson-moderate/1',path_profile='short+long/1',delay_seconds=.003,echo_excess_seconds=.1,
                  clock_a={'mean_ppm':20,'drift_ppm':10} if clocks else {},clock_b={'mean_ppm':-10} if clocks else {})
        def run(s,blocks,resume):
            c=Channel(s);parts=[];at=0;i=0
            while at<18000:
                n=min(blocks[i%len(blocks)],18000-at)
                first=c.tx_clock.samples(at/48000);count=c.input_count(n)
                x=.02*np.sin(np.arange(first,first+count)*.17)
                parts.append(c.process(x,bus_count=n));at+=n;i+=1
                if resume and i==7:c=Channel.restore(json.loads(json.dumps(c.checkpoint())))
            return np.concatenate(parts)
        reference=run(s,[480],False)
        passed=np.array_equal(reference,run(s,[1,137,480,23],True)) and np.array_equal(reference,run(replace(s,horizon_samples=48000*900),[199],False))
        rows.append(dict(clocks=clocks,passed=passed))
    return dict(passed=all(r['passed'] for r in rows),rows=rows)


def validate_echo_statistics():
    streams=[[],[]];spectra=[[],[]];acfs=[[],[]];rows=[];spread=.5;centroid=.5;rate=16
    # Measure the production echo centroid/phase and post-sum oscillator wiring
    # against an independently convolved analytic burst, not tap metadata.
    x=sounding();t=np.arange(len(x))/48000
    s=fixture(path_profile='short+long/1',delay_seconds=.003,echo_excess_seconds=.1,
              echo_spread_hz=0,echo_centroid_hz=.5,echo_phase_rad=1.2,offset_hz=7,drift_hz_per_s=.01)
    c=Channel(s);y=render(c,x)
    base=signal.fftconvolve(x,reference_filter())
    main=np.r_[np.zeros(608+144,complex),base][:len(x)]
    echo=np.r_[np.zeros(608+144+4800,complex),base][:len(x)]
    expected=np.real((main+np.sqrt(.1)*echo*np.exp(1j*(1.2+2*np.pi*.5*t)))/np.sqrt(1.1)*np.exp(2j*np.pi*(7*t+.005*t*t)))
    error=float(np.max(abs(y-expected)))
    rows.append(dict(check='emitted-echo-centroid-phase-and-common-oscillator',maximum_error=error,passed=error<1e-10))
    for replicate in range(10):
        for side,direction in enumerate(('A->B','B->A')):
            s=fixture(model='watterson-moderate/1',replicate=replicate,direction=direction,
                      path_profile='short+long/1',delay_seconds=0,echo_excess_seconds=.1)
            c=Channel(s);x=c.echo_tap.native(0,192000)
            streams[side].append(x[::64])
            acfs[side].append([np.vdot(x[:-lag] if lag else x,x[lag:])/len(x[lag:]) for lag in (0,8,16,32,64)])
            shifted=x*np.exp(2j*np.pi*centroid*np.arange(len(x))/rate)
            f,p=signal.welch(shifted,fs=rate,nperseg=8192,noverlap=4096,detrend=False,return_onesided=False)
            order=np.argsort(f);spectra[side].append(p[order])
    f=f[order];thinned=[np.concatenate(x) for x in streams]
    alpha=.01;multiplicity=100;z=float(stats.norm.isf(alpha/(2*multiplicity)))
    for side,x in enumerate(thinned):
        p=np.mean(spectra[side],axis=0);center=float(sum(f*p)/sum(p));width=float(2*np.sqrt(sum((f-center)**2*p)/sum(p)))
        power=float(np.mean(abs(x)**2));ordered=np.sort(abs(x));u=np.sort((np.angle(x)+np.pi)/(2*np.pi))
        ecdf=np.arange(1,len(x)+1)/len(x)
        envelope=float(max(abs(ecdf-(-np.expm1(-ordered**2)))))
        phase=float(max(abs(ecdf-u)))
        band=math.sqrt(math.log(2*multiplicity/alpha)/(2*len(x)))
        acf=np.mean(acfs[side],axis=0);acf/=acf[0]
        acf_error=float(max(abs(acf-np.exp(-2*np.pi**2*(spread/2)**2*(np.array([0,8,16,32,64])/rate)**2))))
        psd_error=float(max(abs(np.cumsum(p)/sum(p)-ndtr((f+(f[1]-f[0])/2-centroid)/(spread/2)))))
        power_half=z*float(np.std(abs(x)**2,ddof=1))/math.sqrt(len(x))
        rows.append(dict(direction=('A->B','B->A')[side],effective_samples=len(x),cdf_99_simultaneous_half_band=band,
                         envelope_error=envelope,phase_error=phase,power=power,power_99_simultaneous_interval=[power-power_half,power+power_half],
                         centroid=center,spread_2sigma=width,acf_error=acf_error,psd_cdf_error=psd_error,
                         passed=bool(envelope<band and phase<band and abs(10*np.log10(power))<.2 and abs(center-centroid)<.01 and abs(width/spread-1)<.05 and acf_error<.03 and psd_error<.02)))
    main=Tap(fixture(model='watterson-moderate/1'),0).native(0,len(thinned[0])*64)[::64]
    correlation=max(float(abs(np.corrcoef(thinned[0],thinned[1])[0,1])),float(abs(np.corrcoef(thinned[0],main)[0,1])))
    band=z/math.sqrt(len(thinned[0])-3)
    rows.append(dict(check='echo-direction-and-main-independence',correlation=correlation,simultaneous_99_half_band=band,passed=correlation<band))
    return dict(passed=all(r['passed'] for r in rows),rows=rows,simultaneous_confidence=.99,multiplicity=multiplicity)


def validate_drift_statistics():
    streams=[];rows=[];settings=ClockSpec(mean_ppm=10,drift_ppm=20)
    for station in ('A','B'):
        knots=[]
        for replicate in range(20):
            s=fixture(replicate=replicate,horizon_samples=48000*60000)
            knots.extend(ClockLaw(settings,s,station).knots[:1000])
        knots=np.asarray(knots);streams.append(knots)
        u=np.sort((knots+10)/40);cdf=np.arange(1,len(u)+1)/len(u)
        band=math.sqrt(math.log(2*10/.01)/(2*len(u)))
        error=float(max(abs(cdf-u)))
        rows.append(dict(station=station,count=len(u),cdf_error=error,simultaneous_99_half_band=band,
                         passed=bool(np.all(abs(knots-10)<=20)) and error<band))
    correlation=float(abs(np.corrcoef(*streams)[0,1]));band=float(stats.norm.isf(.01/20))/math.sqrt(len(streams[0])-3)
    rows.append(dict(check='station-independence',correlation=correlation,simultaneous_99_half_band=band,passed=correlation<band))
    return dict(passed=all(r['passed'] for r in rows),rows=rows,simultaneous_confidence=.99)


def validate():
    checks={name:globals()['validate_'+name]() for name in ('delays','sounding','coherent','clocks','clock_knot_markers','replay','echo_statistics','drift_statistics')}
    return dict(passed=all(c['passed'] for c in checks.values()),checks=checks)
