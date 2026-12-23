# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Compare the ARDOP 2 program on the sample clock with the same program in real time."""
import hashlib
from pathlib import Path
import re
import time

import numpy as np

from ardop.ardop2 import Ardop2, Program, RATE
from ardop.burst import WARM_SECONDS, station_commands, streams

BLOCK, DELAY = 480, 2400
GAP_SECONDS = .25
LATE_MS, ATTEMPTS = 100, 3
MEASURED = ('ConAck', 'DataACK', 'DataNAK')
CASES = (('ARQCALL', 500), ('BURSTCALL', 1000), ('ARQCALL', 2000), ('BURSTCALL', 2400))
SIZES = dict(A=1500, B=700)
CALLS = dict(A='N0AAA', B='N0BBB')


class Native:
    """The program in real time, behind the adapter's own interface."""
    started = None

    def __init__(self, root, scratch, seed):
        self.process = Program(root, scratch, seed, clock='ports.so')
        self.partial, self.blob, self.lines = bytearray(), bytearray(), []
        self.pending = 0; self.playing = None; self.at = 0

    def start(self, moment):
        self.process.wide[0x10 // 8] = moment; self.started = moment

    def complete(self, at):
        while (left := self.started + at * 10**9 // RATE - time.monotonic_ns()) > 0: time.sleep(left / 10**9)
        self.late = max(getattr(self, 'late', 0), -left)
        self.at = at

    def rx(self, samples, at): self.process.hear(at, np.rint(samples * 32768).astype('<i2'))
    def host(self, command, at): self.process.send(self.process.command, command.encode() + b'\r')
    def data(self, blob, at): self.process.send(self.process.stream, len(blob).to_bytes(2, 'big') + blob)

    def timer(self, at):
        asked, samples = self.process.request(at)
        if asked and samples is not None: self.playing = at, samples / 32768
        Ardop2.collect(self)

    events = Ardop2.events

    def close(self):
        self.process.process.kill(); self.process.close()


def session(kind, kit, root, scratch, call, width, *, alone=False):
    """One contact, or one unanswered call. Returns transmissions and host lines."""
    scratch.mkdir(); stations = {}
    labels = ('A',) if alone else ('A', 'B')
    for seed, label in enumerate(labels, 1):
        (scratch / label).mkdir()
        stations[label] = kind(root, scratch / label, str(seed))
    if kind is Native:
        moment = time.monotonic_ns()
        for station in stations.values(): station.start(moment)
    air = {label: np.zeros(RATE * 130) for label in ('A', 'B')}
    sent = {label: [] for label in labels}; lines = {label: [] for label in labels}; got = {label: bytearray() for label in labels}
    data = {label: hashlib.shake_256(label.encode()).digest(SIZES[label]) for label in labels}
    phase, at = 'warm', 0
    reports = lambda label: [dict(report=line[4:]) for _, line in lines[label] if line.startswith(('CMD BW ', 'CMD STATUS BURST-STREAM '))]
    seen = lambda text: all(any(line.startswith(text) for _, line in lines[label]) for label in labels)
    try:
        while at < RATE * (25 if alone else 120):
            at += BLOCK
            for label, station in stations.items():
                other = 'B' if label == 'A' else 'A'
                station.complete(at); station.rx(air[other][at - BLOCK:at], at)
                if at == BLOCK:
                    for command in station_commands(kit, CALLS[label], width): station.host(command, at)
                    if alone:
                        for command in ('ARQBW 123FORCED', 'BOGUS'): station.host(command, at)
                if label == 'A':
                    if at == WARM_SECONDS * RATE: station.host(f'{call} N0BBB {2 if alone else 5}', at); phase = 'call'
                    elif phase == 'call' and not alone and seen('CMD STATUS BURST-STREAM CONNECTED'): station.data(data['A'], at); phase = 'A->B'
                    elif phase == 'B->A' and got['A'] == data['B']: station.host('DISCONNECT', at); phase = 'close'
                elif phase == 'A->B' and got['B'] == data['A']: station.data(data['B'], at); phase = 'B->A'
                station.timer(at)
                if station.playing and station.playing[0] == at:
                    samples = station.playing[1]; sent[label].append((at, np.rint(samples * 32768).astype('<i2')))
                    first = at + DELAY; air[label][first:first + len(samples)] += samples
                for line in station.events():
                    lines[label].append((at, line))
                    if line.startswith('DATA ARQ '): got[label] += bytes.fromhex(line[9:])
            if phase == 'close' and seen('CMD DISCONNECTED'): phase = 'closed'; break
    finally:
        for station in stations.values(): station.close() if kind is Native else station.process.close()
    stops = sum('sound device stopped' in (s.process.data / 'host.log').read_text(errors='replace') for s in stations.values())
    names = {label: frame_names(station.process.data) for label, station in stations.items()}
    return dict(phase=phase, sent=sent, lines=lines, names=names, stops=stops, complete=alone or phase == 'closed' and all(got[a] == data[b] for a, b in ('AB', 'BA')),
                streams={label: streams(reports(label)) for label in labels},
                late_ms=max((getattr(s, 'late', 0) / 1e6 for s in stations.values()), default=0))


def frame_names(data):
    """What the program calls each frame it played, from its debug log."""
    text = ''.join(path.read_text(errors='replace') for path in sorted(data.glob('ARDOP_WinTNC_Debug_*.log')))
    return re.findall(r'\[PlaySoundStream\] (\S.*?)\s*$', text, re.M)


def told(lines):
    """Host lines whose order does not depend on when a poll falls, without clock times."""
    timing = ('CMD PTT ', 'CMD BUSY ', 'CMD BUFFER ', 'TXFAMILY ')
    return [line.split(' @ ')[0] for _, line in lines if not line.startswith(timing)]


def compare(native, adapter, out, name):
    rows = []; previous = None
    order = lambda run: sorted((at, side, i) for side, items in run['sent'].items() for i, (at, _) in enumerate(items))
    pairs = list(zip(order(native), order(adapter)))
    for (native_at, side, i), (adapter_at, other_side, other) in pairs:
        same_place = (side, i) == (other_side, other)
        a = native['sent'][side][i][1]; b = adapter['sent'][side][i][1] if same_place else a[:0]
        for run, samples in (('native', a), ('adapter', b)): samples.tofile(out / f'{name}-{side}{i:02d}-{run}.pcm16le')
        gap = 0 if previous is None else ((native_at - previous[0]) - (adapter_at - previous[1])) / RATE
        labels = [run['names'][side][i] if same_place and i < len(run['names'][side]) else None for run in (native, adapter)]
        kinds = [next((kind for kind in MEASURED if label and label.startswith(kind)), None) for label in labels]
        measured = kinds[0] is not None and kinds[0] == kinds[1]
        rows.append(dict(station=side, transmission=i, frame=labels[0], adapter_frame=labels[1], samples=len(a),
                         pcm_equal=len(a) == len(b) if measured else np.array_equal(a, b), length_only=measured, gap_difference_seconds=round(gap, 4)))
        previous = native_at, adapter_at
    count = {run: sum(map(len, value['sent'].values())) for run, value in (('native', native), ('adapter', adapter))}
    return dict(transmissions=rows, counts=count, native_late_ms=native['late_ms'], native_attempts=native['attempts'], tolerance_pcm16=0, gap_tolerance_seconds=GAP_SECONDS,
                pcm_equal=bool(rows) and count['native'] == count['adapter'] and all(r['pcm_equal'] for r in rows),
                timing_equal=all(abs(r['gap_difference_seconds']) <= GAP_SECONDS for r in rows),
                trace_equal=all(told(native['lines'][s]) == told(adapter['lines'][s]) for s in native['lines']),
                streams_equal=native['streams'] == adapter['streams'],
                complete=native['complete'] and adapter['complete'])


def run(record, out):
    from concurrent.futures import ThreadPoolExecutor
    from ardop.fidelity import write
    kit, root = record['kit'], Path(record['launch'][-1]); peaks = {}
    plan = [('control', 'ARQCALL', 2000, True), *((f'{call.lower()}-{width}', call, width, False) for call, width in CASES)]
    natives = {}
    def native(name, call, width, alone):
        for attempt in range(1, ATTEMPTS + 1):
            value = session(Native, kit, root, out / f'{name}-native-run-{attempt}', call, width, alone=alone)
            if value['late_ms'] <= LATE_MS and not value['stops']: break
        else: raise RuntimeError(f'{name}: the real-time reference did not keep up in {ATTEMPTS} runs; use an idle computer')
        return dict(value, attempts=attempt)
    with ThreadPoolExecutor(3) as pool:
        waiting = {item[0]: pool.submit(native, *item) for item in plan}
        natives = {name: future.result() for name, future in waiting.items()}
    def case(name, call, width, alone=False):
        native = natives[name]
        adapter = session(Ardop2, kit, root, out / f'{name}-adapter-run', call, width, alone=alone)
        value = dict(call=call, width=width, **compare(native, adapter, out, name))
        for side, items in native['sent'].items():
            for i, (_, samples) in enumerate(items):
                key = f'{name}-{side}{i:02d}-native.pcm16le'; samples.tofile(out / key)
                peaks[key] = int(np.abs(samples.astype(int)).max())
        value['trace_equal'] &= value['timing_equal']
        return value
    control, *contacts = [case(*item) for item in plan]; write(out / 'control-timing.json', control)
    passed = all(c['pcm_equal'] and c['trace_equal'] and c['streams_equal'] and c['complete'] for c in contacts)
    write(out / 'data-pcm.json', dict(cases=contacts, passed=passed))
    turnaround = dict(pcm_equal=all(c['pcm_equal'] for c in contacts), trace_equal=all(c['trace_equal'] for c in contacts),
                      response_observed=all(any(t['station'] == 'B' for t in c['transmissions']) for c in contacts),
                      gaps=[t['gap_difference_seconds'] for c in contacts for t in c['transmissions']])
    write(out / 'turnaround.json', turnaround)
    return dict(control=control, turnaround=turnaround, data_pcm=passed, peaks=peaks)
