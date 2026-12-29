# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Native round demand of an hfmodem staged pipe, from the program's own ROUND reports.

The program lists its enabled modes at each width, each data mode with the most new host bytes
one round takes with compression off. Every data mode is held through a clean self-pair with
compression off, once with host pending bounded at the shared HIGH limit and once at a 65536-byte
reference, until it takes that declared window or everything queued. When the throughput cells
turn compression on and the program can compress, each mode is also held at the cells' setting,
which has no declared bound. FLOW follows every request, so each keying sits between two FLOW
replies; the capture keeps each request that keyed or moved host pending. Two runs must capture
the same bytes."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

from interop_ipc import HostSuspended
from interop_kit import sha256
from single_impl.contracts import HFMODEM, KITS
from throughput_workload import HIGH

SCHEMA = 'hfinterop.hfmodem-round-demand/5'
COVERAGE = 'all-enabled-native-rounds/1'
REFERENCE = 65536
BOUNDS = (HIGH, REFERENCE)
# Station A's held keyings that take new data, before a probe that has not reached its target
# ends; an undeclared probe always runs this far. Repeats and empty keyings are left to the backstop.
KEYING_CAP = 64
# The declared window holds with compression off.
DECLARED = 'OFF'
# Each SEND carries a length, so SENDs of other sizes can hold a round just below its window;
# whole multiples of 255 bytes let every declared probe reach it.
SEND_BYTES = 16*255
# The compressed probe measures what throughput cells will see, so it feeds their 256-byte
# chunks, split to fill the queue as theirs are.
CELL_SEND_BYTES = 256
# A clean self-pair connects well inside this; a link that does not is a failed probe, not a slow one.
CONNECT_SECONDS = 600
# Ends a probe whose pipe stops keying: 225 simulated seconds for each of station A's capped keyings.
BACKSTOP_SECONDS = 4*3600
MODES_SECONDS = 120
# Enough that no probe within the keying cap runs dry: a full queue per keying, plus one SEND.
PAYLOAD_BYTES = (KEYING_CAP+1)*REFERENCE + SEND_BYTES
EMPTY = dict(pending=0, admitted=0)
NO_ROUNDS = 'program reports no round identity'


def inventory(lines):
    """A MODES reply as ({mode-id: data|control}, {data mode-id: declared window}, compresses)."""
    if not lines or lines[-1] not in ('compression yes', 'compression none'):
        raise ValueError('MODES reply lacks its compression line')
    kinds, windows = {}, {}
    for line in lines[:-1]:
        fields = line.split()
        data = len(fields) == 3 and fields[1] == 'data' and fields[2].isdigit() and int(fields[2]) > 0
        if not (data or fields[1:] == ['control']) or fields[0] in kinds:
            raise ValueError(f'malformed MODES line {line!r}')
        kinds[fields[0]] = fields[1]
        if data:
            windows[fields[0]] = int(fields[2])
    if not kinds:
        raise ValueError('empty MODES reply')
    return kinds, windows, lines[-1] == 'compression yes'


def reaches(taken, pending, window, bound):
    """Whether one declared keying, taking `taken` with `pending` queued before it, ends its probe.
    It takes the window; or the window exceeds what whole SENDs queue at the bound, so any new
    data stands and the 65536 probe decides; or it takes a queue as full as whole SENDs allow,
    which then limited the take, not the program."""
    if window > bound - bound % SEND_BYTES:
        return taken > 0
    return taken == window or taken == pending > bound - SEND_BYTES


def rounds(row):
    """A row's ROUND reports as (sample, mode, host bytes taken, frame bytes)."""
    found = []
    for line in row['lines']:
        if line.startswith('ROUND '):
            _, sample, mode, taken, capacity = line.split()
            if min(int(taken), int(capacity)) < 0:
                raise ValueError(f'malformed ROUND line {line!r}')
            found.append((int(sample), mode, int(taken), int(capacity)))
    return found


def keying_errors(row, table, hold):
    """Contract violations within one keying row, whatever the FLOW ledger says."""
    errors = set()
    found = rounds(row)
    if row['lines'].count('PTT ON') != 1 or not found:
        errors.add('a keying needs exactly one PTT ON and its ROUND')
    modes = [mode for _, mode, _, _ in found]
    if len(modes) != len(set(modes)):
        errors.add('ROUND repeats a mode within one keying')
    for sample, mode, taken, _ in found:
        if sample != row['sample']:
            errors.add('ROUND sample differs from its keying')
        if mode not in table:
            errors.add(f'ROUND mode {mode} is not in MODES {row["width"]}')
        elif table[mode] == 'control' and taken:
            errors.add(f'control mode {mode} took host bytes')
        elif table[mode] == 'data' and mode != hold:
            errors.add(f'ROUND in data mode {mode} while holding {hold}')
    return errors


