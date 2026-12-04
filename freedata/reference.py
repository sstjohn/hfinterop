# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Independent codec2 API reference for native FreeDATA burst construction."""
import ctypes as C
import hashlib
import numpy as np


def vectors(ctx):
    from freedata_server import codec2
    from freedata_server.modulator import Modulator
    from freedata_server.command_arq_raw import ARQRawCommand
    from freedata_server.arq_data_type_handler import ARQDataTypeHandler, ARQ_SESSION_TYPES
    import base64
    api=codec2.api;mod=Modulator(ctx);rows=[]
    for mode in codec2.FREEDV_MODE:
        if mode.name=='data_vhf_1':continue
        instance=codec2.open_instance(mode.value)
        count=api.freedv_get_bits_per_modem_frame(instance)//8
        payload=bytes((i*73+29)%256 for i in range(count-2))
        crc=api.freedv_gen_crc16(payload,len(payload))&65535
        frame=payload+crc.to_bytes(2,'big')
        out=C.create_string_buffer(8000*120*2)
        expected=bytes(int(ctx.config_manager.config['MODEM']['tx_delay']*8)*2)
        api.freedv_rawdatapreambletx(instance,out)
        expected+=out.raw[:api.freedv_get_n_tx_preamble_modem_samples(instance)*2]
        api.freedv_rawdatatx(instance,out,(C.c_ubyte*len(frame)).from_buffer_copy(frame))
        expected+=out.raw[:api.freedv_get_n_tx_modem_samples(instance)*2]
        api.freedv_rawdatapostambletx(instance,out)
        expected+=out.raw[:api.freedv_get_n_tx_postamble_modem_samples(instance)*2]
        expected+=bytes(8*2)  # native repeat_delay=1 ms
        actual=mod.create_burst(mode,1,1,payload)
        rows.append(dict(mode=mode.name,mode_id=mode.value,native_sha256=hashlib.sha256(expected).hexdigest(),
                         adapter_sha256=hashlib.sha256(actual).hexdigest(),pcm_equal=actual==expected,
                         samples=len(actual)//2,payload_hex=frame.hex()))
        api.freedv_close(instance)
    data=bytes(range(256));params=dict(dxcall='W9BBB-0',data=base64.b64encode(data).decode(),type='raw')
    command=ARQRawCommand(ctx,params)
    prepared,type_byte=ARQDataTypeHandler(ctx).prepare(data,ARQ_SESSION_TYPES.raw)
    return dict(pcm=rows,host=dict(raw_equal=command.data==data and prepared==data,
                                 target=command.dxcall,compression='OFF',type_byte=type_byte.hex() if isinstance(type_byte,bytes) else type_byte))


def receive_probe(native, mode_id, *, silence=False, reference=False):
    """Separate-process native callback reference versus the real worker step.

    Observe decoded PHY frames before ARQ parsing; arbitrary vector bytes are
    not application messages. Neither path injects frames or bypasses RX DSP.
    """
    import time
    from freedata_server import codec2
    from freedata_server.modulator import Modulator
    rf=native.ctx.rf_modem
    if not getattr(native,'receive_probe_started',False):
        native.dispatcher.stop()
        time.sleep(1.1)  # Native dispatcher get() has a one-second timeout.
        native.receive_probe_started=True
    while not rf.data_queue_received.empty():rf.data_queue_received.get_nowait()
    mode=codec2.FREEDV_MODE(mode_id)
    rf.demodulator.set_decode_mode({mode_id:True})
    instance=codec2.open_instance(mode_id)
    count=codec2.api.freedv_get_bits_per_modem_frame(instance)//8
    codec2.api.freedv_close(instance)
    payload=bytes((i*73+29)%256 for i in range(count-2))
    burst=Modulator(native.ctx).create_burst(mode,1,1,payload)
    # Same finite 48 kHz input and two-second decoder tail in both processes.
    pcm=np.frombuffer(burst,dtype='<i2')
    pcm=np.pad(pcm,(0,(-len(pcm))%800+16000))
    bus=codec2.resampler().resample8_to_48(pcm)
    if silence:bus=np.zeros_like(bus)
    start=time.monotonic();block=4800 if reference else 480
    for offset in range(0,len(bus),block):
        delay=start+(offset+block)/48000-time.monotonic()
        if delay>0:time.sleep(delay)
        chunk=bus[offset:offset+block]
        if reference:
            # Independent native sounddevice callback/processing-worker entry.
            # Synchronously drain its queue, retaining native DSP and decoders.
            rf.sd_input_audio_callback(chunk,len(chunk),None,None)
            rf.process_rx_audio_block(rf.rx_audio_in_queue.get_nowait())
            for q in (native.ctx.modem_fft,native.ctx.state_queue,native.ctx.audio_rx_queue):
                while not q.empty():q.get_nowait()
        else:native.step(chunk.astype(float)/32768)
    time.sleep(.2)  # bounded asynchronous decoder drain, also on failure
    frames=[]
    while not rf.data_queue_received.empty():
        item=rf.data_queue_received.get_nowait()
        frames.append(dict(mode=item['mode_name'],hex=item['payload'].raw[:item['bytes_per_frame']].hex()))
    return dict(mode=mode.name,case='silence' if silence else 'burst',frames=frames,
                status='decoded' if frames else 'no-decode',input_sha256=hashlib.sha256(bus.tobytes()).hexdigest(),
                samples=len(bus),wall_seconds=time.monotonic()-start,
                path='native-callback' if reference else 'worker-step')
