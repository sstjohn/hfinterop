# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Paced native Mercury TNC/PCM endpoint. No frame exchange or clock claims."""
import ctypes as C
import errno
import numpy as np
from single_impl.audio import Convert, pcm16


class Native:
    def __init__(self, source, artifact, call, bandwidth):
        self.lib=C.CDLL(str(artifact),use_errno=True);self.up=Convert();self.down=Convert()
        lib=self.lib
        lib.hfi_init.restype=C.c_int
        lib.hfi_command.argtypes=[C.c_void_p,C.c_size_t]
        lib.hfi_send.argtypes=[C.c_void_p,C.c_size_t]
        lib.hfi_events.argtypes=[C.c_void_p,C.c_size_t];lib.hfi_events.restype=C.c_size_t
        lib.hfi_flow.argtypes=[C.POINTER(C.c_uint64)]
        lib.mercury_host_arq_read.argtypes=[C.c_void_p,C.c_size_t];lib.mercury_host_arq_read.restype=C.c_size_t
        lib.mercury_host_audio_exchange.argtypes=[C.c_void_p,C.c_void_p,C.c_size_t]
        if lib.hfi_init()!=0:raise RuntimeError('native Mercury init failed')
        self.command(f'MYCALL {call}\rBW{bandwidth}\rLISTEN ON\r'.encode())

    def command(self, data):
        if not isinstance(data,bytes) or len(data)>65536:raise ValueError('invalid command block')
        # Only the native TNC surface: reject hardware/config/tuning services.
        # Native parser receives the original CR bytes including fragments.
        self.lib.hfi_command(data,len(data))

    def send(self, data, target=None):
        if not 0<len(data)<=256:raise ValueError('Mercury host offer must be 1..256 bytes')
        C.set_errno(0)
        accepted=self.lib.hfi_send(data,len(data))==0
        error=C.get_errno() if not accepted else None
        return dict(host_ack=accepted,bus_accepted=accepted,native_admitted=None if accepted else False,offered_bytes=len(data),errno=error,
                    reason_code=('native-admission-transition-unobserved' if accepted else
                                 'native-bus-full' if error==errno.EAGAIN else 'native-host-offer-failed'))

    def step(self, bus):
        rx,clips=pcm16(self.down.down(bus));tx=np.zeros(len(rx),dtype='<i2')
        self.lib.mercury_host_audio_exchange(rx.ctypes.data,tx.ctypes.data,len(rx))
        return self.up.up(tx.astype(float)/32768),self.poll()

    def poll(self):
        out=C.create_string_buffer(65536)
        n=self.lib.hfi_events(out,len(out));events=[dict(native_tnc=line.decode('ascii',errors='replace')) for line in out.raw[:n].split(b'\r') if line]
        n=self.lib.mercury_host_arq_read(out,len(out))
        if n:events.append(dict(data_hex=out.raw[:n].hex()))
        return events

    def flow(self):
        x=(C.c_uint64*7)();self.lib.hfi_flow(x)
        return dict(host_pending=x[0],host_free=x[1],host_capacity=x[2],native_inflight=x[3],
                    carousel_active=bool(x[4]),carousel_storage=None,
                    bus_submitted_messages=x[5],bus_retired_messages=x[6],
                    observed_pending_bytes=x[0]+x[3],host_snapshot_atomic=False,reason_code='carousel-storage-unobserved',
                    native_admission='bus acknowledgement only; ring/carousel admission not attributed to an offer',
                    atomic_aggregate=False,throughput_eligible=False)

    def close(self):self.lib.hfi_shutdown()
