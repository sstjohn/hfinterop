# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Compare the queue adapter with the pinned rolling receiver/native test seams."""
import json
from pathlib import Path
import numpy as np

def run(record,out,Besra=None):
    import sys
    sys.dont_write_bytecode=True
    from ardop.besra import assert_burst_off
    if Besra is None:from ardop.besra import Besra
    from ardop.levels import DATA_FRAMES
    from ardop.fidelity import write
    root=record['source_copy']
    adapted=Besra(root)  # Also checks all three selected source roots before import.
    from hfmodem.besra.arq.modem import BesraModem
    from hfmodem.besra.radio import RollingDecoder
    from hfmodem.besra.host.server import HostServer
    from hfmodem.besra.phy.modulator import render_frame
    # Data reference is the native pure modulator. Candidate PCM goes through
    # native Modem.send, native audio_out, and the adapter's playback queue.
    rows=[]
    for ft in DATA_FRAMES:
        adapted=Besra(root);blob=bytes(range(8))
        native=render_frame(ft,payload=blob,session_id=0x42,leader_ms=240,trailer_ms=20)
        adapted.modem.send(ft,blob,0x42)
        pcm=adapted.output(len(native))
        quantized=np.rint(pcm*32768).astype('<i2')
        native.astype('<i2').tofile(out/f'{ft:02x}-native.pcm16le');quantized.tofile(out/f'{ft:02x}-adapter.pcm16le')
        rows.append(dict(frame=ft,pcm_equal=np.array_equal(native,quantized),tolerance_pcm16=0))
    write(out/'data-pcm.json',dict(cases=rows,passed=all(r['pcm_equal'] for r in rows)))

    def fixture(candidate,role,heard=None):
        at=0;events=[];wave=np.zeros(12000*45,dtype='<i2');end=0
        if candidate:
            station=Besra(root);modem=station.modem
        else:
            modem=BesraModem(threaded=False,**adapted.options)
            if not adapted.options.get('burst'): assert_burst_off(modem)
            host=HostServer(modem,quiet=True)
            host._send_cmd=lambda s:events.append(dict(at=at,message='CMD '+s))
            host._send_data=lambda tag,b:events.append(dict(at=at,message='DATA '+tag+' '+b.hex()))
            def emit(pcm):
                nonlocal end
                start=max(at//4,end);n=min(len(pcm),len(wave)-start)
                if n>0:wave[start:start+n]=pcm[:n]
                end=start+len(pcm)
            modem.audio_out=emit;modem.start(host,threaded=False)
            if not adapted.options.get('burst'): assert_burst_off(modem)
        def collect():
            if candidate:events.extend(dict(at=at,message=s) for s in station.events() if s.startswith(('CMD ','DATA ')))
        for c in (f'MYCALL N0{"BBB" if role=="listener" else "AAA"}','PROTOCOLMODE ARQ','LISTEN TRUE','ARQBW 500FORCED','ARQTIMEOUT 120','ARQBW 123FORCED','BOGUS'):
            if candidate:station.host(c,at)
            else:host._dispatch(c)
            collect()
        if role=='caller':
            if candidate:station.host('ARQCALL N0BBB 2',0)
            else:host._dispatch('ARQCALL N0BBB 2')
            collect()
        # The independent native fixture consumes the same continuous input
        # through the pinned radio receiver, including its cadence and dedup.
        # No adapter capture logic or sender frame boundaries enter this path.
        if not candidate:
            receiver=RollingDecoder(modem._demod,
                lambda pos,frame:modem.receive_frames([frame]),resample=False)
        for sample in range(0,len(wave),120):
            if candidate:
                n=120
                wave[sample:sample+n]=np.rint(station.output(n)*32768).astype('<i2')
            at=(sample+120)*4
            if candidate:
                station.complete(at)
                if heard is not None:station.rx(heard[sample:sample+120].astype(float)/32768,at)
                station.timer(at);collect()
            else:
                modem._clock=at/48000
                if modem._session is not None:modem._session._now=at/48000
                if heard is not None:
                    receiver.push(heard[sample:sample+120]);receiver.pump()
                if at//4>=end:modem.tick(at/48000)
        return wave,events
    result={}
    source=None
    for name,role in (('control','caller'),('turnaround','listener')):
        n,nt=fixture(False,role,source);a,at=fixture(True,role,source)
        n.tofile(out/f'{name}-native.pcm16le');a.tofile(out/f'{name}-adapter.pcm16le')
        write(out/f'{name}-native.json',nt);write(out/f'{name}-adapter.json',at)
        value=dict(pcm_equal=np.array_equal(n,a),trace_equal=nt==at,tolerance_pcm16=0,tolerance_bus_samples=0,
                   response_observed=bool(np.any(a)))
        write(out/('control-timing.json' if name=='control' else 'turnaround.json'),value);result[name]=value
        if name=='control':source=n
    # Continuous noise cannot delimit bursts. Retain a second turnaround
    # comparison so fidelity also binds the receive path that exposed the gate.
    noise=np.random.default_rng(20261203).normal(0,32,len(source))
    heard=np.clip(np.rint(source.astype(float)+noise),-32768,32767).astype('<i2')
    heard.tofile(out/'turnaround-noise-input.pcm16le')
    n,nt=fixture(False,'listener',heard);a,at=fixture(True,'listener',heard)
    n.tofile(out/'turnaround-noise-native.pcm16le');a.tofile(out/'turnaround-noise-adapter.pcm16le')
    write(out/'turnaround-noise-native.json',nt);write(out/'turnaround-noise-adapter.json',at)
    noisy=dict(pcm_equal=np.array_equal(n,a),trace_equal=nt==at,
               response_observed=bool(np.any(a)),tolerance_pcm16=0,tolerance_bus_samples=0)
    write(out/'turnaround-noise.json',noisy)
    for key in ('pcm_equal','trace_equal','response_observed'):
        result['turnaround'][key] &= noisy[key]
    write(out/'turnaround.json',result['turnaround'])
    result['data_pcm']=all(r['pcm_equal'] for r in rows)
    return result