def assess(header, rows):
    """Re-derive every round, the per-width maximum and the contract violations."""
    if header.get('schema') != SCHEMA:
        raise ValueError('round demand capture schema differs')
    if header['kit'] not in HFMODEM:
        raise ValueError('round demand capture names no hfmodem kit')
    errors = set()
    if sorted(header['compression']) != sorted(header['modes']):
        errors.add('round demand capture compression settings differ from its widths')
    refused = {width: header['refusals'][width] for width, lines in header['modes'].items() if lines is None}
    errors.update(f'MODES {width} refused: {reason}' for width, reason in refused.items())
    if len(refused) == len(header['modes']):
        return dict(maxima={}, errors=sorted(errors | {NO_ROUNDS}))
    if sorted(header['modes']) != sorted(map(str, KITS[header['kit']]['settings'])):
        errors.add('MODES widths differ from the kit settings')
    listed = {width: inventory(lines) for width, lines in header['modes'].items() if lines is not None}
    probes = {(width, mode, bound, label) for width, (_, windows, compresses) in listed.items()
              for mode in windows for bound in BOUNDS
              for label in ('declared', 'undeclared')[:1+(compresses and header['compression'][width] != DECLARED)]}
    ledgers, owed, takes, ends = {}, {}, {}, {}
    for row in rows:
        probe = row['width'], row['hold'], row['bound'], row['label']
        if probe not in probes:
            errors.add(f'unexpected probe {probe}')
            continue
        if 'end' in row:
            if probe in ends:
                errors.add(f'probe {probe} ends twice')
            ends[probe] = row['end']
            continue
        if probe in ends:
            errors.add(f'probe {probe} has rows after its end')
        key = *probe, row['endpoint']
        if row['before'] != ledgers.get(key, EMPTY):
            errors.add('FLOW ledger is not continuous')
        ledgers[key] = row['after']
        added = row['after']['admitted'] - row['before']['admitted']
        drop = row['before']['pending'] + added - row['after']['pending']
        if drop < 0:
            errors.add('host pending rose without admission')
        if max(row['before']['pending'], row['after']['pending']) > row['bound']:
            errors.add('host pending exceeded the probe bound')
        if row['endpoint'] == 'A' and row['label'] == 'declared' and added % SEND_BYTES:
            errors.add('declared probe admitted a partial SEND')
        prior = owed.get(key, 0)
        owed[key] = prior + drop
        if not row['lines']:
            continue
        errors |= keying_errors(row, listed[row['width']][0], row['hold'])
        found = rounds(row)
        if sum(taken for _, _, taken, _ in found) != owed[key]:
            errors.add('ROUND host bytes differ from the pending drop since the previous keying')
        owed[key] = 0
        held = [taken for _, mode, taken, _ in found if mode == row['hold']]
        if row['endpoint'] == 'A':
            takes.setdefault(probe, []).extend((taken, row['before']['pending'] + prior) for taken in held)
        elif any(held):
            errors.add('station B took host bytes in the held mode')
    if any(owed.values()):
        errors.add('host pending fell without a ROUND')
    largest = {probe: n for probe, series in takes.items() if (n := max((t for t, _ in series), default=0))}
    for width, mode, bound, label in sorted(probes):
        probe, name = (width, mode, bound, label), f'{label} probe {mode} at {width} Hz, bound {bound}'
        series = takes.get(probe, [])
        taken = [t for t, _ in series]
        if probe not in ends:
            errors.add(f'{name} has no end')
        elif ends[probe] is not None:
            errors.add(f'{name} ended {ends[probe]}')
        if probe not in largest:
            errors.add(f'{name} took no new host bytes')
        if sum(map(bool, taken)) > KEYING_CAP:
            errors.add(f'{name} keyed past the keying cap')
        if label == 'undeclared':
            errors.add('compressed round demand is undeclared')
            continue
        window = listed[width][1][mode]
        if any(t > window for t in taken):
            errors.add(f"{name}: take exceeds the program's declared window")
        elif not any(reaches(t, pending, window, bound) for t, pending in series):
            errors.add(f'{name}: declared window not reached')
        reference = largest.get((width, mode, REFERENCE, label), 0)
        # Past the HIGH probe's whole-SEND capacity only the bench's SEND size limits it, not the
        # program, and cells queue finer: the 65536 probe alone then decides.
        if bound == HIGH and window <= HIGH - HIGH % SEND_BYTES and largest.get(probe, 0) < reference:
            errors.add('host-queue-round-shortened')
    maxima = {width: max((n for (w, *_), n in largest.items() if w == width), default=None) for width in listed}
    return dict(maxima=maxima, errors=sorted(errors))


