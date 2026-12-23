# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Compare the Burst adapter with Besra driven as its own radio link drives it."""
import json
import multiprocessing
import multiprocessing.connection
import os
from pathlib import Path

import numpy as np

from ardop import besra_reference
from ardop.burst import station_commands
from ardop.contracts import local_module

KIT = Path(__file__).resolve().parent.name
station = local_module(KIT, 'station')
BesraBurst, seed_marks = station.Station, station.seed_marks

CASES = (('ARQCALL', 500), ('BURSTCALL', 1000), ('ARQCALL', 2000), ('BURSTCALL', 2000))
DATA = dict(A=bytes(range(256)) * 6, B=bytes(reversed(range(256))) * 3)


class Native:
    """Pinned modem, host server and receivers, with no adapter code in the path."""

    def __init__(self):
        from hfmodem.besra.arq.modem import BesraModem
        from hfmodem.besra.host.server import HostServer
        from hfmodem.besra.radio import RollingDecoder
        self.modem = BesraModem(threaded=False); self.server = HostServer(self.modem, quiet=True)
        self.lines = []; self.end = 0; self.at = 0; self.wave = np.zeros(12000 * 125, '<i2')
        self.server._send_cmd = lambda text: self.lines.append('CMD ' + text)
        self.server._send_data = lambda tag, blob: self.lines.append('DATA ' + tag + ' ' + blob.hex())
        self.modem.audio_out = self.emit; self.modem.start(self.server, threaded=False)
        self.receiver = RollingDecoder(self.modem._demod, lambda at, frame: self.modem.receive_frames([frame]), resample=False)

    def emit(self, samples):
        start = max(self.at // 4, self.end); self.end = start + len(samples); self.wave[start:self.end] = samples

    def host(self, command, at): self.server._dispatch(command)
    def data(self, blob, at): self.modem.transmit(blob)

    def complete(self, at):
        self.at = at; self.modem._clock = at / 48000
        if self.modem._session is not None: self.modem._session._now = at / 48000

    def rx(self, heard, at):
        self.receiver.push(heard); self.receiver.pump(); self.receiver.rest(self.modem.receive_stream(heard))

    def timer(self, at):
        if at // 4 >= self.end: self.modem.tick(at / 48000)

    def output(self, count): return self.wave[self.at // 4:self.at // 4 + count]
    def events(self): lines, self.lines = self.lines, []; return lines


class Adapter:
    def __init__(self, root): self.station = BesraBurst(root); self.host, self.data = self.station.host, self.station.data
    def complete(self, at): self.station.complete(at)
    def rx(self, heard, at): self.station.rx(heard.astype(float) / 32768, at)
    def timer(self, at): self.station.timer(at)
    def output(self, count): return np.rint(self.station.output(count) * 32768).astype('<i2')
    def events(self): return [e for e in self.station.events() if e.startswith(('CMD ', 'DATA '))]


def contact(make, call, width):
    stations = {label: make() for label in ('A', 'B')}; seed_marks(20261222)
    pcm = {label: [np.zeros(600, '<i2')] for label in stations}; lines = {label: [] for label in stations}
    got = {label: b'' for label in stations}; phase, at, n = 'warm', 0, 120
    for label, station in stations.items():
        for command in station_commands(KIT, f'N0{label * 3}', width): station.host(command, 0)
        lines[label] += [(0, e) for e in station.events()]
    air = {label: np.zeros(12000 * 125, '<i2') for label in stations}
    while at < 48000 * 120 and phase != 'closed':
        for label, station in stations.items():
            x = station.output(n); pcm[label].append(x.copy()); start = at // 4 + 600; air[label][start:start + n] = x
        at += 4 * n
        for label, station in stations.items():
            other = 'B' if label == 'A' else 'A'
            station.complete(at); station.rx(air[other][at // 4 - n:at // 4], at)
            if at == 48000 and label == 'A': station.host(f'{call} N0BBB 5', at); phase = 'call'
            station.timer(at)
            for event in station.events():
                lines[label].append((at, event))
                if event.startswith('DATA ARQ '): got[label] += bytes.fromhex(event[9:])
        opened = all(any('BURST-STREAM CONNECTED' in e for _, e in lines[label]) for label in stations)
        if phase == 'call' and opened: stations['A'].data(DATA['A'], at); phase = 'A->B'
        elif phase == 'A->B' and got['B'] == DATA['A']: stations['B'].data(DATA['B'], at); phase = 'B->A'
        elif phase == 'B->A' and got['A'] == DATA['B']: stations['A'].host('DISCONNECT', at); phase = 'close'
        elif phase == 'close' and all(any(e == 'CMD DISCONNECTED' for _, e in lines[label]) for label in stations): phase = 'closed'
    return {label: np.concatenate(parts) for label, parts in pcm.items()}, lines, phase == 'closed'


def contacts(root, out):
    """Every case on both sides, in separate processes because a contact takes most of a minute."""
    make = dict(native=Native, adapter=lambda: Adapter(root)); work = [(side, *case) for case in CASES for side in make]
    path = lambda side, call, width: out / f'{call.lower()}-{width}-{side}.json'
    def one(side, call, width):
        pcm, lines, done = contact(make[side], call, width)
        for label, samples in pcm.items(): samples.tofile(out / f'{call.lower()}-{width}-{label}-{side}.pcm16le')
        path(side, call, width).write_text(json.dumps(dict(lines=lines, done=done)))
    fork = multiprocessing.get_context('fork'); running = []
    for item in work:
        while len(running) >= max(1, min(4, os.cpu_count() or 1)):
            multiprocessing.connection.wait([p.sentinel for p in running]); running = [p for p in running if p.is_alive()]
        running.append(fork.Process(target=one, args=item)); running[-1].start()
    for process in running: process.join()
    missing = [item for item in work if not path(*item).exists()]
    if missing: raise RuntimeError(f'Burst reference contacts did not finish: {missing}')
    return {item: json.loads(path(*item).read_text()) for item in work}


def run(record, out):
    from ardop.fidelity import write
    root = record['source_copy']
    result = besra_reference.run(record, out, BesraBurst)
    peaks = {path.name: int(np.abs(np.fromfile(path, '<i2').astype(int)).max()) for path in sorted(out.glob('*-native.pcm16le'))}
    rows = []; results = contacts(root, out)
    for call, width in CASES:
        sides = {side: results[side, call, width] for side in ('native', 'adapter')}
        pcm = {(side, label): np.fromfile(out / f'{call.lower()}-{width}-{label}-{side}.pcm16le', '<i2') for side in sides for label in 'AB'}
        for label in 'AB': peaks[f'{call.lower()}-{width}-{label}-native.pcm16le'] = int(np.abs(pcm['native', label].astype(int)).max())
        rows.append(dict(call=call, width=width, tolerance_pcm16=0, tolerance_bus_samples=0, complete=all(v['done'] for v in sides.values()),
                         pcm_equal=all(np.array_equal(pcm['native', k], pcm['adapter', k]) for k in 'AB'),
                         trace_equal=sides['native']['lines'] == sides['adapter']['lines']))
    passed = all(r['pcm_equal'] and r['trace_equal'] and r['complete'] for r in rows)
    write(out / 'burst-pcm.json', dict(cases=rows, passed=passed))
    data = json.loads((out / 'data-pcm.json').read_text())
    data.update(burst=rows, passed=data['passed'] and passed); write(out / 'data-pcm.json', data)
    for key in ('pcm_equal', 'trace_equal'): result['turnaround'][key] &= passed
    write(out / 'turnaround.json', result['turnaround'])
    result.update(data_pcm=result['data_pcm'] and passed, peaks=peaks)
    return result
