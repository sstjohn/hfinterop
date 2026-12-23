# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Serial sample-clock runner with shared channels and result formats."""
from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import re
import resource
import select
import struct
import subprocess
import sys
import time
from interop_ipc import retire_process, wait_unreaped, parent_death, defer_termination, child_signals, cancellation

import numpy as np

from interop_connection import connected_fields, is_connected_report
from interop_channel import ChannelSpec, Duplex, spec_from_dict
from interop_kit import CAPS, sha256 as file_digest
from interop_metrics import transfer, unavailable
from interop_sweep import RATE, canonical, digest, exclusive_json, payload, event_journal_bytes, pair_labels, warm_seconds
from sweep_backends import revalidate

BLOCK = 480


def blackout_overlap(previous, current, *, outstanding):
    return current-previous if outstanding else 0


def read_exact(stream, count, deadline):
    chunks = []
    while count:
        left = deadline-time.monotonic()
        if left <= 0 or not select.select([stream], [], [], max(0, left))[0]:
            raise TimeoutError('adapter IPC watchdog')
        data = os.read(stream.fileno(), count)
        if not data:
            raise EOFError('adapter ended inside response')
        count -= len(data)
        chunks.append(data)
    return b''.join(chunks)


def write_all(stream, data, deadline):
    view = memoryview(data)
    while view:
        left = deadline-time.monotonic()
        if left <= 0 or not select.select([], [stream], [], max(0, left))[1]:
            raise TimeoutError('adapter input backpressure watchdog')
        try:
            n = os.write(stream.fileno(), view)
        except BlockingIOError:
            continue
        view = view[n:]


def canonical_delivery_events(events):
    """One byte-stream delivery per completed request, independent of read splits.

    Command and data sockets have no shared wire ordering. Preserve status order,
    then report the complete delivered bytes before acknowledging the boundary.
    Never merge across requests, even when stages share the same sample stamp.
    """
    status, acknowledgements, data = [], [], bytearray()
    for event in events:
        event = event.removeprefix('CMD:')
        if event.startswith('DATA:'):
            data.extend(bytes.fromhex(event[5:]))
        elif event.startswith(('STAGE-ACK ', 'HOST-ACK ', 'BARRIER-ACK ')):
            acknowledgements.append(event)
        else:
            status.append(event)
    return status + (['DATA:'+data.hex()] if data else []) + acknowledgements




