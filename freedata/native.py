# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native raw ARQ plus native RF callbacks; device streams replaced by PCM IPC.

TESTMODE is always false: upstream test queues bypass modulation and are never
used. Native timers/backoff/decoder threads retain wall time on this paced surface.
The receive fidelity probe separately owns decoder waits through freedata.rx.
"""
import base64
import os
from pathlib import Path
import queue
import random
import shutil
import sys
import threading
from types import SimpleNamespace, ModuleType
import numpy as np


class Native:
    def __init__(self, source, artifact, call, bandwidth, *, runtime=None, seed=934):
        self.runtime = runtime
        self.threading = runtime.threading if runtime else threading
        self.queue = runtime.queue if runtime else queue
        self.seed = seed
        np.random.seed(seed); random.seed(seed)
        sys.path.insert(0,str(source))
        import structlog
        structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
        # Refuse every PortAudio entry before importing the native RF module.
        # The native DSP/callback code remains intact; no device library starts.
        device=ModuleType('sounddevice');device._initialized=False
        device.PortAudioError=PermissionError
        def refused(name):raise PermissionError('physical audio service forbidden: '+name)
        device.__getattr__=refused
        sys.modules['sounddevice']=device
        from freedata_server import constants, codec2
        from freedata_server.config import CONFIG
        from freedata_server.state_manager import StateManager
        from freedata_server.event_manager import EventManager
        from freedata_server.modem import RF
        from freedata_server.frame_dispatcher import DISPATCHER
        # No server/context startup: that starts discovery, sockets and services.
        ctx=SimpleNamespace(TESTMODE=False,constants=constants,radio_manager=None,
                            socket_interface_manager=None,p2p_data_queue=self.queue.Queue())
        self.ctx=ctx;self.command_threads=[];self.command_bytes=0
        for name in ('state_queue','modem_events','modem_fft','modem_service','audio_rx_queue'):
            setattr(ctx,name,self.queue.Queue())
        config=Path.cwd()/'station.ini';shutil.copy2(Path(source)/'freedata_server/config.ini.example',config)
        os.environ['FREEDATA_CONFIG']=str(config)
        os.environ['FREEDATA_DATABASE']=str(Path.cwd()/'station.db')
        ctx.config_manager=CONFIG(ctx,str(config));ctx.config_manager.read()
        cfg=ctx.config_manager.config
        cfg['STATION'].update(mycall=call,myssid=0,ssid_list=[0],enable_explorer=False,enable_stats=False)
        cfg['MODEM'].update(maximum_bandwidth=bandwidth,enable_morse_identifier=False,tx_delay=0)
        cfg['SOCKET_INTERFACE']['enable']=False
        cfg['MESSAGES']['enable_auto_repeat']=False
        cfg['EXP']['enable_vhf']=False
        ctx.state_manager=StateManager(ctx.state_queue)
        ctx.event_manager=EventManager(ctx,[ctx.modem_events])
        ctx.rf_modem=RF(ctx)
        rf=ctx.rf_modem
        rf.resampler=codec2.resampler()
        rf.sd_output_stream=SimpleNamespace(blocksize=2400)
        self.stream=SimpleNamespace(active=True)
        rf.demodulator.start(self.stream)
        self.dispatcher=DISPATCHER(ctx)
        # Keep the native start() target, with a handle for probe shutdown/join.
        self.dispatcher_thread=self.threading.Thread(target=self.dispatcher.worker_receive,
            name='Receive Worker',daemon=True)
        self.dispatcher_thread.start()
        self.tx=np.zeros(0,dtype='<i2');self.playback_pending=False
        self.sample=0

    def command(self,data):raise ValueError('raw-ARQ has no TNC command stream')

    def send(self,data,target=None):
        from freedata_server.command_arq_raw import ARQRawCommand
        if not isinstance(data,bytes) or not 0<len(data)<=65536:raise ValueError('bounded raw object required')
        if any(t.is_alive() for t in self.command_threads) or self.ctx.state_manager.check_if_running_arq_session():
            return dict(native_admitted=False,host_ack=False,offered_bytes=len(data),reason_code='message-session-busy')
        # Preserve the native command and base64 decoding, type=raw means OFF.
        command=ARQRawCommand(self.ctx,dict(dxcall=target,data=base64.b64encode(data).decode(),type='raw'))
        self.command_bytes=len(data)
        t=self.threading.Thread(target=command.run,daemon=True);self.command_threads=[t];t.start()
        return dict(native_admitted=None,host_ack=True,offered_bytes=len(data),
                    reason_code='asynchronous-whole-object-admission',sample=self.sample)

    def step(self,bus):
        rf=self.ctx.rf_modem
        if not np.isfinite(bus).all():raise ValueError('nonfinite PCM')
        rx=np.clip(np.rint(np.asarray(bus)*32768),-32768,32767).astype('<i2')
        # Native callback receives 50 ms output blocks. A block is retired only
        # on the following boundary, after its final 480-sample bus partition.
        if not len(self.tx):
            out=np.zeros(2400,dtype='<i2')
            rf.sd_output_audio_callback(out,2400,None,None)
            self.tx=out
        out=self.tx[:480].copy();self.tx=self.tx[480:]
        rf.process_rx_audio_block(rx)
        self.sample+=480
        # Drain non-protocol display queues so headless observation is bounded.
        for q in (self.ctx.modem_fft,self.ctx.state_queue,self.ctx.audio_rx_queue):
            while not q.empty():q.get_nowait()
        return out.astype(float)/32768,self.poll()

    def poll(self):
        events=[];q=self.ctx.modem_events
        while not q.empty():
            event=q.get_nowait();events.append(dict(native_event=event))
            inbound=event.get('arq-transfer-inbound')
            if inbound and inbound.get('success') and inbound.get('data'):
                events.append(dict(data_hex=base64.b64decode(inbound['data']).hex()))
        return events

    def flow(self):
        state=self.ctx.state_manager;rf=self.ctx.rf_modem
        iss=list(state.arq_iss_sessions.values());irs=list(state.arq_irs_sessions.values())
        pending=sum(t.is_alive() for t in self.command_threads)
        command_bytes=self.command_bytes if pending else 0
        object_bytes=sum(len(s.data) for s in iss)
        return dict(command_pending=pending,command_bytes=command_bytes,
                    observed_pending_bytes=command_bytes+object_bytes,
                    host_free_objects=int(not pending and not state.check_if_running_arq_session()),
                    max_object_bytes=65536,free_space_unit='whole-object-slot',
                    arq_objects=len(iss),arq_object_bytes=sum(len(s.data) for s in iss),
                    receive_objects=len(irs),receive_bytes=sum(getattr(s,'received_bytes',0) for s in irs),
                    receive_frames=rf.data_queue_received.qsize(),audio_blocks=rf.audio_out_queue.qsize(),
                    host_pending=None,host_free=None,native_storage_bound=None,
                    reason_code='whole-object-admission',throughput_eligible=False,
                    atomic_aggregate=False)

    def close(self):
        self.stream.active=False;self.ctx.rf_modem.demodulator.shutdown_flag.set();self.dispatcher.stop()
        if getattr(self,'receive_probe_decoder',None):self.receive_probe_decoder.close()
        # The supervisor retires all remaining native timer/decoder threads.
