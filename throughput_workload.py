# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded payload generation, prefix verification and saturation-feeder/2."""
import hashlib
import importlib
from channel_rng import canonical
from interop_metrics import diagnose, first_difference

CHUNK, HIGH = 256, 16384
# Historical reference for diagnostic comparisons; never gates admission.
LOW = 8192


class Payload:
    def __init__(self, direction, size, generation=0):
        if direction not in ('A','B') or size <= 0: raise ValueError('invalid payload')
        self.direction,self.size,self.generation=direction,size,generation

    def read(self, offset, count):
        if offset < 0 or count < 0 or offset+count > self.size: raise ValueError('payload range')
        out=bytearray()
        if offset < 256:
            prefix=bytes(range(256)) if self.direction=='A' else bytes(reversed(range(256)))
            n=min(count,256-offset);out.extend(prefix[offset:offset+n]);offset+=n;count-=n
        while count:
            counter,skip=divmod(offset-256,32)
            block=hashlib.sha256(canonical(dict(generator='hfinterop.payload/1',direction=self.direction,
                                                generation=self.generation,counter=counter))).digest()
            n=min(count,32-skip);out.extend(block[skip:skip+n]);offset+=n;count-=n
        return bytes(out)

    def sha256(self):
        h=hashlib.sha256()
        for offset in range(0,self.size,256): h.update(self.read(offset,min(256,self.size-offset)))
        return h.hexdigest()


class PrefixCheck:
    def __init__(self, payload):
        self.payload=payload;self.received=self.correct=0
        self.integrity_failure=False;self.first_sample=self.last_sample=self.completion_sample=self.first_difference=self.longest_gap=None

    @property
    def complete(self): return self.correct==self.payload.size and not self.integrity_failure

    def accept(self, blob, sample):
        if len(blob)>65536: raise ValueError('receive checking buffer exceeds 64 KiB')
        if blob:
            if self.first_sample is None:self.first_sample=sample
            elif sample>self.last_sample:self.longest_gap=max(self.longest_gap or 0,sample-self.last_sample)
            self.last_sample=sample
        n=min(len(blob),max(0,self.payload.size-self.received))
        expected=self.payload.read(min(self.received,self.payload.size),n)
        first=first_difference(expected,blob)
        if not self.integrity_failure:self.correct+=n if first is None else first
        if first is not None and self.first_difference is None:self.first_difference=self.received+first
        self.received+=len(blob)
        self.integrity_failure |= first is not None
        if self.complete and self.completion_sample is None:self.completion_sample=sample

    def diagnosis(self, *, start, end, closed, misdelivered=None):
        return diagnose(self.payload.size,self.received,self.first_difference,start=start,
                        last_progress=self.last_sample,end=end,closed=closed,longest_gap=self.longest_gap,misdelivered=misdelivered)

    def metrics(self, offered, end, budget, first_accepted=None, last_accepted=None):
        # Same formulas as interop_metrics.transfer, using a verified prefix counter.
        duration=self.completion_sample-offered if self.complete and self.completion_sample>offered else None
        return dict(success=bool(duration),integrity_failure=self.integrity_failure,expected_bytes=self.payload.size,
                    received_bytes=self.received,unique_correct_bytes=self.correct,offered_sample=offered,
                    first_accepted_sample=first_accepted,last_accepted_sample=last_accepted,
                    admission_unavailable_reason=None if first_accepted is not None else 'no native admissions',
                    first_delivery_sample=self.first_sample,time_to_deliver_samples=duration,
                    time_to_deliver_unavailable_reason=None if duration else 'transfer did not complete correctly',
                    completion_sample=self.completion_sample if duration else None,observed_until_sample=end,
                    completion_conditioned_goodput_bps=self.correct*8*48000/duration if duration else None,
                    budget_goodput_bps=self.correct*8*48000/budget,observation_budget_samples=budget)


class NativeCredit:
    """Keep the framed frontier across retries, using native queue retirement.

    A frame-size observation is a lower bound on retained ARQ bytes. Cumulative
    native admissions minus aggregate queued bytes measures ACKs or explicit
    releases; only that native reduction can retire the framed frontier.
    """
    def __init__(self):
        self.admitted = self.retired = self.framed = 0

    def observe(self, state):
        pending, arq, admitted = (state[k] for k in ('host_pending', 'native_arq', 'admitted'))
        reserved = state.get('host_reserved', 0)
        total = pending - reserved + arq
        retired = admitted - total
        if min(pending-reserved, reserved, arq, retired) < 0 or admitted < self.admitted or retired < self.retired:
            raise ValueError('inconsistent native queue accounting')
        self.admitted, self.retired = admitted, retired
        self.framed = max(self.framed, admitted - pending + reserved, retired)
        return state | dict(host_pending=admitted-self.framed+reserved,
                            native_arq=self.framed-retired)


