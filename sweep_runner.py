# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Serial sample-clock runner with shared channels and result formats."""
from contextlib import ExitStack
import importlib
import json
import math
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time
from interop_ipc import HostSuspended, clock_offset, watchdog, retire_process, wait_unreaped, parent_death, defer_termination, child_signals, cancellation
import portable

import numpy as np

from interop_connection import connected_fields, is_connected_report
from interop_channel import ChannelSpec, Duplex, Keyed, Spans, read_source, spec_from_dict
from interop_kit import CAPS, sha256 as file_digest
from interop_metrics import first_difference, transfer, unavailable
from interop_sweep import RATE, DELIVERY_BYTES, canonical, digest, exclusive_json, payload, event_journal_bytes, pair_labels, require_filter, warm_seconds
from station_clock import RESAMPLER_DELAY
from sweep_backends import revalidate
from throughput_workload import UncoveredTxShape

BLOCK = 480
PACTOR = ('pactor1', 'pactor2', 'pactor3', 'pactor4')
# A synchronous ARQ peer replies to every packet, so its first reply after the close may be a routine
# acknowledgement; without decoding the protocol the bench names only what it saw.
LOST = ('confirmation-lost', 'reply-after-close-lost')


def blackout_overlap(previous, current, *, outstanding):
    return current-previous if outstanding else 0


def keyed_audio(spans, now):
    """A station's keyings as [first, last+1) of their nonzero TX samples."""
    hang = spans.rule.hang
    return [(a, b-hang) for a, b in spans.rows]+([(spans.open, now)] if spans.open is not None else [])


def channel_delay(channel):
    """Bus samples from a keying leaving its station to its main path reaching the blackout stage."""
    # Blackouts apply before the RX resampler, so only the TX resampler's delay counts.
    resampler = RESAMPLER_DELAY if getattr(channel, 'clock_enabled', False) else 0
    return ChannelSpec.first_path_delay_samples+(getattr(channel, 'path', None) or {}).get('delay_samples', 0)+resampler


def to_bus(channel, keying):
    """A keying in its station's own TX samples, on the bus timeline."""
    if not getattr(channel, 'clock_enabled', False):
        return list(keying)
    return [round(float(channel.tx_clock.time(i))*RATE) for i in keying]


def bus_keyings(channels, keyings, tx_at):
    """Each station's keyings on the bus, through the clock of the channel it transmits into."""
    return {s: [to_bus(ch, k) for k in keyed_audio(keyings[s], tx_at[s])] for s, ch in (('A', channels.ab), ('B', channels.ba))}


def close_status(status, found):
    """A close that either side did not complete in order is one-sided, whatever the closer reported."""
    if found and found['status'] in LOST and status in ('orderly', 'goodbye_acked') \
            and not all(found['orderly'].values()):
        return 'one-sided'
    return status


class DropConfirmation:
    """A declared close event: once the closer's first keying after the close command goes PTT off, zero
    the peer's next keying, PTT on to PTT off, where it enters the channel toward the closer. Blanking at
    the source removes every path and echo of it; the stations' own TX is recorded unchanged."""
    def __init__(self, channels):
        self.links = {'A': channels.ab, 'B': channels.ba}
        self.ptt = {s: Keyed() for s in 'AB'}
        self.was = {s: False for s in 'AB'}
        self.at = {s: 0 for s in 'AB'}
        self.closer = self.close_sample = self.rose = self.armed = self.start = self.end = None

    def close(self, closer, sample):
        self.closer, self.close_sample = closer, sample

    @property
    def peer(self):
        return 'B' if self.closer == 'A' else 'A'

    def bus(self, side, i):
        return to_bus(self.links[side], (i,))[0]

    def __call__(self, now, tx):
        edges = {}
        for side, x in zip('AB', tx):
            keyed = self.ptt[side].mask(x)
            before = np.r_[self.was[side], keyed[:-1]]
            edges[side] = (self.at[side], np.flatnonzero(keyed & ~before), np.flatnonzero(~keyed & before))
            self.was[side] = bool(keyed[-1]) if len(x) else self.was[side]
            self.at[side] += len(x)
        if self.close_sample is None or self.end is not None:
            return tx
        base, rises, falls = edges[self.closer]
        if self.armed is None:
            if self.rose is None and len(rises):
                self.rose = base+int(rises[0])
            after = [f for f in falls if self.rose is not None and base+f > self.rose]
            if after:
                self.armed = self.bus(self.closer, base+int(after[0]))
        if self.armed is None:
            return tx
        base, rises, falls = edges[self.peer]
        if self.start is None:
            later = [r for r in rises if self.bus(self.peer, base+r) >= self.armed]
            if not later:
                return tx
            self.start = base+int(later[0])
        lo = max(self.start-base, 0)
        stop = [int(f) for f in falls if base+f > self.start]
        hi = stop[0] if stop else len(tx['AB'.index(self.peer)])
        if stop:
            self.end = base+hi
        sent = list(tx)
        n = 'AB'.index(self.peer)
        sent[n] = np.array(tx[n], dtype=float)
        sent[n][lo:hi] = 0
        return sent

    def record(self):
        span = None if self.start is None else [self.start, self.end]
        return dict(kind='drop-confirmation/1', closer=self.closer, armed_sample=self.armed, blanked_tx=span,
                    blanked_bus=None if span is None else [None if i is None else self.bus(self.peer, i) for i in span])