def read_capture(path):
    with Path(path).open() as stream:
        header = json.loads(next(stream))
        return header, [json.loads(line) for line in stream]


def validate(evidence, descriptor=None, setting=None, enabled=None, compression=None):
    """Errors in an hfmodem kit's round demand evidence, re-derived from its capture; `compression`
    is the cell's own setting, which the evidence must have been measured at."""
    if compression is None:
        return ['round demand needs the cell compression setting']
    errors = []
    try:
        header, rows = read_capture(evidence['capture']['path'])
        replay = evidence['replay']
        if sha256(replay['path']) != replay['sha256'] or replay['sha256'] != evidence['capture']['sha256']:
            errors.append('round demand replay differs')
        if evidence['kit'] != header['kit']:
            errors.append('round demand evidence names another kit than its capture')
        widths = [str(setting)] if setting is not None else list(header['compression'])
        if any(header['compression'][width] != evidence['compression'] for width in widths):
            errors.append('round demand evidence names another compression setting than its capture')
        if evidence['compression'] != compression:
            errors.append('round demand was measured at another compression setting than the cell')
        if descriptor is not None:
            recorded = descriptor['source_receipt']
            if header['kit'] != recorded['kit']:
                errors.append('round demand capture names another kit')
            if header['implementation'] != recorded['implementation']:
                errors.append('round demand capture names another hfmodem commit than setup')
            if header['station_argv'] != descriptor['worker']['argv']:
                errors.append('round demand station differs from setup')
        if enabled is not None and setting is not None:
            listed = header['modes'].get(str(setting))
            data = sorted(inventory(listed)[1]) if listed else None
            if sorted(m['id'] for m in enabled if m.get('kind') == 'data') != data:
                errors.append('admission data modes differ from MODES')
        measured = assess(header, rows)
        errors.extend(measured['errors'])
        maxima = [n for n in measured['maxima'].values() if n is not None]
        expected = measured['maxima'].get(str(setting)) if setting is not None else max(maxima, default=None)
        if NO_ROUNDS not in measured['errors'] and expected != evidence['maximum_bytes']:
            errors.append('round demand capture maximum differs')
    except (KeyError, TypeError, ValueError, OSError, StopIteration, AttributeError) as exc:
        errors.append(f'invalid round demand capture: {exc}')
    return sorted(set(errors))


