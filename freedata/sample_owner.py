# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native raw-message sessions under a bounded stream reservation owner."""
import base64
import numpy as np
from freedata.flow import ObjectQueue
from freedata.native import Native
from freedata.sample_runtime import Runtime, RATE
from throughput_workload import HIGH

STAGES = ('COMPLETE', 'TX-COMPLETE', 'RX', 'HOST', 'TIMERS')


class Owner:
    def __init__(self, source, artifact, call, bandwidth, seed, *, calibrated=False):
        self.runtime = Runtime(seed); self.runtime.install()
        self.native = Native(source, artifact, call, bandwidth, runtime=self.runtime, seed=seed)
        self.queue = ObjectQueue(object_size=HIGH, storage_bound=65536, max_objects=4)
        self.events = []; self.admissions = []; self.active = None; self.command = None
        self.remote = None; self.closing = False; self.flush = False
        self.sample = 0; self.stage_index = -1; self.pulled = 0
        self.tx = np.empty(0, dtype='<i2'); self.rx = np.empty(0, dtype='<i2')
        self.calibrated = calibrated; self.tx_shape = None
        self.sessions = 0; self.retirements = 0
        state = self.native.ctx.state_manager
        register, remove = state.register_arq_iss_session, state.remove_arq_iss_session
        def admitted(session):
            if self.active is None: raise ValueError('unsolicited native sending session')
            token, data = self.active
            if bytes(session.data) != data: raise ValueError('raw native admission changed bytes')
            result = register(session)
            if not result: raise ValueError('native session registration refused')
            # Native ISS owns the complete immutable retry object from registration.
            self.queue.admit(token); self.queue.frame(token)
            self.admissions.append(dict(sample=self.sample, bytes=len(data)))
            self.events.append(dict(event='OBJECT-ADMITTED',sample=self.sample,token=token,bytes=len(data),session_id=session.id))
            self.sessions += 1
            return result
        def retired(session_id):
            session = state.arq_iss_sessions.get(session_id)
            result = remove(session_id)
            if session is not None and session_id not in state.arq_iss_sessions:
                if self.active is None: raise ValueError('native retirement without object')
                token, data = self.active
                self.queue.release(token); self.active = None; self.retirements += 1
                self.events.append(dict(event='OBJECT-RETIRED',sample=self.sample,token=token,bytes=len(data),session_id=session_id))
            return result
        state.register_arq_iss_session = admitted; state.remove_arq_iss_session = retired
        rf = self.native.ctx.rf_modem
        render, enqueue = rf.modulator.create_burst, rf.enqueue_audio_out
        def burst(mode, repeats, repeat_delay, frames):
            pcm = render(mode, repeats, repeat_delay, frames)
            self.tx_shape = dict(mode=mode.value if hasattr(mode,'value') else mode,
                                 repeats=repeats,repeat_delay=repeat_delay,payload_bytes=len(frames))
            return pcm
        def audio(samples):
            if self.tx_shape is None: raise ValueError('unmarked native transmission')
            self.events.append(dict(event='NATIVE-TX',sample=self.sample,shape=self.tx_shape))
            if calibrated:
                from freedata.tx import calibrate
                samples = calibrate(samples)
            return enqueue(samples)
        rf.modulator.create_burst = burst; rf.enqueue_audio_out = audio
        # Run the native raw-session housekeeping function at its native 10 s
        # cadence. GUI, database message delivery, beacons and network services
        # are separate application surfaces and are never started here.
        from freedata_server.schedule_manager import ScheduleManager
        manager = ScheduleManager(self.native.ctx)
        def housekeeping():
            self.runtime.threading.Event().wait(.1)
            while True:
                manager.update_transmission_state()
                self.runtime.threading.Event().wait(10)
        self.runtime.threading.Thread(target=housekeeping,daemon=True).start()
        self.runtime.run_ready(0)

    def offer(self, data):
        if self.closing: raise ValueError('host admission after cutoff')
        return self.queue.offer(data)

    def start_object(self):
        if self.remote is None or self.active is not None: return
        if self.command is not None and self.command.is_alive(): return
        item = self.queue.next_object(flush=self.flush or self.closing)
        if item is None: return
        from freedata_server.command_arq_raw import ARQRawCommand
        token, data = item; self.active = item
        command = ARQRawCommand(self.native.ctx,dict(dxcall=self.remote,
            data=base64.b64encode(data).decode(),type='raw'))
        def run():
            result = command.run()
            if result is False:
                # Native failure is an outcome; reservations remain accounted.
                self.events.append(dict(event='MESSAGE-FAILED',sample=self.sample,token=token))
        self.command = self.runtime.threading.Thread(target=run,daemon=True)
        self.command.start()

    def control(self, command, remote=None):
        if command == 'START':
            if self.remote is not None: raise ValueError('message stream already started')
            self.remote = remote
        elif command == 'DRAIN': self.closing = True
        elif command == 'FLUSH': self.flush = True
        else: raise ValueError('unsupported message-stream command')

    def stage(self, stage, sample, pcm=None):
        index = STAGES.index(stage)
        if stage == 'COMPLETE':
            if self.stage_index not in (-1,4) or sample != self.sample+self.pulled:
                raise ValueError('noncontiguous native sample interval')
            self.sample = sample; self.native.sample = sample; self.runtime.sample = sample
            self.stage_index = -1; self.pulled = 0
        if index != self.stage_index+1: raise ValueError('native stage order differs')
        self.stage_index = index
        rf = self.native.ctx.rf_modem
        if stage == 'TX-COMPLETE' and not len(self.tx) and sample % 2400 == 0:
            # Invoke the native callback only after the previous entire output
            # block has played. It owns native transmitting_event retirement.
            out = np.zeros(2400,dtype='<i2'); rf.sd_output_audio_callback(out,2400,None,None)
            self.tx = out
        if stage == 'RX':
            pcm = np.asarray(pcm,dtype=float)
            if not np.isfinite(pcm).all(): raise ValueError('nonfinite PCM')
            self.rx = np.concatenate((self.rx,np.clip(np.rint(pcm*32768),-32768,32767).astype('<i2')))
            while len(self.rx) >= 480:
                block,self.rx = self.rx[:480],self.rx[480:]
                rf.process_rx_audio_block(block)
        if stage == 'HOST': self.start_object()
        if stage == 'TIMERS': self.runtime.run_ready(sample)
        # Bounded non-protocol display observations, never admission credit.
        for q in (self.native.ctx.modem_fft,self.native.ctx.state_queue,self.native.ctx.audio_rx_queue):
            while not q.empty(): q.get_nowait()
        events = self.events; self.events = []
        events += [dict(sample=sample,**e) for e in self.native.poll()]
        return events

    def barrier(self):
        if self.stage_index != 4: raise ValueError('barrier before TIMERS')
        deadlines = [self.sample+len(self.tx), ((self.sample//480)+1)*480]
        native = self.runtime.next_sample()
        if native is not None: deadlines.append(native)
        return dict(sample=self.sample,next_sample=min(deadlines))

    def pull(self, count, sample):
        if sample != self.sample or self.stage_index != 4 or self.pulled or not 0<count<=len(self.tx):
            raise ValueError('invalid native TX partition')
        out,self.tx = self.tx[:count],self.tx[count:]
        self.pulled = count
        return out.astype(float)/32768

    def flow(self):
        q = self.queue.snapshot()
        return q | dict(sample=self.sample,native_free=min(HIGH-q['host_pending'],65536-q['storage_bytes']),
                        encoded_storage=self.storage(),sessions=self.sessions,retirements=self.retirements,
                        # Current local idleness, not a persistent disconnect.
                        drained=self.closing and not q['storage_bytes'] and self.active is None
                        and not (self.command is not None and self.command.is_alive())
                        and not self.native.ctx.state_manager.isTransmitting()
                        and not any(s.state.name not in ('ENDED','FAILED','ABORTED')
                                    for s in self.native.ctx.state_manager.arq_irs_sessions.values()))

    def storage(self):
        # Aggregate process allocation is independently capped by RLIMIT_AS in
        # the worker; the application queue's 64 KiB bound is separate.
        return 2*1024**3

    def drain_admissions(self):
        rows,self.admissions = self.admissions,[]
        return rows

    def close(self):
        self.native.stream.active = False
        self.native.ctx.rf_modem.demodulator.shutdown_flag.set()
        self.native.dispatcher.stop()
        self.runtime.close()