def lost_close(keyings, blackouts, closer, close_sample, ends, confirmation=None, alternating=False):
    """The close as each side lived it when a blackout masks close keyings.

    keyings: side -> bus sample spans of its TX; blackouts: 'A->B' -> the TX samples whose main path a
    direction masks; ends: side -> session end sample. A keying is masked when a blackout covers all of it
    and heard when none touches it; a partly masked close keying leaves the close unidentified. The
    closer's peer confirms: with its last keying before its session end, or with `confirmation` when a close
    event aimed the mask at it; when keyings strictly alternate it is only the reply after the close. The
    confirmation is lost when it is masked, and the closer had neither ended
    nor heard an earlier peer keying after its own last one. A side's close is orderly when it heard the peer keying it
    waited on before its session ended: the confirmer, a peer keying after the close command; the closer, a
    peer keying after its own last one. None when no mask removes a close keying the other side needed.
    """
    peer = dict(A='B', B='A')
    x, y = peer[closer], closer
    def covered(side, k):
        return sum(max(0, min(b, k[1])-max(a, k[0])) for a, b in blackouts[f'{side}->{peer[side]}'])
    def masked(side, k):
        return covered(side, k) == k[1]-k[0]
    def before_end(side, k):
        return ends[side] is None or k[0] < ends[side]
    def unidentified(reason):
        return dict(status='unidentified', reason=reason)
    closing = {s: [k for k in keyings[s] if k[1] > close_sample] for s in 'AB'}
    if any(0 < covered(s, k) < k[1]-k[0] for s in 'AB' for k in closing[s]):
        return unidentified('keying partly masked')
    hit = [k for k in closing[x] if masked(x, k)]
    if confirmation is not None:
        final = confirmation
        if not masked(x, final):
            return None
    elif not hit:
        request = [k for k in closing[y] if before_end(y, k)]
        if closing[x] or not any(masked(y, k) for k in request):
            return None
        if not all(masked(y, k) for k in request):
            return unidentified(f'{x} never keys after the close command')
        return dict(status='request-lost', closer=y, close_sample=close_sample,
                    request_keyings=[list(k) for k in request], session_end=dict(ends))
    elif any(k[0] < close_sample for k in hit):
        return unidentified(f'{x} keys across the close command')
    elif ends[x] is None:
        return unidentified(f'{x} reported no session end')
    else:
        sent = [k for k in keyings[x] if k[0] < ends[x]]
        final = sent[-1] if sent else None
        if final is None or not masked(x, final):
            return unidentified(f'{x} keys after its session end') if any(k[0] >= ends[x] for k in hit) else None
    if ends[y] is not None and ends[y] <= final[0]:
        return None
    waited = [k for k in keyings[y] if k[0] < final[0]]
    if any(not masked(x, k) and close_sample <= k[0] < final[0] and (not waited or k[0] > waited[-1][0])
           for k in keyings[x]):
        return None
    if any(k[0] >= final[1] and before_end(y, k) and not masked(x, k) and
           not any(final[0] < j[0] < k[0] for j in keyings[y]) for k in keyings[x]):
        return unidentified('peer keyed again unprompted')
    reclose = [k for k in keyings[y] if k[0] > final[0] and before_end(y, k)]
    answers = [k for k in keyings[x] if reclose and k[0] >= reclose[0][1]]
    own = [k for k in keyings[y] if before_end(y, k)]
    orderly = {x: any(not masked(y, k) and close_sample <= k[0] < final[0] for k in keyings[y]),
               y: ends[y] is not None and bool(own) and
                  any(not masked(x, k) and own[-1][0] < k[0] < ends[y] for k in keyings[x])}
    return dict(status='reply-after-close-lost' if alternating else 'confirmation-lost', closer=y, close_sample=close_sample, confirmer=x, waiting=y,
                confirmation=list(final), reclose_keyings=[list(k) for k in reclose],
                answer_keyings=[list(k) for k in answers], session_end=dict(ends),
                end_gap_samples=None if None in ends.values() else ends[y]-ends[x], orderly=orderly)


def read_exact(stream, count, deadline):
    chunks, offset = [], clock_offset()
    while count:
        left = deadline-time.monotonic()
        data = portable.read_some(stream, count, left) if left > 0 else None
        if data is None:
            raise watchdog('adapter IPC watchdog', offset, deadline)
        if not data:
            raise EOFError('adapter ended inside response')
        count -= len(data)
        chunks.append(data)
    return b''.join(chunks)


def write_all(stream, data, deadline):
    view, offset = memoryview(data), clock_offset()
    while view:
        left = deadline-time.monotonic()
        if left <= 0 or not portable.writable(stream, max(0, left)):
            raise watchdog('adapter input backpressure watchdog', offset, deadline)
        try:
            n = os.write(stream.fileno(), view)
        except BlockingIOError:
            portable.pipe_full()
            continue
        if not n:
            portable.pipe_full()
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