def modes(kit, worker, width):
    """The program's MODES reply lines at one width, or None and why it refused."""
    from single_impl.hfmodem import Kit
    with tempfile.TemporaryDirectory() as home:
        process = Kit(kit).station(worker, home, str(width), 'N0CALL', 'N1CALL', 'true', 'OFF')
        try:
            out, _ = process.communicate(f'MODES {width}\n'.encode(), timeout=MODES_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            return None, f'no reply within {MODES_SECONDS} s'
    size = struct.unpack('<I', out[:4])[0] if len(out) >= 4 else None
    if size is None or len(out) < 4+size:
        return None, f'no reply (exit status {process.returncode})'
    lines = out[4:4+size].decode('utf-8', 'replace').splitlines()
    try:
        inventory(lines)
    except ValueError:
        return None, 'error reply: ' + ' | '.join(lines)
    return lines, None


def probe_class():
    from throughput_runner import FlowProcess

    class Probe(FlowProcess):
        """FLOW after every request: a keying's FLOW pair brackets exactly the request that keyed."""
        def __init__(self, *args, ledger):
            self.ledger, self.flowed = ledger, EMPTY
            super().__init__(*args)

        def request(self, command, samples=None, at=None, reply_samples=0):
            out = super().request(command, samples, at, reply_samples)
            if command.startswith('FLOW '):
                return out
            events = self.response_events
            super().request(f'FLOW {self.now}')
            fields, = (e.split() for e in self.response_events if e.startswith('FLOW '))
            after = dict(pending=int(fields[2]), admitted=int(fields[5]))
            lines = [e for e in events if e == 'PTT ON' or e.startswith('ROUND ')]
            if lines or after != self.flowed:
                self.ledger.append(dict(endpoint=self.side, sample=self.now, before=self.flowed, after=after, lines=lines))
            self.flowed, self.response_events = after, events
            return out
    return Probe


class Watch:
    """Watches a held probe's growing ledger: the reason to stop and how many rows to keep, or None.
    A declared probe stops at station A's first keying that reaches its window; an undeclared one
    (window None) runs to the keying cap."""
    def __init__(self, kinds, mode, window, bound):
        self.kinds, self.mode, self.window, self.bound = kinds, mode, window, bound
        self.keyings, self.seen, self.owed = 0, 0, 0

    def __call__(self, ledger):
        for index in range(self.seen, len(ledger)):
            row = ledger[index]
            found = rounds(row)
            if any(self.kinds.get(m) == 'data' and m != self.mode for _, m, _, _ in found):
                return 'held-mode-not-kept', index+1
            if row['endpoint'] != 'A':
                continue
            before, after = row['before'], row['after']
            prior = self.owed
            self.owed += before['pending'] + after['admitted'] - before['admitted'] - after['pending']
            if not row['lines']:
                continue
            self.owed = 0
            takes = [(n, before['pending'] + prior) for _, m, n, _ in found if m == self.mode]
            if not takes:
                continue
            taken = takes[0][0]
            self.keyings += taken > 0
            if self.window is not None and taken > self.window:
                return 'window-exceeded', index+1
            if self.window is not None and reaches(*takes[0], self.window, self.bound):
                return None, index+1
            if self.keyings >= KEYING_CAP:
                return ('declared-window-not-reached' if self.window is not None else None), index+1
        self.seen = len(ledger)


def probe(cell, mode, bound, kinds, window):
    """One clean self-pair holding `mode`, its host queue topped up to `bound`: the FLOW ledger
    rows, then an end row. With a declared window it runs with compression off until A takes the
    window or everything queued; without one it runs at the cell's own setting to the keying cap."""
    from interop_channel import Duplex, spec_from_dict
    from interop_sweep import RATE
    from sweep_runner import ProtocolEnd, SampleClock
    from throughput_workload import Feeder, Payload
    descriptor = cell['resolved']['endpoints'][0]
    held = dict(descriptor, worker=dict(descriptor['worker'], argv=[*descriptor['worker']['argv'], '--hold-mode', mode]))
    label = 'declared' if window is not None else 'undeclared'
    controls = dict(cell['resolved']['native_controls'], **dict(compression=DECLARED) if window is not None else {})
    cell = dict(cell, resolved=dict(cell['resolved'], endpoints=[held, held], native_controls=controls))
    channel = Duplex(spec_from_dict(cell['channel']),
                     spec_from_dict(cell['reverse_channel']) if cell['reverse_channel'] else None, staged=True)
    ledger, ends, feeder = [], {}, None
    deadline = round(BACKSTOP_SECONDS*RATE)
    stop = Watch(kinds, mode, window, bound)

    def check():
        for end in ends.values():
            end.got.clear()
            if end.terminal_type or end.disconnected_sample is not None:
                raise ProtocolEnd(end.terminal_type or 'unexpected-disconnect', clock.now, 'demand')

    def before_host(endpoint, at):
        if feeder is not None and endpoint is ends['A']:
            feeder.settle(at)
            feeder.stage(at, deadline=deadline)

    def after_round(endpoint, at):
        if feeder is not None and endpoint is ends['A']:
            feeder.settle(at)

    Probe = probe_class()
    end, keep = 'simulated-backstop', None
    with ExitStack() as stack, tempfile.TemporaryDirectory() as root:
        try:
            for side in ('A', 'B'):
                ends[side] = Probe(held, cell, side, Path(root), lambda event: None, ledger=ledger)
                stack.callback(ends[side].close)
            clock = SampleClock(ends, channel, check=check, before_endpoint_host=before_host, after_round=after_round)
            while clock.now < RATE:
                clock.step(RATE)
            clock.command('A', 'CONNECT', clock.now)
            connect_by = min(deadline, clock.now + round(CONNECT_SECONDS*RATE))
            while not all(e.connected_sample is not None for e in ends.values()):
                if clock.now >= connect_by:
                    raise ProtocolEnd('did-not-connect', clock.now, 'connect')
                clock.step(connect_by)
            clock.finish()
            send = dict(chunk=SEND_BYTES, whole=True) if window is not None else dict(chunk=CELL_SEND_BYTES)
            feeder = Feeder(Payload('A', PAYLOAD_BYTES), ends['A'], lambda event: None, native_bound=REFERENCE,
                            high=bound, **send)
            while (result := stop(ledger)) is None and clock.now < deadline:
                if feeder.offered + feeder.queued_bytes + feeder.reserved_bytes == PAYLOAD_BYTES:
                    raise ProtocolEnd('payload-exhausted', clock.now, 'demand')
                clock.step(min(deadline, clock.now+480))
                clock.finish()
            if result:
                end, keep = result
        except ProtocolEnd as exc:
            end = exc.kind
        except TimeoutError as exc:
            end = 'host-suspended' if isinstance(exc, HostSuspended) else 'ipc-watchdog'
        except (EOFError, OSError, ValueError):
            end = 'adapter-error'
    identity = dict(width=str(cell['bandwidth_hz']), hold=mode, bound=bound, label=label)
    return [dict(identity, **row) for row in ledger[:keep]] + [dict(identity, end=end)]


def contact(kit, width, selection):
    """A clean self-pair at one width, from the throughput plan's own spec for the selection, so it
    carries the native controls, compression included, that the cells run with."""
    from interop_sweep import expand
    from single_impl.hfmodem import DRIVE_CONTACT
    from throughput_plan import setting_spec
    spec = setting_spec(selection, [kit, kit], width, root_seed='0'*32, disk_budget=2_000_000_000)
    spec.update(scenarios=[DRIVE_CONTACT['scenario']], realization_group='hfmodem-demand/1',
                retention='all-audio', channel=DRIVE_CONTACT['channel'])
    only, = expand(spec)['cells']
    return only


def selected(kit, selections=None):
    """The kit's self-pair selection: from a throughput selection list, or the plain --setting one."""
    plain = dict(protocol=KITS[kit]['protocol'], stations=[kit], pairs=[[kit, kit]])
    for selection in selections or [plain]:
        if selection['protocol'] == plain['protocol'] and kit in selection['stations']:
            return selection
    raise ValueError(f'selection names no {kit} self-pair')


def capture(kit, path, selection=None):
    """Write one complete capture: the header, then every probe's rows."""
    selection = selection or selected(kit)
    cells = {str(width): contact(kit, width, selection) for width in KITS[kit]['settings']}
    descriptor = next(iter(cells.values()))['resolved']['endpoints'][0]
    replies = {width: modes(kit, descriptor['worker'], width) for width in cells}
    header = dict(schema=SCHEMA, kit=kit, implementation=descriptor['implementation'],
                  station_argv=descriptor['worker']['argv'],
                  compression={width: cell['resolved']['native_controls']['compression'] for width, cell in cells.items()},
                  modes={width: lines for width, (lines, _) in replies.items()},
                  refusals={width: reason for width, (_, reason) in replies.items() if reason})
    with Path(path).open('x') as output:
        output.write(json.dumps(header, sort_keys=True)+'\n')
        for width, (lines, _) in replies.items():
            kinds, windows, compresses = inventory(lines) if lines else ({}, {}, False)
            for mode, window in windows.items():
                for bound in BOUNDS:
                    for declared in (window, None)[:1+(compresses and header['compression'][width] != DECLARED)]:
                        for row in probe(cells[width], mode, bound, kinds, declared):
                            output.write(json.dumps(row, sort_keys=True)+'\n')


def produce(kit, out, selection=None):
    out.mkdir(parents=True)
    first, second = out/'capture.jsonl', out/'replay.jsonl'
    capture(kit, first, selection)
    capture(kit, second, selection)
    header, rows = read_capture(first)
    measured = assess(header, rows)
    shared = dict(kit=kit, capture=dict(path=str(first.resolve()), sha256=sha256(first)),
                  replay=dict(path=str(second.resolve()), sha256=sha256(second)))
    evidence = {width: dict(shared, maximum_bytes=measured['maxima'].get(width), compression=header['compression'][width],
                            coverage=COVERAGE if not measured['errors'] else 'incomplete')
                for width in map(str, KITS[kit]['settings'])}
    errors = sorted({e for width, value in evidence.items()
                     for e in validate(value, setting=width, compression=value['compression'])})
    return dict(evidence=evidence, errors=errors,
                reason_code=('host-queue-demand-exceeded' if any((v['maximum_bytes'] or 0) > HIGH for v in evidence.values())
                             else 'native-round-demand-unverified' if errors else None))


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kit', choices=HFMODEM, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--selection', type=Path,
                        help='the throughput --selection JSON, so probes run at its native controls')
    args = parser.parse_args(argv)
    if args.out.exists():
        parser.error(f'{args.out} exists; name a new --out directory')
    selection = selected(args.kit, json.loads(args.selection.read_text())) if args.selection else None
    result = produce(args.kit, args.out, selection)
    (args.out/'evidence.json').write_text(json.dumps(result, indent=2, sort_keys=True)+'\n')
    print(json.dumps(dict(evidence=str(args.out/'evidence.json'), errors=result['errors'],
                          reason_code=result['reason_code'])))
    return 2 if result['reason_code'] else 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
