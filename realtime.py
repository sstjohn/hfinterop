# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Opt-in real-time behaviour: per-block CPU and wall service, peak RSS, paced deadlines.

Each endpoint is modelled as its own duplex sound card with one block of output
and one block of capture buffering. Block k is released at t0 + k*B; by then the
endpoint has the input through block k-1, and its output for block k is due one
block later. All of an endpoint's requests stamped in block k are block k's
work, all on the audio-callback path. Each endpoint keeps its own virtual clock
(release, then its measured request wall time), so a slow peer never makes the
other station late. Bench feeder work is timed apart and charged to neither.
"""
import ctypes
import os
import platform
import sys
import time

import numpy as np

import portable

if __package__:
    from .audio_faults import lines as fault_lines
    from .front_end import stations as front_ends
    from .throughput_cpu import endpoint_owner, endpoint_receipt
else:
    from audio_faults import lines as fault_lines
    from front_end import stations as front_ends
    from throughput_cpu import endpoint_owner, endpoint_receipt

RATE = 48000
UNDERRUN_POLICY = 'late-tx-replaced-by-silence/1'
OVERRUN_POLICY = 'backlogged-station-loses-next-capture-block/1'
MISS_LIST = 256
OBSERVATIONS = ('snapshot', 'read_admissions', 'drain_admissions', 'settle_offer')


def declare(value):
    value = dict(value)
    block, paced, kernel = value.pop('block_ms', None), value.pop('paced', False), value.pop('cpu_kernel', False)
    if value:
        raise ValueError(f'unknown realtime fields: {sorted(value)}')
    if type(block) is not int or not 1 <= block <= 1000 or type(paced) is not bool or type(kernel) is not bool:
        raise ValueError('realtime needs an integer block_ms of 1..1000 and boolean paced/cpu_kernel')
    record = dict(identity='realtime/1', block_ms=block, block_samples=block*RATE//1000, paced=paced, cpu_kernel=kernel)
    if paced:
        record.update(underrun_policy=UNDERRUN_POLICY, overrun_policy=OVERRUN_POLICY, repeatable=False)
    return record


def cpu_kernel():
    """Fixed FFT/FIR workload; minimum process CPU over five runs, on this host only."""
    x = np.cos(.001*np.arange(65536)**1.5)
    h = np.hanning(257)
    # Windows counts process CPU in 15.6 ms ticks: repeat until the clock resolves the workload.
    floor = 100*time.get_clock_info('process_time').resolution
    def once():
        start, repeats = time.process_time(), 0
        while not repeats or time.process_time()-start < floor:
            for _ in range(16):
                y = np.fft.irfft(np.fft.rfft(x)*np.fft.rfft(np.convolve(x[:8192], h, 'same'), 65536), 65536)
            repeats += 1
        assert np.isfinite(y).all()
        return (time.process_time()-start)/repeats
    runs = [once() for _ in range(5)]
    return dict(identity='hfinterop-cpu-kernel/1', seconds=min(runs), runs=runs, statistic='minimum process CPU seconds',
                numpy=np.__version__, machine=platform.machine(), system=platform.system())


class Tree:
    """CPU and memory of a live process tree, read without stopping it.

    CPU is each live member's own time plus the time of children it has reaped.
    Descendants are found from their parents at every sample, so a process that
    is reparented outside the tree, or exits and is reaped outside it, drops out.
    Memory is macOS physical footprint or Linux proportional set size (Pss), so
    pages shared between members are not counted twice.
    """
    def __init__(self, pid):
        self.pid = pid
        if sys.platform == 'darwin':
            self.lib = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
            info = (ctypes.c_uint32*2)()
            ctypes.CDLL(None).mach_timebase_info(info)
            self.scale = info[0]/info[1]*1e-9
            self.method = dict(cpu='proc_pid_rusage/2 user+system+reaped children', memory='proc_pid_rusage phys_footprint',
                               tree='proc_listchildpids', cpu_resolution_seconds=self.scale)
        elif sys.platform.startswith('linux'):
            self.libc = ctypes.CDLL(None, use_errno=True)
            self.hz, self.page = os.sysconf('SC_CLK_TCK'), os.sysconf('SC_PAGE_SIZE')
            self.proc_children = os.path.exists(f'/proc/self/task/{os.getpid()}/children')
            self.method = dict(cpu='clock_getcpuclockid per process plus /proc stat reaped-children ticks',
                               memory='/proc smaps_rollup Pss (stat resident pages where unreadable)',
                               tree='/proc task children' if self.proc_children else '/proc stat parent scan',
                               cpu_resolution_seconds=1e-9, reaped_children_resolution_seconds=1/self.hz)
        else:
            raise OSError('process tree sampling is unsupported on this platform')

    def parents(self):
        """Linux without task children files: one parent map per sample."""
        tree = {}
        for name in os.listdir('/proc'):
            if name.isdigit():
                try:
                    with open(f'/proc/{name}/stat') as stream:
                        tree.setdefault(int(stream.read().rsplit(')', 1)[1].split()[1]), []).append(int(name))
                except (OSError, IndexError, ValueError):
                    pass
        return tree

    def children(self, pid, parents):
        if sys.platform == 'darwin':
            buffer = (ctypes.c_int*4096)()
            n = self.lib.proc_listchildpids(pid, buffer, ctypes.sizeof(buffer))
            return list(buffer[:max(n, 0)])
        if parents is not None:
            return parents.get(pid, [])
        out = []
        try:
            tasks = os.listdir(f'/proc/{pid}/task')
        except OSError:
            return out
        for task in tasks:
            try:
                with open(f'/proc/{pid}/task/{task}/children') as stream:
                    out.extend(map(int, stream.read().split()))
            except OSError:
                pass
        return out

    def usage(self, pid):
        if sys.platform == 'darwin':
            info = (ctypes.c_uint64*20)()
            if self.lib.proc_pid_rusage(pid, 2, info):
                return None
            # rusage_info_v2 words: uuid (0-1), user 2, system 3, phys_footprint 9, child user 12, child system 13.
            return (info[2]+info[3]+info[12]+info[13])*self.scale, info[9]
        try:
            with open(f'/proc/{pid}/stat') as stream:
                fields = stream.read().rsplit(')', 1)[1].split()
        except OSError:
            return None
        own = (int(fields[11])+int(fields[12]))/self.hz
        clock = ctypes.c_int()
        if self.libc.clock_getcpuclockid(pid, ctypes.byref(clock)) == 0:
            try:
                own = time.clock_gettime(clock.value)
            except OSError:
                pass
        memory = int(fields[21])*self.page
        try:
            with open(f'/proc/{pid}/smaps_rollup') as stream:
                memory = next(int(line.split()[1])*1024 for line in stream if line.startswith('Pss:'))
        except (OSError, StopIteration):
            pass
        return own+(int(fields[13])+int(fields[14]))/self.hz, memory

    def sample(self):
        cpu = memory = members = 0
        parents = self.parents() if sys.platform.startswith('linux') and not self.proc_children else None
        pending, seen = [self.pid], set()
        while pending:
            pid = pending.pop()
            if pid in seen:
                continue
            seen.add(pid)
            usage = self.usage(pid)
            if usage is None:
                if pid == self.pid:
                    return None
                continue
            cpu, memory, members = cpu+usage[0], memory+usage[1], members+1
            pending.extend(self.children(pid, parents))
        return cpu, memory, members


def percentiles(values):
    if not values:
        return None
    p50, p95, p99 = np.percentile(values, [50, 95, 99])
    return dict(p50=float(p50), p95=float(p95), p99=float(p99), max=float(max(values)), n=len(values))


class Station:
    def __init__(self, endpoint):
        self.cpu_blocks, self.service_blocks, self.lateness_ms, self.misses = [], [], [], []
        self.service = 0.
        self.virtual = None
        self.late_in_block = None
        self.silenced = self.overruns = self.lost_samples = self.tree_shrank = 0
        self.drop_after = self.drop_until = None
        self.max_backlog_blocks = 0.
        self.peak_memory = self.peak_members = 0
        self.first = self.last = None
        self.tree, self.reason = None, None
        _, process = endpoint_owner(endpoint)
        if process is None:
            self.reason = 'endpoint runs in the cell worker; its CPU is not separable'
            return
        try:
            self.tree = Tree(process.pid)
            self.first = self.last = self.tree.sample()
        except OSError as exc:
            self.tree, self.reason = None, str(exc)

    def measure(self):
        """CPU seconds since the last sample, or None. A shrinking tree keeps its old baseline."""
        if self.tree is None:
            return None
        sample = self.tree.sample()
        if sample is None:
            return None
        self.peak_memory, self.peak_members = max(self.peak_memory, sample[1]), max(self.peak_members, sample[2])
        if self.last is None:
            self.first = self.last = sample
            return None
        if sample[0] < self.last[0]:
            # A member left before its parent reaped it; its time returns when it is reaped.
            self.tree_shrank += 1
            return None
        delta, self.last = sample[0]-self.last[0], sample
        return delta


class Seam:
    """Station seam between endpoints and the channel: declared sound-card faults and rig
    front ends, and real-time measurement when declared."""
    def __init__(self, cell):
        self.config = cell['resolved'].get('realtime')
        self.faults = fault_lines(cell['audio_faults']) if 'audio_faults' in cell else {}
        self.rigs = front_ends(cell['front_end']) if 'front_end' in cell else {}
        self.block = self.config['block_samples'] if self.config else None
        self.paced = bool(self.config and self.config['paced'])
        self.kernel = cpu_kernel() if self.config and self.config['cpu_kernel'] else None
        self.stations = {}
        self.order = ('A', 'B')
        self.t0 = None
        self.lag = []
        self.bench_late = 0.
        self.bench_service = 0.
        self.samples = 0

    def attach(self, endpoints):
        self.sides = {id(e): side for side, e in endpoints.items()}
        self.order = tuple(endpoints)
        if self.config:
            self.stations = {side: Station(e) for side, e in endpoints.items()}

    def boundary(self, now):
        return None if self.block is None else (now//self.block+1)*self.block

    def release(self, at):
        return self.t0+(at//self.block)*self.block/RATE

    def start(self, at):
        if self.t0 is None:
            self.t0 = time.perf_counter()-at/RATE

    def call(self, endpoint, at, function, *args):
        if not self.stations:
            return function(*args)
        self.start(at)
        start = time.perf_counter()
        try:
            return function(*args)
        finally:
            self.charge(self.stations[self.sides[id(endpoint)]], at, time.perf_counter()-start)

    def charge(self, station, at, elapsed):
        station.service += elapsed
        if self.paced:
            station.virtual = max(station.virtual or 0., self.release(at))+elapsed

    def bench(self, function, endpoint, at):
        """A feeder hook. Its offers are host input, the receiving station's own work;
        the flow and admission observations inside and around them are bench work."""
        if not self.stations:
            return function(endpoint, at)
        station = self.stations[self.sides[id(endpoint)]]
        observed, charged = [0.], [0.]
        def observation(method):
            def timed(*args):
                start = time.perf_counter()
                try:
                    return method(*args)
                finally:
                    observed[0] += time.perf_counter()-start
            return timed
        def offer(*args):
            before, start = observed[0], time.perf_counter()
            try:
                return offer_method(*args)
            finally:
                elapsed = time.perf_counter()-start-(observed[0]-before)
                charged[0] += elapsed
                self.charge(station, at, elapsed)
        names = [n for n in OBSERVATIONS if callable(getattr(endpoint, n, None))]
        owned = {n: endpoint.__dict__[n] for n in (*names, 'offer') if n in endpoint.__dict__}
        offer_method = getattr(endpoint, 'offer', None)
        for name in names:
            setattr(endpoint, name, observation(getattr(endpoint, name)))
        if offer_method is not None:
            endpoint.offer = offer
        start = time.perf_counter()
        try:
            return function(endpoint, at)
        finally:
            self.bench_service += time.perf_counter()-start-charged[0]
            for name in (*names, 'offer'):
                if name in owned:
                    setattr(endpoint, name, owned[name])
                elif name in endpoint.__dict__:
                    delattr(endpoint, name)

    def tx(self, at, *xs):
        out = []
        for side, x in zip(self.order, xs):
            station = self.stations.get(side)
            if self.paced and station and station.virtual is not None and len(x):
                late = station.virtual-(self.release(at)+self.block/RATE)
                if late > 0:
                    x = np.zeros(len(x))
                    station.silenced += len(x)
                    station.late_in_block = max(station.late_in_block or 0., late)
            line = self.faults.get('tx-'+side.lower())
            x = line.process(x) if line else x
            rig = self.rigs.get(side)
            out.append(rig.tx(x) if rig else x)
        return out

    def rx(self, start, end, *heard):
        out = []
        for side, x in zip(self.order, heard):
            rig = self.rigs.get(side)
            x = rig.rx(x) if rig else x
            line = self.faults.get('rx-'+side.lower())
            x = line.process(x) if line else x
            station = self.stations.get(side)
            if station and station.drop_until is not None and start >= station.drop_after and end <= station.drop_until:
                station.lost_samples += len(x)
                x = np.zeros(len(x))
            out.append(x)
        self.close(end)
        return out

    def close(self, end):
        """Close a block at its edge; check capture overrun; (paced) wait for the next release."""
        if self.block is None or end % self.block:
            return
        self.samples = end
        seconds = self.block/RATE
        lag = 0.
        if self.paced and self.t0 is not None:
            wait = self.t0+end/RATE-time.perf_counter()
            if wait > 0:
                time.sleep(wait)
            else:
                lag = -wait
                self.lag.append(1000*lag)
        for side, station in self.stations.items():
            station.service_blocks.append(station.service/seconds)
            station.service = 0.
            cpu = station.measure()
            if cpu is not None:
                station.cpu_blocks.append(cpu/seconds)
            if station.late_in_block is not None:
                block = end//self.block-1
                station.lateness_ms.append(1000*station.late_in_block)
                if len(station.misses) < MISS_LIST:
                    station.misses.append(dict(block=block, sample=block*self.block, lateness_ms=1000*station.late_in_block,
                                               bench_late_ms=1000*lag, endpoint_cpu_seconds=cpu))
                station.late_in_block = None
            if self.paced and station.virtual is not None:
                backlog = (station.virtual-(self.t0+end/RATE))/seconds
                station.max_backlog_blocks = max(station.max_backlog_blocks, backlog)
                if backlog > 1:
                    # Still busy with work released before the previous edge: the one-block
                    # capture buffer is full, the next block of input is lost, and the
                    # station resumes from this release.
                    station.overruns += 1
                    station.drop_after, station.drop_until = end, end+self.block
                    station.virtual = self.t0+end/RATE

    def receipt(self, endpoints, cell, row):
        record = {}
        if self.faults:
            record['audio_faults'] = dict(cell['audio_faults'], seams={s: line.receipt() for s, line in self.faults.items()})
        if self.rigs:
            record['front_end'] = dict(cell['front_end'], applied={side: rig.receipt() for side, rig in self.rigs.items()})
        if not self.config:
            return record
        audio = self.samples/RATE
        stations = {}
        for side, descriptor in zip(('A', 'B'), cell['resolved']['endpoints']):
            station = self.stations.get(side)
            endpoint = endpoints.get(side)
            wait4 = endpoint_receipt(endpoint, descriptor, cell[side.lower()])
            usage = getattr(endpoint_owner(endpoint)[1], '_cpu_usage', None) if endpoint is not None else None
            sampled = station is not None and station.tree is not None and station.first is not None
            entry = dict(blocks=len(station.service_blocks) if station else 0,
                         rtf=wait4['seconds']/audio if wait4['seconds'] is not None and audio else None,
                         rtf_reason=wait4['reason'] if wait4['seconds'] is None else None,
                         service_per_block=percentiles(station.service_blocks) if station else None,
                         cpu_per_block=percentiles(station.cpu_blocks) if station else None,
                         sampled_cpu_seconds=station.last[0]-station.first[0] if sampled else None,
                         sampled_peak_memory_bytes=station.peak_memory if sampled else None,
                         sampled_peak_processes=station.peak_members if sampled else None,
                         tree_shrank=station.tree_shrank if station else None,
                         sampling_reason=None if sampled else station.reason if station else 'endpoint not started',
                         # ru_maxrss counts shared pages in full; bytes on macOS, KiB on Linux.
                         max_process_peak_rss_bytes=(usage.ru_maxrss*(1 if sys.platform == 'darwin' else 1024)
                                                     if usage is not None and usage.ru_maxrss is not None else None))
            if usage is not None and usage.ru_maxrss is None:
                entry.update(max_process_peak_rss_reason='not measured on this platform',
                             max_process_peak_commit_bytes=usage.peak_commit_bytes)
            if self.kernel and entry['rtf'] is not None:
                entry['kernel_units_per_audio_second'] = entry['rtf']/self.kernel['seconds']
            if self.paced and station:
                entry['deadlines'] = dict(missed_blocks=len(station.lateness_ms), lateness_ms=percentiles(station.lateness_ms),
                                          silenced_samples=station.silenced, misses=station.misses,
                                          misses_truncated=len(station.lateness_ms) > len(station.misses),
                                          overruns=station.overruns, lost_capture_samples=station.lost_samples,
                                          max_backlog_blocks=station.max_backlog_blocks)
            stations[side] = entry
        method = next((s.tree.method for s in self.stations.values() if s.tree), None)
        record['realtime'] = dict(self.config, audio_seconds=audio, endpoints=stations, cpu_kernel=self.kernel,
            sampling=dict(method, interval='every block edge in sample time',
                          memory_note='the sampled peak misses peaks between samples; max_process_peak_rss_bytes is the '
                                      'largest ru_maxrss among the endpoint process and its waited descendants, shared pages counted in full')
                     if method else None,
            rtf_scope=f'{portable.cpu_method() or "unmeasured"} endpoint CPU from launch to reap over block-edge audio seconds; per-block figures are per block duration',
            service_scope='wall time of the endpoint requests, including their pipe I/O; all of it is on the audio-callback path',
            bench_service_seconds=self.bench_service)
        if self.paced:
            record['realtime']['bench'] = dict(late_blocks=len(self.lag), lag_ms=percentiles(self.lag),
                policy='simulated time never waits; a late bench skips its sleep and continues')
        return record