def transmit_level(event):
    """An adapter's TX-LEVEL event, sent after a burst: its native level, the drive gain and the level sent."""
    _, start, samples, peak, rms, gain, levelled = event.split()
    return dict(start_sample=int(start), samples=int(samples), native_peak=float(peak),
                native_active_rms=float(rms), gain=float(gain), levelled_active_rms=float(levelled))


def worker_environment(worker, config):
    """A station's environment under config's home, config, cache and scratch directories.

    Explicit runtime selection is inherited, unless the worker declares all it needs in
    its environment; station configuration never is."""
    inherited = () if worker.get('environment_only') else ('HFMODEM_', 'HFINTEROP_')
    env = {k: v for k, v in os.environ.items() if inherited and k.startswith(inherited) or k in ('PATH', 'LANG', 'SYSTEMROOT', 'PYTHONHASHSEED')}
    env.update(HOME=str(config/'home'), XDG_CONFIG_HOME=str(config/'config'),
               XDG_CACHE_HOME=str(config/'cache'), TMPDIR=str(config/'scratch'),
               NUMBA_CACHE_DIR=str(config/'cache'), NUMBA_NUM_THREADS='1', RAYON_NUM_THREADS='1', **{k: '1' for k in CAPS})
    env.update(worker.get('environment', {}))
    return env


def effective_snr(levels, cell):
    """Each burst's SNR at the receiver: the channel's SNR is set against 0.12 RMS, so a burst sent
    at another active RMS lands that many dB off it. None on a channel without noise, or behind a
    rig front end, which changes the level on the air."""
    channels = {'A': cell['channel'], 'B': cell['reverse_channel'] or cell['channel']}
    for side, bursts in levels.items():
        channel = channels[side]
        for burst in bursts:
            burst['effective_snr_db'] = (channel['snr_db']+20*math.log10(burst['levelled_active_rms']/.12)
                                         if 'front_end' not in cell and channel.get('noise_enabled', True)
                                         and burst['levelled_active_rms'] > 0 else None)
    return levels


def transmit_findings(levels):
    """Bursts whose native PCM reached full scale before levelling hid it."""
    return [dict(finding='native-pcm-at-or-above-full-scale', endpoint=side, **burst)
            for side, bursts in levels.items() for burst in bursts if burst['native_peak'] >= 1]


def station_calls(cell, side):
    """This station's call and its peer's. A pair is N0CALL (A) and N1CALL (B); a cell
    with `calls` names each station's {call, remote}."""
    if 'calls' in cell:
        return cell['calls'][side]['call'], cell['calls'][side]['remote']
    return ('N0CALL', 'N1CALL') if side == 'A' else ('N1CALL', 'N0CALL')


def station_kit(cell, side):
    """This station's kit: A's is `a` and B's `b`; with `calls`, the caller's is `a` and the called station's `b`."""
    return cell['a' if (calling(cell, side) if 'calls' in cell else side == 'A') else 'b']


def calling(cell, side):
    """Whether this station places its session's call."""
    return cell['calls'][side]['caller'] if 'calls' in cell else cell['caller'] == side


# Staged single-implementation endpoints that serve contact cells; FreeDATA serves throughput only.
STAGED_ENDPOINTS = {'mercury-sample-ipc': 'mercury.endpoint', 'data2g-sample-ipc': 'data2g.endpoint',
                    'aether-sample-ipc': 'aether.endpoint', 'ion-sample-ipc': 'ion.endpoint'}


def endpoint_type(descriptor):
    worker = descriptor['worker']
    if worker['kind'] in STAGED_ENDPOINTS:
        return importlib.import_module(STAGED_ENDPOINTS[worker['kind']]).Endpoint
    if worker.get('protocol') == 'pactor':
        from shrike.endpoint import Endpoint
        return Endpoint
    return ArdopEndpoint if worker['kind'] == 'ardop-pipe' else ProcessEndpoint


