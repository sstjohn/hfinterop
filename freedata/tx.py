# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Complete native keydown fixtures, independent codec API comparison and gain."""
import ctypes as C
import hashlib
from pathlib import Path
import numpy as np
from interop_kit import rig, write_receipt, sha256

CALIBRATION=dict(policy='freedata-complete-keydown-rms012/1',target_rms=.12,
                 active_mask='all nonzero samples in complete native keydown',
                 native_sample_format='int16/32768',gain='one scalar after native volume and resampling')


def native_inventory(codec2, session):
    """Pinned IRS negotiates min(peer ceilings); data speeds obey that ceiling."""
    controls=(codec2.FREEDV_MODE.signalling,codec2.FREEDV_MODE.signalling_ack)
    rows=[dict(mode=m,kind='control',bandwidth_hz=0) for m in controls]
    for speed in session.SPEED_LEVEL_DICT.values():
        mode=speed['mode']
        if mode not in controls and not any(r['mode']==mode for r in rows):
            rows.append(dict(mode=mode,kind='data',bandwidth_hz=speed['bandwidth']))
    return rows


def calibrate(samples):
    x=np.asarray(samples,dtype=float)/32768
    active=np.count_nonzero(x)
    if not active or not np.isfinite(x).all():raise ValueError('invalid native keydown')
    gain=.12/np.sqrt(np.dot(x,x)/active)
    y=np.rint(x*gain*32768)
    if np.max(np.abs(y))>=32767:raise ValueError('calibrated native keydown clips')
    return y.astype('<i2')


def independent(ctx,mode,payload,*,instance=None):
    from freedata_server import codec2
    api=codec2.api;owned=instance is None
    if owned:instance=codec2.open_instance(mode.value)
    try:
        crc=api.freedv_gen_crc16(payload,len(payload))&65535
        frame=payload+crc.to_bytes(2,'big')
        buffer=C.create_string_buffer(8000*120*2)
        result=bytes(int(ctx.config_manager.config['MODEM']['tx_delay']*8)*2)
        api.freedv_rawdatapreambletx(instance,buffer)
        result+=buffer.raw[:api.freedv_get_n_tx_preamble_modem_samples(instance)*2]
        api.freedv_rawdatatx(instance,buffer,(C.c_ubyte*len(frame)).from_buffer_copy(frame))
        result+=buffer.raw[:api.freedv_get_n_tx_modem_samples(instance)*2]
        api.freedv_rawdatapostambletx(instance,buffer)
        result+=buffer.raw[:api.freedv_get_n_tx_postamble_modem_samples(instance)*2]
        return result+bytes(16)
    finally:
        if owned:api.freedv_close(instance)


def _require_pcm_equal(stage,mode,seed,actual,expected):
    if np.array_equal(actual,expected):return
    common=min(len(actual),len(expected))
    differences=np.flatnonzero(actual[:common]!=expected[:common])
    index=int(differences[0]) if len(differences) else common
    a=actual[index].item() if index<len(actual) else '<end>'
    e=expected[index].item() if index<len(expected) else '<end>'
    raise ValueError(f'independent {stage} PCM differs: mode={mode.name}({mode.value}) '
        f'seed={seed} actual_length={len(actual)} expected_length={len(expected)} '
        f'first_differing_index={index} actual={a} expected={e}')


def _capture_native(ctx,mode,payload):
    """Tap both sides of the native DSP chain during a single transmission."""
    from freedata_server import codec2
    rf=ctx.rf_modem;mod=rf.modulator
    render,enqueue,resampler=mod.create_burst,rf.enqueue_audio_out,rf.resampler
    rendered=[];captures=[]
    def burst(*args,**kwargs):
        pcm=render(*args,**kwargs);rendered.append(pcm)
        return pcm
    try:
        mod.create_burst=burst
        rf.enqueue_audio_out=lambda x:captures.append(np.asarray(x).copy())
        rf.resampler=codec2.resampler()
        ctx.state_manager.setTransmitting(False)
        rf.transmit(mode,1,1,payload)
    finally:
        mod.create_burst=render;rf.enqueue_audio_out=enqueue;rf.resampler=resampler
        ctx.state_manager.setTransmitting(False)
    if len(rendered)!=1 or len(captures)!=1:
        raise ValueError(f'native keydown capture count differs: rendered={len(rendered)} audio={len(captures)}')
    return rendered[0],captures[0]


def fixtures(ctx,directory):
    """Use a fresh worker's native TX context, preserving each mode's history."""
    from freedata_server import codec2, audio
    from freedata_server.arq_session import ARQSession
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=False)
    enabled=native_inventory(codec2,ARQSession)
    modes=[];bursts=[]
    for inventory in enabled:
        mode=inventory['mode']
        instance=codec2.open_instance(mode.value)
        mode_id=str(mode.value)
        lengths=[]
        try:
            maximum=codec2.api.freedv_get_bits_per_modem_frame(instance)//8-2
            # Each mode's independent codec advances once per native burst.
            # OFDM's TX filter retains history across preamble/data/postamble
            # and subsequent keydowns; rendering twice changes that history.
            for seed in range(4 if inventory['kind']=='data' else 1):
                payload=hashlib.shake_256(f'freedata-tx/{mode_id}/{seed}'.encode()).digest(maximum)
                expected=independent(ctx,mode,payload,instance=instance)
                actual,bus=_capture_native(ctx,mode,payload)
                _require_pcm_equal('native renderer',mode,seed,np.frombuffer(actual,'<i2'),np.frombuffer(expected,'<i2'))
                x=np.frombuffer(expected,'<i2')
                if ctx.config_manager.config['AUDIO'].get('tx_auto_audio_level'):x=audio.normalize_audio(x)
                x=audio.set_audio_volume(x,ctx.rf_modem.tx_audio_level)
                reference=codec2.resampler().resample8_to_48(x)
                _require_pcm_equal('RF pipeline',mode,seed,bus,reference)
                y=calibrate(bus);y=np.pad(y,(0,(-len(y))%2400)).astype(float)/32768
                path=directory/f'{mode_id}-{seed}.f64le';np.asarray(y,'<f8').tofile(path)
                row=dict(mode=mode_id,fixture_seed=seed,payload_bytes=maximum,
                    native_renderer_equal=True,native_pcm_sha256=hashlib.sha256(actual).hexdigest(),
                    capture=dict(path=str(path.resolve()),sha256=sha256(path),bytes=path.stat().st_size))
                bursts.append(row);lengths.append(len(y))
        finally:codec2.api.freedv_close(instance)
        modes.append(dict(id=mode_id,kind=inventory['kind'],bandwidth_hz=inventory['bandwidth_hz'],
            native_mode=mode.value,maximum_payload=maximum,
            repeats=1,repeat_delay=1,rate_ceiling_bps=min(32768,max(1,maximum*8*48000/min(lengths)))))
    result=dict(rig=rig('freedata'),calibration=CALIBRATION,modes=modes,bursts=bursts)
    write_receipt(directory/'tx.json',result)
    return result