class ProcessEndpoint:
    """Bounded private pipes, one owned process group, fresh per-station paths.

    Deterministic workers implement the staged-sample/1 pipe contract.
    Combined STEP adapters remain outside deterministic sweep comparisons.
    """
    def __init__(self, descriptor, cell, side, root, emit):
        self.descriptor, self.cell, self.side, self.emit = descriptor, cell, side, emit
        self.now = self.sequence = self.host_sequence = 0
        self.next_event = None
        self.response_events = []
        self.got = bytearray()
        self.connected_sample = self.disconnected_sample = None
        self.connected_report = None
        self.negotiated_bandwidth = None
        self.terminal_type = None
        self.own_group = os.environ.get('HFINTEROP_GROUP_WORKER') != '1'
        self.closed = self._closed = False
        self.cleanup_result = None
        self.cleanup_status = 'ok'
        self.first_delivery_sample = None
        self.host_pipe = descriptor['worker']['kind'] == 'native-host-pipe'
        self.call = 'N0CALL' if side == 'A' else 'N1CALL'
        self.remote = 'N1CALL' if side == 'A' else 'N0CALL'
        self.config = root/side
        self.config.mkdir()
        for name in ('home', 'config', 'cache', 'scratch'):
            (self.config/name).mkdir()
        controls = cell['resolved']['native_controls']
        worker = descriptor['worker']
        if worker['kind'] in ('native-pipe', 'native-host-pipe', 'staged-pipe'):
            if 'argv' in worker:
                mapping = dict(bandwidth_hz=str(cell['bandwidth_hz']), call=self.call, remote=self.remote,
                               registered=str(controls['registered']).lower(), compression=controls['compression'])
                argv = [s.format_map(mapping) for s in worker['argv']]
            else:
                argv = [worker['probe'], 'station', str(cell['bandwidth_hz']), self.call, self.remote,
                        str(controls['registered']).lower(), controls['compression']]
        else:
            raise ValueError('unsupported endpoint worker contract')
        # Explicit runtime selection is inherited; station configuration is not.
        env = {k: v for k, v in os.environ.items() if k.startswith(('HFMODEM_', 'HFINTEROP_')) or k in ('PATH', 'LANG', 'SYSTEMROOT', 'PYTHONHASHSEED')}
        env.update(HOME=str(self.config/'home'), XDG_CONFIG_HOME=str(self.config/'config'),
                   XDG_CACHE_HOME=str(self.config/'cache'), TMPDIR=str(self.config/'scratch'),
                   NUMBA_CACHE_DIR=str(self.config/'cache'), NUMBA_NUM_THREADS='1', RAYON_NUM_THREADS='1', **{k: '1' for k in CAPS})
        env.update(worker.get('environment', {}))
        # Resolve kit cache in parent, so fresh runtime cache paths cannot change
        # the selected build. Native-pipe workers need no kit-cache access.
        self.timeout = min(600. if worker.get('cold_compile') else 30., cell['resolved']['deadlines']['wall_seconds'])
        parent = os.getpid()
        self.process = None
        try:
            with defer_termination() as previous:
                def limits():
                    parent_death(parent)
                    bound = cell['resolved'].get('workload', {}).get('journal_bytes', 8*1024*1024)
                    resource.setrlimit(resource.RLIMIT_FSIZE, (bound, bound))
                    child_signals(previous)
                with (self.config/'adapter.log').open('xb') as log:
                    self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                        cwd=self.config/'scratch', env=env, bufsize=0, close_fds=True,
                        start_new_session=self.own_group, preexec_fn=limits)
                os.set_blocking(self.process.stdin.fileno(), False)
                exclusive_json(self.config/'process.json', dict(pid=self.process.pid, process_group=os.getpgid(self.process.pid),
                    start_identity=process_identity(self.process.pid), argv=argv, parent_pid=os.getpid(), thread_caps={k: env[k] for k in CAPS}))
        except BaseException as exc:
            if self.process is not None:
                self.close()
                exc.cleanup_status = self.cleanup_status
            raise

    def exchange(self, command, samples, reply_samples):
        deadline = time.monotonic()+self.timeout
        packet = command.encode('ascii')+b'\n'
        if samples is not None:
            packet += np.asarray(samples, '<f8').tobytes()
        write_all(self.process.stdin, packet, deadline)
        count, = struct.unpack('<I', read_exact(self.process.stdout, 4, deadline))
        if count > 1048576:
            raise ValueError('oversized adapter event reply')
        events = read_exact(self.process.stdout, count, deadline).decode('utf-8').splitlines()
        pcm = read_exact(self.process.stdout, reply_samples*8, deadline) if reply_samples else b''
        return events, pcm

    def request(self, command, samples=None, at=None, reply_samples=0):
        if at is not None:
            self.now = at
        events, pcm = self.exchange(command, samples, reply_samples)
        events = canonical_delivery_events(events)
        self.response_events = events
        for event in events:
            self.emit(dict(sample=self.now, endpoint=self.side, sequence=self.sequence, event=event))
            self.sequence += 1
            if event.startswith('DATA:'):
                data = bytes.fromhex(event[5:])
                if data and self.first_delivery_sample is None:
                    self.first_delivery_sample = self.now
                self.got.extend(data)
                if len(self.got) > (65536 if 'workload' in self.cell['resolved'] else 2*1024*1024):
                    raise ValueError('unbounded application delivery')
            if is_connected_report(event):
                caller, answerer, bandwidth = connected_fields(event)
                expected_calls = ('N0CALL', 'N1CALL') if self.cell['caller'] == 'A' else ('N1CALL', 'N0CALL')
                if (caller, answerer) != expected_calls or bandwidth != self.cell['bandwidth_hz'] or self.connected_report is not None:
                    raise ValueError(f'connected calls/bandwidth mismatch: expected {self.call}/{self.remote} BW{self.cell["bandwidth_hz"]}, detected {caller}/{answerer} BW{bandwidth}; check station configuration')
                self.connected_sample = self.now
                self.connected_report = event
                self.negotiated_bandwidth = bandwidth
            if event in ('DISCONNECTED', 'Host(Disconnected)'):
                self.disconnected_sample = self.now
            if 'ARQTIMEOUT' in event or 'ARQ TIMEOUT' in event or event == 'Host(TimedOut)':
                self.terminal_type = 'arq-timeout'
            elif event.startswith('ABORT'):
                self.terminal_type = 'protocol-abort'
        if reply_samples:
            return np.frombuffer(pcm, '<f8').copy()

    def command(self, command, at):
        self.emit(dict(sample=at, endpoint=self.side, sequence=self.sequence, event='HOST-INPUT', host_sequence=self.host_sequence, command=command))
        self.sequence += 1
        if self.host_pipe:
            if command == 'CONNECT':
                command = f'CONNECT {self.call} {self.remote}'
            command = 'DATA '+command[5:] if command.startswith('SEND ') else 'HOST '+command
        sequence = self.host_sequence
        self.host_sequence += 1
        self.request(f'HOST {at} {sequence} {command}', at=at)
        if f'HOST-ACK {at} {sequence}' not in self.response_events:
            raise ValueError('missing host admission/continuation acknowledgement')

    def stage(self, stage, at, samples=None):
        count = len(samples) if samples is not None else 0
        self.request(f'STAGE {at} {stage} {count}', samples, at=at)
        if f'STAGE-ACK {at} {stage}' not in self.response_events:
            raise ValueError('missing stage continuation acknowledgement')

    def barrier(self, at):
        self.request(f'BARRIER {at}', at=at)
        acknowledgements = [e.split() for e in self.response_events if e.startswith('BARRIER-ACK ')]
        if len(acknowledgements) != 1 or len(acknowledgements[0]) != 3 or acknowledgements[0][1] != str(at):
            raise ValueError('missing or mismatched sample barrier')
        value = acknowledgements[0][2]
        self.next_event = None if value == 'none' else int(value)
        if self.next_event is not None and (self.next_event < at or
                self.next_event == at and not self.descriptor['worker'].get('same_sample_rounds')):
            raise ValueError('barrier left work due at the current sample')

    def pull_tx(self, count, at):
        return self.request(f'TX {at} {count}', at=at, reply_samples=count)

    @defer_termination()
    def close(self):
        from interop_ipc import OwnedPipes
        # Retain the common pipe owner's result even after an earlier IPC failure.
        self._closed = self.closed
        result = OwnedPipes.close(self)
        self.closed = self._closed
        return result