class ProcessEndpoint:
    """Bounded private pipes, one owned process group, fresh per-station paths.

    Deterministic workers implement the staged-sample/1 pipe contract.
    Combined STEP adapters remain outside deterministic sweep comparisons.
    """
    bandwidth_commanded = False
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
        self.tx_levels = []
        self.host_pipe = descriptor['worker']['kind'] == 'native-host-pipe'
        self.call, self.remote = station_calls(cell, side)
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
        env = worker_environment(worker, self.config)
        # Resolve kit cache in parent, so fresh runtime cache paths cannot change
        # the selected build. Native-pipe workers need no kit-cache access.
        self.timeout = min(600. if worker.get('cold_compile') else 30., cell['resolved']['deadlines']['wall_seconds'])
        parent = os.getpid()
        self.process = None
        try:
            bound = cell['resolved'].get('workload', {}).get('journal_bytes', 8*1024*1024)
            with defer_termination() as previous:
                def limits():
                    parent_death(parent)
                    portable.limit_file_size(bound)
                    child_signals(previous)
                with (self.config/'adapter.log').open('xb') as log:
                    self.process = portable.spawn(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                        cwd=self.config/'scratch', env=env, bufsize=0, close_fds=True,
                        own_group=self.own_group, prepare=limits)
                portable.unblock(self.process.stdin)
                unenforced = {} if portable.FILE_SIZE_LIMIT else dict(file_size_limit=dict(bytes=bound, enforced=False, reason='not enforced on this platform'))
                exclusive_json(self.config/'process.json', dict(pid=self.process.pid, process_group=portable.process_group(self.process.pid),
                    start_identity=process_identity(self.process.pid), argv=argv, parent_pid=os.getpid(), thread_caps={k: env[k] for k in CAPS}, **unenforced))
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
            data = bytes.fromhex(event[5:]) if event.startswith('DATA:') else b''
            # Refused before it is journaled, so the journal bound cannot mask it.
            if len(self.got)+len(data) > (65536 if 'workload' in self.cell['resolved'] else DELIVERY_BYTES):
                raise ValueError('unbounded application delivery')
            # stage() and barrier() check these every quantum; journaled, they
            # were nearly all of a sweep's retained bytes and nothing read them.
            if not event.startswith(('STAGE-ACK ', 'BARRIER-ACK ')):
                self.emit(dict(sample=self.now, endpoint=self.side, sequence=self.sequence, event=event))
                self.sequence += 1
            if event.startswith('TX-LEVEL '):
                self.tx_levels.append(transmit_level(event))
            if data:
                if self.first_delivery_sample is None:
                    self.first_delivery_sample = self.now
                self.got.extend(data)
            if is_connected_report(event):
                caller, answerer, bandwidth = connected_fields(event)
                expected_calls = (self.call, self.remote) if calling(self.cell, self.side) else (self.remote, self.call)
                if self.connected_report is not None and self.bandwidth_commanded and (caller, answerer) == expected_calls:
                    self.__dict__.setdefault('bandwidth_changes', []).append(dict(at=self.now, report=event))
                    self.negotiated_bandwidth = bandwidth
                    continue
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
    bandwidth_commanded = False

    def __init__(self, descriptor, cell, side, root, emit):
        from ardop.pair import Endpoint
        self.burst = cell['protocol'] == 'ardop-burst'
        seed = (int(digest([cell['channel']['root_seed_hex'], cell['replicate'], side])[:12], 16) if self.burst
                else None if side in ('A', 'B') else 1+ord(side)-ord('A'))
        calibration = descriptor.get('calibration')
        from ardop.pep import is_pep
        if is_pep(calibration) and calibration['setting_hz'] != cell['bandwidth_hz']:
            raise ValueError('setting gain bandwidth differs')
        self.native = Endpoint(descriptor['source_receipt'], side, root, seed, calibration=calibration)
        try:
            process = self.native.process.p
            exclusive_json(root/side/'process.json', dict(pid=process.pid,process_group=portable.process_group(process.pid),
                start_identity=process_identity(process.pid),parent_pid=os.getpid()))
        except BaseException as exc:
            try:
                self.native.process.close()
                exc.cleanup_status = 'ok'
            except Exception:
                exc.cleanup_status = 'failed'
            raise

        self.cell,self.side,self.emit=cell,side,emit
        self.call,self.remote=station_calls(cell,side)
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
            self.initial_commands=tuple(station_commands(station_kit(cell,side),self.call,cell['bandwidth_hz']))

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
                # After the bench's own bandwidth command the native endpoint records the new report.
                if self.connected_report is not None and self.bandwidth_commanded and len(fields)==4 and fields[2]==self.remote:continue
                if len(fields)!=4 or fields[2]!=self.remote or int(fields[3])!=self.native.expected_bandwidth:
                    raise ValueError('ARDOP connected report lacks expected remote/bandwidth')
                self.connected_report=event
                if not self.burst:self.connected_sample=self.now
            if self.burst and event.startswith('CMD STATUS BURST-STREAM CONNECTED '):self.connected_sample=self.now
            if self.burst and event.startswith('CMD BW '):
                self.burst_width=event[7:]
                if self.connected_sample is not None and self.burst_width!=str(self.cell['bandwidth_hz']):
                    if not self.bandwidth_commanded:raise ValueError('ARDOP Burst width differs from the cell')
                    self.__dict__.setdefault('bandwidth_changes',[]).append(dict(at=self.now,report=event))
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
    Stations are A and B, or a network's stations in its order; `record` gets
    every TX interval, then every heard interval, then the end sample.

    Each endpoint's intervals start and end on its own `sample_quantum` grid.
    An interval ends at the first event of any endpoint, rounded up to this
    endpoint's grid, so none is pulled across its own pending event. The channel
    advances bus-exact between any two endpoints' boundaries; an endpoint staged
    later receives every heard sample since its last stage in one RX. `step`
    returns, and `quantum` steps, only where every endpoint is staged.
    """
    def __init__(self, endpoints, channels, check=lambda: None, record=lambda *args: None,
                 begin_interval=lambda: None, before_endpoint_host=lambda endpoint, at: None,
                 after_round=lambda endpoint, at: None, seam=None, into_channel=None):
        self.endpoints = {side: endpoints[side] for side in getattr(channels, 'stations', ('A', 'B'))}
        self.seam = seam
        # What enters the channel when it differs from what the stations sent, which `record` keeps.
        self.into_channel = into_channel
        if seam is not None:
            seam.attach(self.endpoints)
        self.channels, self.check, self.record = channels, check, record
        self.begin_interval = begin_interval
        self.before_host = self.after_host = lambda: None
        self.before_endpoint_host, self.after_round = before_endpoint_host, after_round
        self.now = 0
        self.host = []
        self.sequences = {side: 0 for side in self.endpoints}
        self.begun = self.finished = False
        self.clocked = getattr(getattr(channels, 'ab', None), 'clock_enabled', False)
        if self.clocked:
            for side,endpoint in self.endpoints.items():
                if not callable(getattr(endpoint,'bind_sample_clock',None)):
                    raise ValueError('adapter lacks station-clock/1 mapping')
                endpoint.bind_sample_clock(channels.ab.clock_a if side=='A' else channels.ab.clock_b)
        self.quanta = {side: getattr(e, 'sample_quantum', 1) for side, e in self.endpoints.items()}
        self.quantum = math.lcm(*self.quanta.values())
        if len(set(self.quanta.values())) > 1:
            if self.clocked:
                raise ValueError('station clocks need one sample quantum')
            if BLOCK % self.quantum:
                raise ValueError('sample quanta must divide the channel block')
        self.until = dict.fromkeys(self.endpoints, 0)
        self.ahead = {side: np.empty(0) for side in self.endpoints}
        self.heard = {side: [] for side in self.endpoints}
        self.held = None
        for side, endpoint in self.endpoints.items():
            for command in getattr(endpoint, 'initial_commands', ()):
                self.command(side, command, 0)
            if getattr(endpoint, 'host_pipe', False):
                controls = endpoint.cell['resolved']['native_controls']
                for command in ('VERSION', f'MYCALL {endpoint.call}', f'BW{endpoint.cell["bandwidth_hz"]}',
                                f'COMPRESSION {controls["compression"]}', 'LISTEN ON'):
                    self.command(side, command, 0)

    def run(self, endpoint, function, *args):
        if self.seam is None:
            return function(*args)
        return self.seam.call(endpoint, self.now, function, *args)

    def bench(self, function, endpoint, at):
        # Feeder hooks: offers are the station's work, flow observations the bench's.
        return function(endpoint, at) if self.seam is None else self.seam.bench(function, endpoint, at)

    def observe(self):
        # A terminal held for the common boundary ends observation at its own sample.
        if self.held is None:
            self.check()

    def due(self):
        return [side for side in self.endpoints if self.until[side] == self.now]

    def command(self, side, command, at):
        if at % self.quanta[side]:
            raise ValueError('host stamp is outside native sample resolution')
        if at < self.now or (at == self.now and self.finished):
            raise ValueError('host input arrived after its admission stage')
        if at < self.until[side]:
            raise ValueError('host input arrived inside a frozen TX interval')
        self.host.append((at, side, self.sequences[side], command))
        self.sequences[side] += 1

    def boundary(self, heard):
        terminal = None
        for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
            for side in heard:
                endpoint = self.endpoints[side]
                self.run(endpoint, endpoint.stage, stage, self.now, heard[side] if stage == 'RX' else None)
                try:
                    self.observe()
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
                self.observe()
            except ProtocolEnd as exc:
                if terminal is None: terminal = exc
        def open():
            return terminal is None and self.held is None
        pending = []
        for at, side, sequence, command in sorted(self.host):
            if at == self.now:
                self.run(self.endpoints[side], self.endpoints[side].command, command, at)
                check()
            else:
                pending.append((at, side, sequence, command))
        self.host = pending
        # WHY: finish native acknowledgements after a terminal, but skip the hooks:
        # feeding/settling can record new admissions, and drain completion must not
        # turn a failed round into an orderly session close.
        due = self.due()
        # Shared hooks observe every endpoint, so they run only where all are staged.
        shared = len(due) == len(self.endpoints)
        active = [self.endpoints[side] for side in due]
        for settling_round in range(64):
            if open() and shared: self.before_host()
            for endpoint in active:
                # Refill at every admission, including continuations at now.
                if open(): self.bench(self.before_endpoint_host, endpoint, self.now)
                if getattr(endpoint, 'descriptor', {}).get('worker', {}).get('host_stage'):
                    self.run(endpoint, endpoint.stage, 'HOST', self.now)
                    check()
            for endpoint in active:
                self.run(endpoint, endpoint.stage, 'TIMERS', self.now)
                check()
            for endpoint in active:
                self.run(endpoint, endpoint.barrier, self.now)
                check()
                # Combined-step admissions are available only after TIMERS.
                if open(): self.bench(self.after_round, endpoint, self.now)
            if open() and shared: self.after_host()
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
                    self.run(endpoint, endpoint.stage, stage, self.now, np.empty(0) if stage == 'RX' else None)
                    check()
        raise ValueError('same-sample continuations did not quiesce')

    def interval(self, limit, common):
        """Advance the channel to the next boundary; stage the endpoints whose intervals end there."""
        def up(edge, quantum):
            return ((edge+quantum-1)//quantum)*quantum
        shared = [self.now+BLOCK, limit]
        shared += [edge for c in getattr(self.channels, 'links', None) or (self.channels.ab, self.channels.ba)
                   for interval in c.spec.blackouts for edge in interval if edge > self.now]
        if self.seam is not None and self.seam.block:
            shared.append(self.seam.boundary(self.now))
        # Native 12 kHz seams resolve four bus samples at a time. The channel
        # still applies blackout masks at their exact absolute bus samples.
        ends = [up(edge, self.quantum) for edge in shared]
        if common is not None:
            # On the way to a common boundary the step may pass its own limit.
            ends = [edge for edge in ends if edge > self.now]+[common]
        due = self.due()
        for side, endpoint in self.endpoints.items():
            if side in due:
                own = [h[0] for h in self.host if h[1] == side]
                if endpoint.next_event is not None:
                    own.append(endpoint.next_event)
                ends += [up(edge, self.quanta[side]) for edge in own]
            else:
                ends.append(self.until[side])
        end = min(ends)
        if end <= self.now:
            raise ValueError('clock must advance within its horizon')
        self.begin_interval()
        links = dict(zip(self.endpoints, (self.channels.ab, self.channels.ba))) if self.clocked else {}
        pulled = {}
        for side in due:
            span = up(end, self.quanta[side])-self.now
            pulled[side] = links[side].input_count(span) if self.clocked else span
            self.ahead[side] = self.run(self.endpoints[side], self.endpoints[side].pull_tx, pulled[side], self.now)
            # A pulled endpoint is frozen to this span, even if a terminal surfaces now.
            self.until[side] = self.now+span
        try:
            self.observe()
        except ProtocolEnd as exc:
            if common is None: raise
            self.hold(exc)
        for side, count in pulled.items():
            if len(self.ahead[side]) != count:
                raise ValueError(f'TX pull returned {len(self.ahead[side])} samples for a {count}-sample interval')
        count = end-self.now
        tx = []
        for side in self.endpoints:
            # Station-clock TX is in local samples, one whole interval at a time.
            cut = len(self.ahead[side]) if self.clocked else count
            tx.append(self.ahead[side][:cut])
            self.ahead[side] = self.ahead[side][cut:]
        if self.seam is not None:
            tx = self.seam.tx(self.now, *tx)
        sent = tx if self.into_channel is None else self.into_channel(self.now, tx)
        heard = self.channels.advance(*sent, bus_count=count) if self.clocked else self.channels.advance(*sent)
        if self.seam is not None:
            heard = self.seam.rx(self.now, end, *heard)
        self.now = end
        self.record(*tx, *heard, end)
        for side, x in zip(self.endpoints, heard):
            self.heard[side].append(x)
        staged = {}
        for side in self.due():
            parts, self.heard[side] = self.heard[side], []
            staged[side] = parts[0] if len(parts) == 1 else np.concatenate(parts)
        return staged

    def hold(self, exc):
        if self.held is None:
            self.held = exc
            self.kept = {side: len(e.got) for side, e in self.endpoints.items() if hasattr(e, 'got')}

    def release(self):
        held, self.held = self.held, None
        if held is None:
            return
        for side, count in self.kept.items():
            # Bytes decoded after the terminal sample fall outside the observation.
            del self.endpoints[side].got[count:]
        raise held

    def step(self, limit):
        self.finish()
        common = None
        while True:
            staged = self.interval(limit, common)
            try:
                self.boundary(staged)
            except ProtocolEnd as exc:
                self.hold(exc)
            if len(staged) == len(self.endpoints):
                break
            # Between common boundaries a terminal is held: teardown, flow
            # observations and host stamps need every endpoint staged.
            if common is None:
                common = ((max(self.until.values())+self.quantum-1)//self.quantum)*self.quantum
            try:
                self.finish()
            except ProtocolEnd as exc:
                self.hold(exc)
                if any(self.endpoints[side].next_event == self.now for side in self.due()):
                    break  # A continuation left at this sample cannot advance.
        self.release()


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

    if (cell['resolved'].get('realtime') or {}).get('paced'):
        row.update(time_policy='paced wall clock; late TX becomes silence, backlogged capture is lost',
                   session_replay=dict(status='not-repeatable', reason='paced runs depend on host timing'))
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
        sources = [read_source(s['path'], s['sha256']) for s in cell['resolved'].get('sources', ())]
    except (ValueError, RuntimeError, OSError) as exc:
        row.update(infrastructure_status='preflight-mismatch', reason=str(exc))
        return row
    if cell['protocol'] != 'bench-fixture' and any(
            e['worker'].get('clock_contract') != 'staged-sample/1' for e in cell['resolved']['endpoints']):
        row.update(infrastructure_status='not-applicable', reason='adapter lacks staged sample barriers; paced STEP is excluded from deterministic sweeps')
        return row
    seam = None
    if 'audio_faults' in cell or 'realtime' in cell['resolved'] or 'front_end' in cell:
        if cell['protocol'] == 'bench-fixture':
            row.update(infrastructure_status='not-applicable', reason='rig front ends need staged endpoints' if 'front_end' in cell
                       else 'audio faults and real-time measurement need staged endpoints')
            return row
        from realtime import Seam
        seam = Seam(cell)
    channels = Duplex(spec_from_dict(cell['channel']), spec_from_dict(cell['reverse_channel']) if cell['reverse_channel'] else None,
                      staged=cell['protocol'] != 'bench-fixture', sources=sources)
    started, stepped, now, phase = time.monotonic(), clock_offset(), 0, 'initialization'
    observed = None
    expected = {'A': bytearray(), 'B': bytearray()}
    endpoints, streams = {}, {}
    deadlines = cell['resolved']['deadlines']
    last_delivery, connected_at = None, None
    active_transfer = close_sample = aimed = None
    keyings, tx_at = {'A': Spans(), 'B': Spans()}, {'A': 0, 'B': 0}
    progress = dict(A=(0, None, None), B=(0, None, None))  # delivered length, its sample, longest gap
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
                    with defer_termination():
                        endpoints[side] = endpoint_type(descriptor)(descriptor, cell, side, directory, emit)
                        resources.callback(endpoints[side].close)

                def check():
                    note_progress()
                    for side, endpoint in endpoints.items():
                        if not bytes(expected[side]).startswith(bytes(endpoint.got)):
                            raise ProtocolEnd('integrity-failure', now, phase)
                    for endpoint in endpoints.values():
                        if endpoint.terminal_type:
                            raise ProtocolEnd(endpoint.terminal_type, now, phase)
                    if phase not in ('initialization', 'close', 'post-close') and any(e.disconnected_sample is not None for e in endpoints.values()):
                        raise ProtocolEnd('unexpected-disconnect', now, phase)

                def note_progress():
                    for side, endpoint in endpoints.items():
                        delivered, at, longest = progress[side]
                        if len(endpoint.got) != delivered:
                            longest = longest if at is None else max(longest or 0, clock.now-at)
                            progress[side] = (len(endpoint.got), clock.now, longest)

                def record(a, b, heard_a, heard_b, end):
                    nonlocal now
                    now = end
                    for key, x in zip(streams, (a, b, heard_a, heard_b)):
                        streams[key].write(x.astype('<f8').tobytes())
                    for side, x in (('A', a), ('B', b)):
                        keyings[side].add(x, tx_at[side])
                        tx_at[side] += len(x)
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
                aimed = DropConfirmation(channels) if 'close_event' in cell else None
                clock = SampleClock(endpoints, channels, check, record, begin_interval, seam=seam, into_channel=aimed)
                def step(limit=None):
                    nonlocal stepped
                    if time.monotonic()-started >= deadlines['wall_seconds']:
                        # Divergence over the last step only: a late check is a slow step, and an earlier jump did not cause this overrun.
                        raise watchdog('cell wall watchdog', stepped)
                    stepped = clock_offset()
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
                        progress[receiver] = (len(endpoints[receiver].got), None, None)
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
                close_sample = now
                if aimed is not None:
                    aimed.close(closer, now)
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
            # A terminal held to the next common boundary still ends observation at its sample.
            observed = exc.sample
            if phase in ('close', 'post-close'):
                row['close_status'] = exc.kind
        except KeyboardInterrupt as exc:
            row.update(infrastructure_status='cancelled', reason='operator interruption',
                       cleanup_status=getattr(exc,'cleanup_status','ok'))
        except TimeoutError as exc:
            row.update(infrastructure_status='host-suspended' if isinstance(exc, HostSuspended) else 'ipc-watchdog', reason=str(exc))
        except (EOFError, BrokenPipeError) as exc:
            row.update(infrastructure_status='adapter-crash', reason=str(exc))
        except UncoveredTxShape as exc:
            row.update(infrastructure_status='uncovered-tx-shape', reason=str(exc), uncovered_tx_shape=exc.shape)
        except Exception as exc:
            row.update(infrastructure_status='invalid-channel' if isinstance(exc, ValueError) else 'adapter-error', reason=str(exc),
                       cleanup_status=getattr(exc, 'cleanup_status', 'ok'))
        finally:
            transition.enter_context(defer_termination())
            end = now if observed is None else observed
            if active_transfer and active_transfer['receiver'] in endpoints:
                t = active_transfer
                note_progress()
                _, at, longest = progress[t['receiver']]
                sender = t['direction'][0]
                stray = first_difference(expected[sender], endpoints[sender].got) if sender in endpoints else None
                row['transfers'].append(dict(transfer(t['expected'], endpoints[t['receiver']].got[t['offset']:],
                                                       offered=t['offered'], completed=None, end=end,
                                                       budget=row['observation_samples'],
                                                       last_progress=at, longest_gap=longest,
                                                       closed=any(e.disconnected_sample is not None or e.terminal_type
                                                                  for e in endpoints.values()),
                                                       misdelivered=None if stray is None else (sender, stray)),
                                             direction=t['direction']))
            # Freeze the protocol observation before forced cleanup changes state.
            journal.write(canonical(dict(sample=end, event='OBSERVATION-END', termination=row['termination'], infrastructure_status=row['infrastructure_status']))+b'\n')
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
    levels = {side: e.tx_levels for side, e in endpoints.items() if getattr(e, 'tx_levels', None)}
    if levels:
        row['transmit_levels'] = effective_snr(levels, cell)
        row['transmit_findings'] = transmit_findings(levels)
    row['channels'] = {'A->B': channels.ab.receipt(), 'B->A': channels.ba.receipt()}
    if seam is not None:
        row.update(seam.receipt(endpoints, cell, row))
    row['blackout_overlap_samples'] = overlap
    row['blackout_recovery'] = blackout_evidence
    found = None
    if aimed is not None:
        row['close_event'] = aimed.record()
        if aimed.start is not None:
            row['channels'][aimed.peer+'->'+aimed.closer]['source_blank'] = dict(
                event='drop-confirmation/1', tx_samples=row['close_event']['blanked_tx'],
                bus_samples=row['close_event']['blanked_bus'], recordings='station TX as sent')
    if close_sample is not None and (aimed is not None or any(ch.spec.blackouts for ch in (channels.ab, channels.ba))):
        links = {'A->B': channels.ab, 'B->A': channels.ba}
        delay = {d: channel_delay(ch) for d, ch in links.items()}
        bus = bus_keyings(channels, keyings, tx_at)
        blackouts = {d: [(a-delay[d], b-delay[d]) for a, b in ch.spec.blackouts] for d, ch in links.items()}
        confirmation = None
        if aimed is not None and aimed.end is not None:
            blank = row['close_event']['blanked_bus']
            blackouts[aimed.peer+'->'+aimed.closer].append(tuple(blank))
            confirmation = next((k for k in bus[aimed.peer] if k[0] == blank[0]), None)
        found = lost_close(bus, blackouts,
                           closer, close_sample, {s: e.disconnected_sample for s, e in endpoints.items()}, confirmation,
                           cell['protocol'] in PACTOR)
        if found is not None:
            row['lost_close'] = found
        if found and found['status'] in LOST:
            x, y = found['confirmer'], found['waiting']
            for direction, kind, keys in ((x+'->'+y, 'confirmation', [found['confirmation']]),
                                          (y+'->'+x, 'reclose', found['reclose_keyings'])):
                for e in blackout_evidence[direction]:
                    if any(e['start'] < k[1]+delay[direction] and k[0]+delay[direction] < e['restoration'] for k in keys):
                        e['masked_close'] = kind
        if 'close_status' in row:
            row['close_status'] = close_status(row['close_status'], found)
    if any(ch.spec.blackouts for ch in (channels.ab, channels.ba)):
        row['coverage'] = 'exercised' if all(e.get('masked_close') or (
            e['overlap_samples'] > 0 and e['pending_at_restoration'] and
            (row['protocol_outcome'] != 'delivery' or e['delivered_after_restoration']))
            for entries in blackout_evidence.values() for e in entries) else 'unexercised'
    if 'close_event' in cell and (found or {}).get('status') not in LOST:
        row['coverage'] = 'unexercised'
    if row['coverage'] == 'unexercised' and row['protocol_outcome'] == 'delivery':
        row.update(protocol_outcome='unexercised', termination='unexercised', terminal_sample=None)
    if not all(c['linear_valid'] for c in row['channels'].values()):
        row.update(valid_protocol_observation=False, infrastructure_status='invalid-channel', reason='clipping or nonfinite samples')
    if row['infrastructure_status'] != 'ok':
        # A bench fault, not the modems, ended these deliveries.
        for t in row['transfers']:
            t['delivery_diagnosis'] = None
    row['useful_bits'] = 8*sum(t['unique_correct_bytes'] for t in row['transfers'])
    row.update(simulated_samples=now, total_scenario_samples=now, elapsed_wall_seconds=time.monotonic()-started,
               connection_to_delivery_samples=last_delivery-connected_at if last_delivery is not None and connected_at is not None else None,
               sample_counts={key: (directory/(key+'.f64le')).stat().st_size//8 for key in streams},
               artifacts={p.relative_to(directory).as_posix(): dict(bytes=p.stat().st_size, sha256=file_digest(p)) for p in directory.rglob('*') if p.is_file()})
    return row


def process_identity(pid):
    return portable.start_identity(pid)


def run(store, validation):
    # One writer and one heavy cell at a time, including across resume invocations.
    with cancellation(), (store.root/'.run.lock').open('a') as lock:
        try:
            portable.try_lock(lock)
        except BlockingIOError:
            raise ValueError('run directory already has an active runner')
        require_filter(store.plan)
        store.settle_retention()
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