class Feeder:
    """Aggregate host-pending credit excludes unacknowledged native ARQ storage.

    The endpoint returns *native* accepted bytes, never socket-write bytes. A
    partial offer is retried only at its suffix. Native storage has a separate
    fixed bound. An unavailable or stale snapshot is an infrastructure error.
    """
    def __init__(self,payload,endpoint,emit,*,native_bound,high=HIGH,chunk=CHUNK,whole=False):
        self.payload,self.endpoint,self.emit,self.high,self.chunk,self.whole=payload,endpoint,emit,high,chunk,whole
        self.native_bound=native_bound;self.offered=0;self.unaccepted=b''
        self.sequence=0;self.max_host_pending=self.max_generated=0
        self.first_admission=self.last_admission=None;self.blocked_stages=0
        self.max_native_storage=self.max_encoded_storage=0
        self.deferred = []
        self.queued_bytes = 0
        self.reserved = []
        self.reserved_bytes = 0

    def stage(self,at,*,deadline):
        if at>=deadline:return
        if self.deferred:raise ValueError('previous HOST admissions not settled')
        state=self.endpoint.snapshot(at)
        def validate(state):
            if state['sample']!=at:raise ValueError('stale native free-space observation')
            if not 0<=state['native_arq']<=self.native_bound:raise ValueError('native ARQ storage bound exceeded')
            storage=state['host_pending']+state['native_arq']
            if storage>self.native_bound:raise ValueError('native storage bound exceeded')
            self.max_native_storage=max(self.max_native_storage,storage)
            self.max_encoded_storage=max(self.max_encoded_storage,state.get('encoded_storage',0))
            pending=state['host_pending']+len(self.unaccepted)
            if not 0<=pending<=self.high or state['native_free']<0:raise ValueError('host credit overrun')
            self.max_host_pending=max(self.max_host_pending,pending)
            return pending
        pending=validate(state)
        self.emit(dict(event='FLOW-OBSERVATION',**state))
        # Inline parsers may frame bytes during offers. HIGH limits pending
        # credit, not bytes offered per HOST: keep topping up after framing.
        # The independent storage bound caps even a synchronously draining kit.
        budget = self.native_bound
        while budget > 0:
            offset=self.offered+self.queued_bytes+self.reserved_bytes
            if offset==self.payload.size:break
            n=min(self.chunk,self.payload.size-offset,self.high-state['host_pending'],budget)
            if not self.unaccepted:
                if not n or self.whole and n<self.chunk:break
                if state['native_free']<n:self.blocked_stages+=1;break
                self.unaccepted=self.payload.read(offset,n)
                self.max_generated=max(self.max_generated,len(self.unaccepted))
                validate(state)  # reserve before host input
            if state['native_free']<len(self.unaccepted):self.blocked_stages+=1;break
            self.emit(dict(event='HOST-OFFER',sample=at,sequence=self.sequence,offset=offset,bytes=len(self.unaccepted)))
            reply=self.endpoint.offer(self.unaccepted,offset,at)
            accepted=reply['accepted']
            queued=bool(reply.get('queued'))
            reserved=bool(reply.get('reserved'))
            if reserved and (queued or accepted):raise ValueError('reservation claims native admission')
            if queued and accepted:raise ValueError('queued offer claims native admission')
            if self.deferred and accepted:raise ValueError('mixed queued and inline admission')
            if not 0<=accepted<=len(self.unaccepted):raise ValueError('invalid native admission count')
            if reply['host_ack_sample']!=at:raise ValueError('host acknowledgement sample differs')
            self.emit(dict(event='HOST-ACK',sample=at,sequence=self.sequence,offset=offset))
            if accepted:
                if reply['admission_sample']!=at:raise ValueError('retrospective native admission')
                self.emit(dict(event='NATIVE-ADMISSION',sample=at,sequence=self.sequence,offset=offset,bytes=accepted))
                if self.first_admission is None:self.first_admission=at
                self.last_admission=at
            progress=len(self.unaccepted) if queued or reserved else accepted
            if reserved:
                self.reserved.append([at,self.sequence,offset,progress])
                self.reserved_bytes+=progress
                self.unaccepted=b''
            elif queued:
                self.deferred.append((at,self.sequence,offset,progress))
                self.queued_bytes+=progress
                self.unaccepted=b''  # Endpoint now owns this reservation.
            else:
                self.offered+=accepted;self.unaccepted=self.unaccepted[accepted:]
            self.sequence+=1
            previous=state
            state=self.endpoint.snapshot(at);pending=validate(state)
            if (queued or reserved) and state.get('host_reserved',0)-previous.get('host_reserved',0)!=progress:
                raise ValueError('queued offer missing native host reservation')
            budget -= progress
            if not progress:self.blocked_stages+=1;break

    def settle(self, at):
        """Confirm the bounded HOST batch after this sample's native step."""
        if hasattr(self.endpoint, 'drain_admissions'):
            for admission in self.endpoint.drain_admissions(at):
                count, stamp = admission['bytes'], admission['sample']
                if type(count) is not int or not 0<count<=self.reserved_bytes or not 0<=stamp<=at:
                    raise ValueError('invalid asynchronous native admission')
                if self.last_admission is not None and stamp<self.last_admission:
                    raise ValueError('nonmonotone native admission')
                while count:
                    offered_at,sequence,offset,size=self.reserved[0]
                    if stamp<offered_at:raise ValueError('native admission predates reservation')
                    n=min(count,size)
                    self.emit(dict(event='NATIVE-ADMISSION',sample=stamp,sequence=sequence,offset=offset,bytes=n))
                    if self.first_admission is None:self.first_admission=stamp
                    self.last_admission=stamp
                    self.offered+=n;self.reserved_bytes-=n;count-=n
                    if n==size:self.reserved.pop(0)
                    else:self.reserved[0]=[offered_at,sequence,offset+n,size-n]
        if not self.deferred:return
        reply = self.endpoint.settle_offer(at)
        accepted = reply['accepted']
        if (any(stamp != at for stamp,_,_,_ in self.deferred)
                or reply['admission_sample'] != at or accepted != self.queued_bytes):
            raise ValueError('combined native admission differs from queued offers')
        for stamp,sequence,offset,count in self.deferred:
            self.emit(dict(event='NATIVE-ADMISSION',sample=at,sequence=sequence,offset=offset,bytes=count))
        if self.first_admission is None:self.first_admission=at
        self.last_admission=at
        self.offered+=accepted;self.queued_bytes=0;self.deferred=[]

    def receipt(self):
        return dict(policy='saturation-feeder/2',host_credit='host-pending-excludes-native-arq/1',
                    chunk_bytes=self.chunk,high_watermark=self.high,low_watermark_reference=LOW,refill='every-HOST',
                    offered_bytes=self.offered,unsettled_reserved_bytes=self.queued_bytes+self.reserved_bytes,
                    max_host_pending_bytes=self.max_host_pending,
                    max_generated_bytes=self.max_generated,native_storage_bound=self.native_bound,
                    max_native_storage_bytes=self.max_native_storage,max_encoded_storage_bytes=self.max_encoded_storage,
                    blocked_stages=self.blocked_stages,first_admission=self.first_admission,last_admission=self.last_admission)


def admitted(cell, side):
    """The endpoint's TX admission on a throughput cell; None on a contact cell, which has none."""
    admissions = cell['resolved'].get('throughput_admissions') or (None, None)
    return admissions[0 if side == 'A' else 1]


class UncoveredTxShape(Exception):
    """A native TX shape outside the endpoint's stated inventory; its own outcome, never a channel fault."""
    def __init__(self, kit, shape):
        super().__init__(f'uncovered native {kit} TX shape: {shape}')
        self.shape = shape


def stated_tx(kit, cell, side):
    """The admission whose TX shapes bound this endpoint: the throughput cell's own, else the kit's qualification.

    A build states no TX inventory of its own, so without either the endpoint refuses to run."""
    admission = admitted(cell, side)
    if admission:
        return admission
    from single_impl.sources import cache
    if not (cache()/kit/'throughput-qualified.json').exists():
        raise ValueError(f'{kit} has no stated native TX inventory; qualify the build before its endpoint transmits')
    return importlib.import_module(kit+'.qualification').validate()[1]['admissions'][str(cell['bandwidth_hz'])]