class ArdopEndpoint:
    """Adapt native ARDOP JSON stages to the sample clock, channel and measurements."""
    sample_quantum = 4
    host_pipe = False

    def __init__(self, descriptor, cell, side, root, emit):
        from ardop.pair import Endpoint
        self.burst = cell['protocol'] == 'ardop-burst'
        seed = int(digest([cell['channel']['root_seed_hex'], cell['replicate'], side])[:12], 16) if self.burst else None
        calibration = descriptor.get('calibration')
        from ardop.pep import is_pep
        if is_pep(calibration) and calibration['setting_hz'] != cell['bandwidth_hz']:
            raise ValueError('setting gain bandwidth differs')
        self.native = Endpoint(descriptor['source_receipt'], side, root, seed, calibration=calibration)
        try:
            process = self.native.process.p
            exclusive_json(root/side/'process.json', dict(pid=process.pid,process_group=os.getpgid(process.pid),
                start_identity=process_identity(process.pid),parent_pid=os.getpid()))
        except BaseException as exc:
            try:
                self.native.process.close()
                exc.cleanup_status = 'ok'
            except Exception:
                exc.cleanup_status = 'failed'
            raise

        self.cell,self.side,self.emit=cell,side,emit
        self.call='N0CALL' if side=='A' else 'N1CALL'
        self.remote='N1CALL' if side=='A' else 'N0CALL'
        self.native.expected_remote = self.remote
        self.native.expected_bandwidth = min(cell['bandwidth_hz'], 2000) if self.burst else cell['bandwidth_hz']
        self.now=self.sequence=self.host_sequence=0
        self.next_event=None;self.got=self.native.got
        self.connected_sample=self.disconnected_sample=self.first_delivery_sample=None
        self.connected_report=self.terminal_type=self.burst_width=None
        self.cleanup_status='ok';self.closed=False
        self.initial_commands=(f'MYCALL {self.call}','PROTOCOLMODE ARQ','LISTEN TRUE',
                               f'ARQBW {cell["bandwidth_hz"]}FORCED','ARQTIMEOUT 120')
        if self.burst:
            from ardop.burst import station_commands
            self.initial_commands=tuple(station_commands(cell['a' if side=='A' else 'b'],self.call,cell['bandwidth_hz']))

    def request(self, req, samples=None, size=0):
        raw=b'' if samples is None else np.asarray(samples,'<f8').tobytes()
        reply,pcm=self.native.process.request(req,raw,size=size)
        if reply['at']!=self.now:raise ValueError('ARDOP reply sample differs')
        before=len(self.got)
        self.native.handle(reply)
        for event in reply['events']:
            self.emit(dict(sample=self.now,endpoint=self.side,sequence=self.sequence,event=event))
            self.sequence+=1
            if is_connected_report(event):
                fields=event.split()
                if len(fields)!=4 or fields[2]!=self.remote or int(fields[3])!=self.native.expected_bandwidth:
                    raise ValueError('ARDOP connected report lacks expected remote/bandwidth')
                self.connected_report=event
                if not self.burst:self.connected_sample=self.now
            if self.burst and event.startswith('CMD STATUS BURST-STREAM CONNECTED '):self.connected_sample=self.now
            if self.burst and event.startswith('CMD BW '):
                self.burst_width=event[7:]
                if self.connected_sample is not None and self.burst_width!=str(self.cell['bandwidth_hz']):
                    raise ValueError('ARDOP Burst width differs from the cell')
            if event=='CMD DISCONNECTED' and self.connected_sample is not None:
                self.disconnected_sample=self.now
            if 'TIMEOUT' in event.upper() or 'TIMED OUT' in event.upper():
                # Configuration replies such as ARQTIMEOUT are not terminal events.
                if not event.startswith('CMD ARQTIMEOUT '):self.terminal_type='arq-timeout'
            if event.startswith('FAULT '):raise ValueError(event)
        for admission in reply.get('host_admissions',[]):
            self.emit(dict(sample=self.now,endpoint=self.side,event='HOST-ADMISSION',admission=admission))
        if len(self.got)>before and self.first_delivery_sample is None:
            if self.burst and self.burst_width!=str(self.cell['bandwidth_hz']):
                raise ValueError('ARDOP Burst stream delivered without the cell width reported')
            self.first_delivery_sample=self.now
        if 'workload' in self.cell['resolved']:
            for items in (self.native.events,self.native.admissions,self.native.inputs,self.native.deliveries,self.native.monitor):items.clear()
            if len(self.got)>65536:raise ValueError('receive checking buffer exceeds 64 KiB')
        if self.native.clips:raise ValueError('native RX saturation')
        return reply,pcm

    def command(self, command, at):
        from ardop.host import encode_data
        if command=='CONNECT':command=f"{self.cell['resolved']['native_controls'].get('call','ARQCALL')} {self.remote} 5"
        if command.startswith('SEND '):kind,blob='data',encode_data(bytes.fromhex(command[5:]),'to-modem')
        else:kind,blob='command',(command+'\r').encode('ascii')
        item=dict(at=at,seq=self.host_sequence,kind=kind,hex=blob.hex())
        self.emit(dict(sample=at,endpoint=self.side,event='HOST-INPUT',host_sequence=self.host_sequence,command=command))
        self.host_sequence+=1
        reply,_=self.request(dict(op='host',at=at,host=[item]))
        if reply.get('ack')!=dict(op='host',at=at,seq=item['seq']):raise ValueError('missing ARDOP host offer acknowledgement')

    def stage(self, stage, at, samples=None):
        self.now=at
        reply,_=self.request(dict(op='stage',stage=stage,at=at,n=len(samples) if samples is not None else 0),samples)
        if reply.get('ack')!=dict(op='stage',at=at,stage=stage):raise ValueError('missing ARDOP stage acknowledgement')

    def barrier(self, at):
        reply,_=self.request(dict(op='sync',at=at))
        if reply.get('ack')!=dict(op='sync',at=at):raise ValueError('missing ARDOP sample barrier')
        self.next_event=reply.get('next_boundary')
        if self.next_event is not None and (self.next_event<=at or self.next_event%4):
            raise ValueError('ARDOP barrier left invalid or due work')

    def pull_tx(self, count, at):
        _,pcm=self.request(dict(op='pull',n=count),size=count*8)
        x=np.frombuffer(pcm,'<f8').copy()
        if not np.isfinite(x).all():raise ValueError('nonfinite ARDOP TX')
        return x

    @defer_termination()
    def close(self):
        if self.closed:return
        self.closed=True
        try:self.native.process.close()
        except (OSError,subprocess.TimeoutExpired,RuntimeError):self.cleanup_status='failed'
        finally:
            if getattr(self.native.process, 'cleanup_status', 'ok') != 'ok':
                self.cleanup_status='failed'


