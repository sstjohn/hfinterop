# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Candidate stage owner; not advertised to the common runner before qualification."""
import ctypes as C
import errno
import numpy as np
from mercury.native import Native
from mercury.flow import Accounting, FIELDS
from throughput_workload import HIGH
from single_impl.audio import Convert, pcm16

STAGES = ('COMPLETE', 'TX-COMPLETE', 'RX', 'HOST', 'TIMERS')
NONE = (1 << 64)-1


class Owner(Native):
    def __init__(self, artifact, call, bandwidth, *, calibrated=False):
        self.lib = C.CDLL(str(artifact), use_errno=True)
        self.up, self.down = Convert(), Convert()
        self.sample = self.end = 0
        self.phase = -1
        self.frozen = False
        self.host = []
        self.host_pending = False
        self.received_count = 0
        self.accounting = Accounting()
        lib = self.lib
        self.calibrated = calibrated
        if calibrated:
            lib.hfi_level_enable(1)
            lib.hfi_tx_event.argtypes=[C.POINTER(C.c_int)]
            for name in ('live','peak','limit','inventory_bytes'):
                getattr(lib,'hfi_storage_'+name).restype=C.c_uint64
        lib.hfi_sample_stage.argtypes = [C.c_uint64, C.c_int]
        lib.hfi_sample_push.argtypes = lib.hfi_sample_pull.argtypes = [C.c_void_p, C.c_size_t]
        lib.hfi_runtime_next.restype = lib.hfi_runtime_sample.restype = C.c_uint64
        lib.hfi_command.argtypes = lib.hfi_send.argtypes = [C.c_void_p, C.c_size_t]
        lib.hfi_sample_host.argtypes = [C.c_int, C.c_void_p, C.c_size_t]
        lib.hfi_sample_host_result.argtypes = [C.POINTER(C.c_int), C.POINTER(C.c_int)]
        lib.hfi_events.argtypes = [C.c_void_p, C.c_size_t]
        lib.hfi_events.restype = C.c_size_t
        lib.mercury_host_arq_read.argtypes = [C.c_void_p, C.c_size_t]
        lib.mercury_host_arq_read.restype = C.c_size_t
        lib.hfi_flow.argtypes = [C.POINTER(C.c_uint64)]
        lib.hfi_sample_flow.argtypes = [C.POINTER(C.c_uint64)]
        if lib.hfi_sample_init():
            raise RuntimeError('native sample candidate init failed')
        # Initialization uses the same parser, through the first HOST stage.
        self.host.append(('command', f'MYCALL {call}\rBW{bandwidth}\rLISTEN ON\r'.encode()))

    def queue(self, kind, data):
        if self.phase != 2 or self.frozen:
            raise ValueError('host work must be queued between RX and HOST')
        if kind not in ('command', 'send') or not isinstance(data, bytes):
            raise ValueError('invalid host work')
        if not 0 < len(data) <= (256 if kind == 'send' else 1024):
            raise ValueError('host work exceeds bound')
        if sum(len(p) for _, p in self.host)+len(data) > HIGH:
            raise ValueError('deferred host queue exceeds bound')
        if kind == 'send' and self.flow()['host_pending']+len(data) > HIGH:
            raise ValueError('aggregate host pending exceeds shared limit')
        self.host.append((kind, data))

    def flow(self):
        values = (C.c_uint64*len(FIELDS))()
        self.lib.hfi_sample_flow(values)
        result = self.accounting.observe(list(values), sample=self.sample,
            reserved=sum(len(data) for kind, data in self.host if kind == 'send'),
            command_bytes=sum(len(data) for kind, data in self.host if kind == 'command'))
        if getattr(self,'calibrated',False):
            result.update(encoded_storage=self.lib.hfi_storage_live(),
                native_heap_peak=self.lib.hfi_storage_peak(),native_heap_bound=self.lib.hfi_storage_limit(),
                allocation_inventory_bytes=self.lib.hfi_storage_inventory_bytes())
            if result['encoded_storage']>result['native_heap_bound']:
                raise ValueError('native heap bound exceeded')
        return result

    def poll(self):
        events=super().poll()
        if getattr(self,'calibrated',False):
            values=(C.c_int*6)()
            while self.lib.hfi_tx_event(values):
                events.append(dict(native_tx=dict(zip(('mode','prefix','frames','nav','pattern','geometry'),values))))
        elif hasattr(self.lib,'hfi_tx_event'):
            values=(C.c_int*6)()
            while self.lib.hfi_tx_event(values):pass
        return events

    def offer(self, data, at):
        """Synchronous native admission at HOST; no timer or PCM advancement."""
        if self.phase not in (2, 3) or at != self.sample or self.frozen:
            raise ValueError('native offer outside HOST boundary')
        if not isinstance(data, bytes) or not 0 < len(data) <= 256:
            raise ValueError('invalid native offer')
        before = self.flow()
        if self.host or before['native_free'] < len(data):
            return dict(accepted=0, host_ack_sample=at, admission_sample=None), []
        self.host.append(('send', data))
        events = self.stage(at, 'HOST')
        after = self.flow()
        accepted = after['admitted']-before['admitted']
        if accepted != len(data) or after['bus_pending'] or self.host:
            # Do not retry bytes already owned by the bus, or invent a past
            # admission stamp. This surface must prove inline ring admission.
            raise ValueError('native HOST offer did not settle inline')
        return dict(accepted=accepted, host_ack_sample=at, admission_sample=at), events

    def stage(self, at, name, bus=None):
        phase = STAGES.index(name)
        if (phase == 0 and (at != self.end or (self.phase != -1 and not self.frozen))
                or phase != 0 and (at != self.sample or
                    (phase != self.phase+1 and not phase == self.phase == 3))):
            raise ValueError('noncontiguous or out-of-order sample stage')
        if phase != 2 and bus is not None:
            raise ValueError('PCM is admitted only at RX')
        if phase == 2:
            x = np.asarray(bus, dtype=float)
            if x.ndim != 1 or len(x) != self.received_count or not np.isfinite(x).all():
                raise ValueError('RX partition differs from frozen TX interval')
        if phase == 0:
            self.sample = at
            self.frozen = False
        if phase == 2 and len(x):
            rx, clips = pcm16(self.down.down(x))
            self.lib.hfi_sample_push(rx.ctypes.data, len(rx))
        events = []
        self.lib.hfi_sample_stage(at, phase)
        if phase == 3:
            while self.host:
                kind, data = self.host[0]
                if not self.host_pending:
                    self.host_admitted_before = self.flow()['admitted']
                    if self.lib.hfi_sample_host(kind == 'send', data, len(data)):
                        raise RuntimeError('native HOST continuation refused work')
                    self.host_pending = True
                    self.lib.hfi_sample_stage(at, phase)
                result, error = C.c_int(), C.c_int()
                if not self.lib.hfi_sample_host_result(C.byref(result), C.byref(error)):
                    break  # The owned parser/send is parked; retain its FIFO bytes.
                self.host_pending = False
                self.host.pop(0)
                if kind == 'send':
                    accepted = result.value == 0
                    failure = None if accepted else error.value
                    admitted = self.flow()['admitted']-self.host_admitted_before
                    if admitted not in (0, len(data)) or admitted and not accepted:
                        raise ValueError('native offer admission attribution differs')
                    events.append(dict(host_offer=dict(
                        host_ack=accepted, bus_accepted=accepted,
                        native_admitted=admitted == len(data),
                        admission_sample=at if admitted else None,
                        offered_bytes=len(data), errno=failure,
                        reason_code=(None if admitted else 'native-admission-pending' if accepted else
                                     'native-bus-full' if failure == errno.EAGAIN else 'native-host-offer-failed'))))
        self.phase = phase
        events.extend(self.poll())
        return events

    def barrier(self):
        if self.phase != 4:
            raise ValueError('barrier before TIMERS')
        # Observation performs no dispatch and never retires native bytes.
        if self.lib.hfi_runtime_sample() != self.sample:
            raise RuntimeError('native sample owner differs')
        due = self.lib.hfi_runtime_next()
        return dict(sample=self.sample, next_sample=None if due == NONE else due,
                    live_continuations=self.lib.hfi_runtime_live(),
                    pending_host_bytes=sum(len(data) for _, data in self.host),
                    host_continuation_pending=self.host_pending)

    def pull(self, at, count):
        if (self.phase != 4 or self.frozen or at != self.sample
                or not 0 < count <= 480 or count % 6):
            raise ValueError('invalid frozen TX interval')
        due = self.barrier()['next_sample']
        if due is not None and at+count > due:
            raise ValueError('TX interval crosses native deadline')
        tx = np.zeros(count//6, dtype='<i2')
        self.lib.hfi_sample_pull(tx.ctypes.data, len(tx))
        pcm = self.up.up(tx.astype(float)/32768)
        self.end = at+count
        self.received_count = count
        self.frozen = True
        return pcm

    def close(self):
        # This candidate has no OS native threads. The worker owns all stacks,
        # queues and logical PTT and retires them together on process exit.
        pass