class SampleClock:
    """Stage barriers, absolute host stamps and bounded event-split intervals.

    Workers drain continuations before acknowledging each stage. TIMERS drains
    due timers by stable ID, including timers created by earlier stages. Barrier
    replies declare the earliest pending native event (including TX completion).
    Shared before_host/after_host hooks bracket each settling round; endpoint
    hooks refill before admission and settle after that endpoint's barrier.
    """
    def __init__(self, endpoints, channels, check=lambda: None, record=lambda *args: None,
                 begin_interval=lambda: None, before_endpoint_host=lambda endpoint, at: None,
                 after_round=lambda endpoint, at: None):
        self.endpoints = {side: endpoints[side] for side in ('A', 'B')}
        self.channels, self.check, self.record = channels, check, record
        self.begin_interval = begin_interval
        self.before_host = self.after_host = lambda: None
        self.before_endpoint_host, self.after_round = before_endpoint_host, after_round
        self.now = 0
        self.host = []
        self.sequences = dict(A=0, B=0)
        self.begun = self.finished = False
        if getattr(channels.ab,'clock_enabled',False):
            for side,endpoint in self.endpoints.items():
                if not callable(getattr(endpoint,'bind_sample_clock',None)):
                    raise ValueError('adapter lacks station-clock/1 mapping')
                endpoint.bind_sample_clock(channels.ab.clock_a if side=='A' else channels.ab.clock_b)
        self.quantum = max(getattr(e, 'sample_quantum', 1) for e in self.endpoints.values())
        for side, endpoint in self.endpoints.items():
            for command in getattr(endpoint, 'initial_commands', ()):
                self.command(side, command, 0)
            if getattr(endpoint, 'host_pipe', False):
                controls = endpoint.cell['resolved']['native_controls']
                for command in ('VERSION', f'MYCALL {endpoint.call}', f'BW{endpoint.cell["bandwidth_hz"]}',
                                f'COMPRESSION {controls["compression"]}', 'LISTEN ON'):
                    self.command(side, command, 0)

    def command(self, side, command, at):
        if at % self.quantum:
            raise ValueError('host stamp is outside native sample resolution')
        if at < self.now or (at == self.now and self.finished):
            raise ValueError('host input arrived after its admission stage')
        self.host.append((at, side, self.sequences[side], command))
        self.sequences[side] += 1

    def boundary(self, heard):
        terminal = None
        for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
            for side, endpoint in self.endpoints.items():
                endpoint.stage(stage, self.now, heard[side] if stage == 'RX' else None)
                try:
                    self.check()
                except ProtocolEnd as exc:
                    # Both endpoints must consume this interval before teardown
                    # can admit commands or use their next-event barriers.
                    if terminal is None: terminal = exc
        self.finished = False
        if terminal is not None: raise terminal

    def finish(self):
        if not self.begun:
            self.boundary({s: np.empty(0) for s in self.endpoints})
            self.begun = True
        if self.finished:
            return
        terminal = None
        def check():
            nonlocal terminal
            try:
                self.check()
            except ProtocolEnd as exc:
                if terminal is None: terminal = exc
        pending = []
        for at, side, sequence, command in sorted(self.host):
            if at == self.now:
                self.endpoints[side].command(command, at)
                check()
            else:
                pending.append((at, side, sequence, command))
        self.host = pending
        # WHY: finish native acknowledgements after a terminal, but skip the hooks:
        # feeding/settling can record new admissions, and drain completion must not
        # turn a failed round into an orderly session close.
        active = list(self.endpoints.values())
        for settling_round in range(64):
            if terminal is None: self.before_host()
            for endpoint in active:
                # Refill at every admission, including continuations at now.
                if terminal is None: self.before_endpoint_host(endpoint, self.now)
                if getattr(endpoint, 'descriptor', {}).get('worker', {}).get('host_stage'):
                    endpoint.stage('HOST', self.now)
                    check()
            for endpoint in active:
                endpoint.stage('TIMERS', self.now)
                check()
            for endpoint in active:
                endpoint.barrier(self.now)
                check()
                # Combined-step admissions are available only after TIMERS.
                if terminal is None: self.after_round(endpoint, self.now)
            if terminal is None: self.after_host()
            if any(e.next_event is not None and e.next_event < self.now for e in active):
                raise ValueError('barrier left an event in the past')
            active = [e for e in active if e.next_event == self.now]
            if not active or terminal is not None:
                if active and terminal is not None and any(
                        not e.descriptor['worker'].get('same_sample_rounds') for e in active):
                    raise ValueError('barrier left a due event')
                self.finished = True
                if terminal is not None: raise terminal
                return
            if any(not e.descriptor['worker'].get('same_sample_rounds') for e in active):
                raise ValueError('barrier left a due event')
            # Native follow-on work at this sample is another ordered admission,
            # with no time advance, duplicate PCM, or duplicate host command.
            for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                for endpoint in active:
                    endpoint.stage(stage, self.now, np.empty(0) if stage == 'RX' else None)
                    check()
        raise ValueError('same-sample continuations did not quiesce')

    def step(self, limit):
        self.finish()
        boundaries = [self.now+BLOCK, limit]
        boundaries += [e.next_event for e in self.endpoints.values() if e.next_event is not None]
        boundaries += [h[0] for h in self.host]
        boundaries += [edge for c in (self.channels.ab, self.channels.ba)
                       for interval in c.spec.blackouts for edge in interval if edge > self.now]
        # Native 12 kHz seams resolve four bus samples at a time. The channel
        # still applies blackout masks at their exact absolute bus samples.
        end = min(((edge+self.quantum-1)//self.quantum)*self.quantum for edge in boundaries)
        if end <= self.now:
            raise ValueError('clock must advance within its horizon')
        self.begin_interval()
        count = end-self.now
        clocked=getattr(self.channels.ab,'clock_enabled',False)
        counts=[self.channels.ab.input_count(count),self.channels.ba.input_count(count)] if clocked else [count,count]
        a, b = [endpoint.pull_tx(n, self.now) for endpoint,n in zip((self.endpoints[s] for s in ('A', 'B')),counts)]
        self.check()
        heard_a, heard_b = self.channels.advance(a, b, bus_count=count) if clocked else self.channels.advance(a, b)
        self.now = end
        self.record(a, b, heard_a, heard_b, end)
        self.boundary(dict(A=heard_a, B=heard_b))
        return a, b, heard_a, heard_b


class ProtocolEnd(Exception):
    def __init__(self, kind, sample, stage):
        self.kind, self.sample, self.stage = kind, sample, stage


def base_row(cell, validation):
    row = dict(schema='hfinterop.observation/1', protocol=cell['protocol'], caller=cell['caller'],
                a=cell['a'], b=cell['b'], self_control=cell['self_control'], bandwidth_hz=cell['bandwidth_hz'],
                scenario=cell['scenario'], surfaces=[e['surface'] for e in cell['resolved']['endpoints']],
                source_receipts=[e['source_receipt'] for e in cell['resolved']['endpoints']],
                calibration=[e['calibration'] for e in cell['resolved']['endpoints']],
                condition=cell, simulator_validation_sha256=validation, valid_protocol_observation=False,
                protocol_outcome=None, infrastructure_status='ok', cleanup_status='ok',
                coverage='unexercised', connection_attempted=False, connected=False,
                connect_latency_samples=None, connect_latency_unavailable_reason='both endpoints have not confirmed the expected session',
                connected_samples={'A': None, 'B': None}, negotiated_bandwidth_hz=None,
                time_policy='sample-time; wall watchdog does not advance protocol',
                session_replay=dict(status='unverified', reason='channel replay does not establish adapter scheduling fidelity'),
                transfers=[], useful_bits=0, observation_samples=cell['resolved']['observation_samples'],
                termination=None, terminal_sample=None, termination_stage=None,
                retries={d: {k: unavailable('adapter does not expose a defined complete counter') for k in
                             ('connect_request_repeats', 'data_retransmissions', 'partial_frame_repeats', 'gearshift_retries')}
                         for d in ('A->B', 'B->A')})

    if cell['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4'):
        row.update(pair_labels(cell), setting_identity=cell['resolved']['setting_identity'])
        evidence = [a.get('evidence', {}).get('replay') if a else None
                    for a in cell['resolved'].get('throughput_admissions', [])]
        if len(evidence) == 2 and all(evidence):
            row['session_replay'] = dict(status='receipt-bound', endpoint_evidence=evidence)
    if cell['channel']['schema']=='hfinterop.channel/2':
        from propagation import checked_conditions
        row.update(schema='hfinterop.throughput-observation/2' if 'workload' in cell['resolved'] else 'hfinterop.observation/2',propagation_conditions=checked_conditions(cell),
                   simulator_validation_unavailable_reason='cell has not executed with validation evidence' if validation is None else None)
    return row


def execute(cell, directory, validation, *, finalize=None):
    # The transition starts only after observation ends. Keep cleanup, accounting
    # and durable publication together while allowing cancellation during work.
    with ExitStack() as transition:
        row = execute_observation(cell, directory, validation, transition)
        if finalize is not None:
            finalize(row)
        return row


def execute_observation(cell, directory, validation, transition):
    if 'workload' in cell['resolved']:
        from throughput_runner import observe
        return observe(cell, directory, validation)
    row = base_row(cell, validation)
    if cell['capability']['status'] != 'ready':
        row.update(infrastructure_status='not-applicable', reason=cell['capability']['reason'])
        return row
    try:
        revalidate(cell)
    except (ValueError, RuntimeError, OSError) as exc:
        row.update(infrastructure_status='preflight-mismatch', reason=str(exc))
        return row
    if cell['protocol'] != 'bench-fixture' and any(
            e['worker'].get('clock_contract') != 'staged-sample/1' for e in cell['resolved']['endpoints']):
        row.update(infrastructure_status='not-applicable', reason='adapter lacks staged sample barriers; paced STEP is excluded from deterministic sweeps')
        return row
    channels = Duplex(spec_from_dict(cell['channel']), spec_from_dict(cell['reverse_channel']) if cell['reverse_channel'] else None,
                      staged=cell['protocol'] != 'bench-fixture')
    started, now, phase = time.monotonic(), 0, 'initialization'
    expected = {'A': bytearray(), 'B': bytearray()}
    endpoints, streams = {}, {}
    deadlines = cell['resolved']['deadlines']
    last_delivery, connected_at = None, None
    active_transfer = None
    overlap = {d: 0 for d in ('A->B', 'B->A')}
    blackout_evidence = {d: [dict(start=a, restoration=b, overlap_samples=0, pending_at_restoration=False,
                                  delivered_after_restoration=False) for a, b in ch.spec.blackouts]
                         for d, ch in (('A->B', channels.ab), ('B->A', channels.ba))}
    event_bytes = 0
    journal_limit = event_journal_bytes(cell)
    with ExitStack() as resources:
        journal = resources.enter_context((directory/'events.jsonl').open('xb'))
        def emit(event):
            nonlocal event_bytes
            data = canonical(event)+b'\n'
            event_bytes += len(data)
            if event_bytes > journal_limit:
                raise ValueError('event journal exceeds reserved bound')
            journal.write(data)
        for key in ('tx-a', 'tx-b', 'rx-a', 'rx-b'):
            streams[key] = resources.enter_context((directory/(key+'.f64le')).open('xb'))
        try:
            if cell['protocol'] == 'bench-fixture':
                for _ in range(300):
                    heard_a, heard_b = channels.receive()
                    t = np.arange(now, now+BLOCK)/RATE
                    a, b = .12*np.sqrt(2)*np.cos(2*np.pi*1200*t), .12*np.sqrt(2)*np.cos(2*np.pi*1700*t)
                    channels.transmit(a, b)
                    for key, x in zip(streams, (a, b, heard_a, heard_b)):
                        streams[key].write(x.astype('<f8').tobytes())
                    now += BLOCK
                row.update(infrastructure_status='not-applicable', reason='signal fixture has no protocol or application observations', coverage='exercised')
            else:
                for side, descriptor in zip(('A', 'B'), cell['resolved']['endpoints']):
                    endpoint_type = ArdopEndpoint if descriptor['worker']['kind'] == 'ardop-pipe' else ProcessEndpoint
                    if descriptor['worker']['kind']=='mercury-sample-ipc':
                        from mercury.endpoint import Endpoint
                        endpoint_type=Endpoint
                    elif descriptor['worker'].get('protocol') == 'pactor':
                        from shrike.endpoint import Endpoint
                        endpoint_type = Endpoint
                    with defer_termination():
                        endpoints[side] = endpoint_type(descriptor, cell, side, directory, emit)
                        resources.callback(endpoints[side].close)

                def check():
                    for side, endpoint in endpoints.items():
                        if not bytes(expected[side]).startswith(bytes(endpoint.got)):
                            raise ProtocolEnd('integrity-failure', now, phase)
                    for endpoint in endpoints.values():
                        if endpoint.terminal_type:
                            raise ProtocolEnd(endpoint.terminal_type, now, phase)
                    if phase not in ('initialization', 'close', 'post-close') and any(e.disconnected_sample is not None for e in endpoints.values()):
                        raise ProtocolEnd('unexpected-disconnect', now, phase)

                def record(a, b, heard_a, heard_b, end):
                    nonlocal now
                    now = end
                    for key, x in zip(streams, (a, b, heard_a, heard_b)):
                        streams[key].write(x.astype('<f8').tobytes())
                    for direction, channel in (('A->B', channels.ab), ('B->A', channels.ba)):
                        previous, outstanding = before[direction]
                        delta = blackout_overlap(previous, channel.blackout_signal_samples, outstanding=outstanding)
                        overlap[direction] += delta
                        for evidence in blackout_evidence[direction]:
                            if evidence['start'] < end <= evidence['restoration']:
                                evidence['overlap_samples'] += delta
                            if end == evidence['restoration']:
                                evidence['pending_at_restoration'] = outstanding
                                evidence['pending_bytes'] = len(expected[direction[-1]])

                before = {}
                def begin_interval():
                    before.update({d: (ch.blackout_signal_samples, len(endpoints[d[-1]].got) < len(expected[d[-1]]))
                                   for d, ch in (('A->B', channels.ab), ('B->A', channels.ba))})
                clock = SampleClock(endpoints, channels, check, record, begin_interval)
                def step(limit=None):
                    if time.monotonic()-started >= deadlines['wall_seconds']:
                        raise TimeoutError('cell wall watchdog')
                    clock.step(min(limit if limit is not None else now+BLOCK, row['observation_samples']))

                def advance_until(end):
                    while now < end:
                        step(end)

                def wait(predicate, seconds):
                    end = now+round(seconds*RATE)
                    while not predicate():
                        if now >= end:
                            # Events due exactly at the budget boundary precede
                            # administrative censoring, including timer continuations.
                            clock.finish()
                            if predicate(): return
                            raise ProtocolEnd('administrative-deadline', now, phase)
                        step(end)

                advance_until(warm_seconds(cell['protocol'])*RATE)
                phase = 'connect'
                request_sample = now
                clock.command(cell['caller'], 'CONNECT', now)
                row['connection_attempted'] = True
                wait(lambda: all(e.connected_sample is not None for e in endpoints.values()), deadlines['connect_seconds'])
                connected_at = max(e.connected_sample for e in endpoints.values())
                row.update(connected=True, connected_samples={k: e.connected_sample for k, e in endpoints.items()},
                           connect_latency_samples=connected_at-request_sample, connect_latency_unavailable_reason=None,
                           negotiated_bandwidth_hz=cell['bandwidth_hz'])
                def host_boundary():
                    # Work caused by a completed timer stage enters the next
                    # sample's host stage, never a stage already acknowledged.
                    if clock.finished:
                        step(now+clock.quantum)

                pactor = cell['protocol'] in ('pactor1', 'pactor2', 'pactor3', 'pactor4')
                last_sender = cell['caller']
                for generation, size in enumerate(cell['resolved']['scenario']['lengths']):
                    for direction in cell['resolved']['directions']:
                        host_boundary()
                        sender, receiver = direction[0], direction[-1]
                        phase = 'delivery-'+direction
                        blob = payload(sender, size, generation)
                        offset = len(expected[receiver])
                        expected[receiver].extend(blob)
                        offered = now
                        active_transfer = dict(expected=blob, receiver=receiver, offset=offset, offered=offered, direction=direction)
                        endpoints[receiver].first_delivery_sample = None
                        chunk = cell['resolved']['native_controls']['host_chunk_bytes']
                        for start in range(0, len(blob), chunk):
                            clock.command(sender, 'SEND '+blob[start:start+chunk].hex(), now)
                        if pactor and sender != last_sender:
                            clock.command(last_sender, 'OVER', now)
                        last_sender = sender
                        wait(lambda: bytes(endpoints[receiver].got) == bytes(expected[receiver]), deadlines['transfer_seconds'])
                        if pactor and 'PACTOR-' + cell['protocol'][-1] not in endpoints[receiver].delivered_levels:
                            raise ProtocolEnd('requested-level-not-delivered', now, phase)
                        transfer_record = transfer(blob, endpoints[receiver].got[offset:], offered=offered, completed=now,
                                          end=now, budget=row['observation_samples'],
                                          first_delivered=endpoints[receiver].first_delivery_sample)
                        row['transfers'].append(dict(transfer_record, direction=direction, generation=generation))
                        for evidence in blackout_evidence[direction]:
                            if (evidence['pending_at_restoration'] and now > evidence['restoration']
                                    and offset < evidence.get('pending_bytes', 0)):
                                evidence['delivered_after_restoration'] = True
                        last_delivery, active_transfer = now, None
                    phase = 'idle'
                    advance_until(now+round(cell['resolved']['scenario']['idle_seconds']*RATE))
                host_boundary()
                phase = 'close'
                closer = last_sender if pactor else cell['caller']
                if pactor:
                    row['close_scenario'] = ('p1-late-idle-close' if cell['scenario'] == 'p1-late-idle-close'
                                             else 'acknowledged-close')
                clock.command(closer, 'DISCONNECT', now)
                wait(lambda: all(e.disconnected_sample is not None for e in endpoints.values()), deadlines['close_seconds'])
                phase = 'post-close'
                advance_until(now+5*RATE)
                clock.finish()
                check()
                row.update(valid_protocol_observation=True, protocol_outcome='delivery', termination='delivery',
                           terminal_sample=last_delivery, termination_stage='delivery', coverage='exercised', close_status='orderly')
                if pactor:
                    row['negotiated_bandwidth_hz'] = None
                    row['pactor_states'] = {s:e.pactor_state for s,e in endpoints.items()}
                    row['close_status'] = ('goodbye_acked' if endpoints[closer].pactor_state.get('goodbye_acked') else 'close-unconfirmed')
                    if row['close_status'] != 'goodbye_acked':
                        raise ProtocolEnd(row['close_status'], now, phase)
        except ProtocolEnd as exc:
            row.update(valid_protocol_observation=True, protocol_outcome=exc.kind, termination=exc.kind,
                       terminal_sample=exc.sample, termination_stage=exc.stage, coverage='exercised')
            if phase in ('close', 'post-close'):
                row['close_status'] = exc.kind
        except KeyboardInterrupt as exc:
            row.update(infrastructure_status='cancelled', reason='operator interruption',
                       cleanup_status=getattr(exc,'cleanup_status','ok'))
        except TimeoutError as exc:
            row.update(infrastructure_status='ipc-watchdog', reason=str(exc))
        except (EOFError, BrokenPipeError) as exc:
            row.update(infrastructure_status='adapter-crash', reason=str(exc))
        except Exception as exc:
            row.update(infrastructure_status='invalid-channel' if isinstance(exc, ValueError) else 'adapter-error', reason=str(exc),
                       cleanup_status=getattr(exc, 'cleanup_status', 'ok'))
        finally:
            transition.enter_context(defer_termination())
            if active_transfer and active_transfer['receiver'] in endpoints:
                t = active_transfer
                row['transfers'].append(dict(transfer(t['expected'], endpoints[t['receiver']].got[t['offset']:],
                                                       offered=t['offered'], completed=None, end=now,
                                                       budget=row['observation_samples']), direction=t['direction']))
            # Freeze the protocol observation before forced cleanup changes state.
            journal.write(canonical(dict(sample=now, event='OBSERVATION-END', termination=row['termination'], infrastructure_status=row['infrastructure_status']))+b'\n')
    from interop_ipc import worker_ok
    row['workers'] = {}
    for side, endpoint in endpoints.items():
        owner = endpoint if hasattr(endpoint, 'process') else endpoint.native.process
        process = endpoint.process if owner is endpoint else owner.p
        worker = dict(owner.cleanup_result or {})
        worker.update(returncode=process.returncode, cleanup_status=endpoint.cleanup_status)
        row['workers'][side] = worker
        if not worker_ok(worker) and row['infrastructure_status'] == 'ok':
            row.update(valid_protocol_observation=False, infrastructure_status='adapter-crash',
                       reason='worker exit or cleanup failed')
    row['cleanup_status'] = 'failed' if row['cleanup_status'] != 'ok' or any(e.cleanup_status != 'ok' for e in endpoints.values()) else 'ok'
    row['connected_samples'] = {side: endpoints[side].connected_sample if side in endpoints else None for side in ('A', 'B')}
    row['channels'] = {'A->B': channels.ab.receipt(), 'B->A': channels.ba.receipt()}
    row['blackout_overlap_samples'] = overlap
    row['blackout_recovery'] = blackout_evidence
    if any(ch.spec.blackouts for ch in (channels.ab, channels.ba)):
        row['coverage'] = 'exercised' if all(e['overlap_samples'] > 0 and e['pending_at_restoration'] and
            (row['protocol_outcome'] != 'delivery' or e['delivered_after_restoration'])
            for entries in blackout_evidence.values() for e in entries) else 'unexercised'
    if row['coverage'] == 'unexercised' and row['protocol_outcome'] == 'delivery':
        row.update(protocol_outcome='unexercised', termination='unexercised', terminal_sample=None)
    if not all(c['linear_valid'] for c in row['channels'].values()):
        row.update(valid_protocol_observation=False, infrastructure_status='invalid-channel', reason='clipping or nonfinite samples')
    row['useful_bits'] = 8*sum(t['unique_correct_bytes'] for t in row['transfers'])
    row.update(simulated_samples=now, total_scenario_samples=now, elapsed_wall_seconds=time.monotonic()-started,
               connection_to_delivery_samples=last_delivery-connected_at if last_delivery is not None and connected_at is not None else None,
               sample_counts={key: (directory/(key+'.f64le')).stat().st_size//8 for key in streams},
               artifacts={p.relative_to(directory).as_posix(): dict(bytes=p.stat().st_size, sha256=file_digest(p)) for p in directory.rglob('*') if p.is_file()})
    return row


def process_identity(pid):
    return subprocess.check_output(['ps', '-p', str(pid), '-o', 'lstart='], text=True).strip()


def run(store, validation):
    # One writer and one heavy cell at a time, including across resume invocations.
    with cancellation(), (store.root/'.run.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('run directory already has an active runner')
        for cell in store.plan['cells']:
            # Unsupported records are immutable and need not launch or reserve audio.
            if any(finalized and row.get('infrastructure_status') == 'not-applicable'
                   for _, row, finalized in store.verified_attempts(cell)):
                continue
            try:
                attempt = store.begin(cell)
            except OSError:
                break
            if attempt is None:
                continue
            try:
                result = execute(cell, attempt, validation, finalize=lambda row: store.finish(cell, attempt, row))
            except KeyboardInterrupt:
                if any(path == attempt and finalized for path, _, finalized in store.verified_attempts(cell)):
                    break
                result = base_row(cell, validation)
                result.update(infrastructure_status='cancelled',reason='operator interruption outside observation',cleanup_status='unknown')
                store.finish(cell, attempt, result)
            if result['infrastructure_status'] == 'cancelled':
                break
        report = store.export()
        print(json.dumps(report, sort_keys=True))
        return 0 if report['complete_matrix'] else 1
