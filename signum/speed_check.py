# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Compare retained protocol evidence against the pre-speed Python sources."""
import argparse
from contextlib import contextmanager, ExitStack
import copy
import cProfile
import importlib
import json
from pathlib import Path
import pstats
import struct
import sys
import types
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

REFERENCE = 'f318d67a526d9dbdf6dd68d0c93fc48ee37327c0'
MODULES = ('signum.audio', 'signum.staged', 'signum.endpoint', 'throughput_runner')


@contextmanager
def implementation(reference=None):
    saved = {name: importlib.import_module(name) for name in MODULES}
    try:
        if reference is not None:
            for name in MODULES:
                path = Path(reference) / (name.replace('.', '/') + '.py')
                module = types.ModuleType(name)
                module.__file__ = str(path)
                module.__package__ = name.rpartition('.')[0]
                sys.modules[name] = module
                if module.__package__:
                    setattr(sys.modules[module.__package__], name.rsplit('.', 1)[1], module)
                exec(compile(path.read_bytes(), str(path), 'exec'), module.__dict__)
        yield sys.modules['throughput_runner']
    finally:
        for name, module in saved.items():
            sys.modules[name] = module
            if '.' in name:
                setattr(sys.modules[name.rpartition('.')[0]], name.rsplit('.', 1)[1], module)


def protocol_observation(row):
    result = copy.deepcopy(row)
    # Runtime and process identities necessarily differ between two executions;
    # every protocol field and every other artifact hash remains in the comparison.
    result.pop('elapsed_wall_seconds', None)
    for name in [k for k in result if k.startswith(('cpu_', 'bench_cpu_'))]:
        result.pop(name)
    # Derived from the channel receipts, which stay compared; the reference predates it.
    result.pop('received_snr', None)
    result['artifacts'] = {name: value for name, value in result.get('artifacts', {}).items()
                           if name not in ('A/process.json', 'B/process.json')}
    # Sandbox policies name their own output directory; their bytes are compared
    # below with that directory normalized.
    for name in [n for n in result['artifacts'] if n.endswith('station.sb')]:
        result['artifacts'][name] = 'normalized'
    return result


def artifact_bytes(root, name):
    data = (root / name).read_bytes()
    if name.endswith('station.sb'):
        data = data.replace(str(root.resolve()).encode(), b'<run>')
    return data


def compare(left, right):
    from interop_sweep import canonical
    a, b = map(Path, (left, right))
    rows = [json.loads((root / 'observation.json').read_text()) for root in (a, b)]
    wanted, got = map(protocol_observation, rows)
    failures = []
    for side, row in zip(('reference', 'optimized'), rows):
        if row['infrastructure_status'] != 'ok' or not row.get('valid_protocol_observation'):
            failures.append(side + ' did not complete a valid protocol observation')
    if canonical(wanted) != canonical(got):
        failures.append('protocol observations differ')
    names = set(wanted['artifacts']) | set(got['artifacts'])
    for name in sorted(names):
        if not (a / name).is_file() or not (b / name).is_file():
            failures.append('missing artifact: ' + name)
        elif artifact_bytes(a, name) != artifact_bytes(b, name):
            failures.append('bytes differ: ' + name)
    elapsed = [r.get('elapsed_wall_seconds') for r in rows]
    return dict(identical=not failures, failures=failures, compared_artifacts=sorted(names),
                excluded_fields=['elapsed_wall_seconds', 'cpu_*', 'bench_cpu_*', 'artifacts.A/process.json',
                                 'artifacts.B/process.json'],
                wall_seconds=elapsed,
                speedup=elapsed[0] / elapsed[1] if all(elapsed) else None)


class DeterministicNative:
    """RX-dependent ticks, host admission, key transitions and binary delivery."""
    def __init__(self, side, peers, log):
        self.side, self.peers, self.log = side, peers, log
        self.n = self.admitted = 0
        self.pending = bytearray()
        self.queue = []
        self.commands = []
        peers[side] = self

    @staticmethod
    def reply(code, data=b''):
        from signum.host import crc
        body = bytes((4, code)) + (bytes((len(data) - 1,)) + data if code == 7 else
                                  data + b'\0' if code in (1, 2, 3) else b'')
        return dict(host=(b'\xaa\xaa' + (body + struct.pack('<H', crc(body))).replace(b'\xaa', b'\xaa\0')).hex())

    def request(self, text):
        from signum.host import crc
        if text == 'Q':
            return dict(mode=0, listen=0, mylevel=1)
        if text == 'F':
            return dict(host_pending=len(self.pending), native_arq=0,
                        native_free=65536-len(self.pending), admitted=self.admitted,
                        encoded_storage=len(self.pending))
        if text.startswith('T '):
            rx = int(text[2:])
            self.n += 1
            if self.pending and self.n % 37 == 0:
                blob = bytes(self.pending[:7])
                del self.pending[:7]
                self.peers['B' if self.side == 'A' else 'A'].queue.append((7, blob))
            tx = ((rx * 3 + self.n * 13) % 2401 - 1200) if self.n % 1600 < 600 else 0
            return dict(tx=tx)
        if text == 'S':
            if self.n % 24:
                raise ValueError('incorrect service cadence')
            self.log.write(f'service {self.n}\n'.encode())
            self.log.flush()
            return dict(state=0, caller=False, level=0, speed=0, rx_speed=0,
                        sending=False, pending=len(self.pending), remote='', link={})
        raw = bytes.fromhex(text[2:])
        if raw == b'JHOST4\r':
            return dict(host=b'\r\n'.hex())
        raw = raw[2:].replace(b'\xaa\0', b'\xaa')
        if crc(raw[:-2]) != int.from_bytes(raw[-2:], 'little'):
            raise ValueError('host CRC differs')
        command, data = bool(raw[1] & 1), raw[3:-2]
        self.commands.append((self.n, command, data.hex()))
        if not command:
            self.pending.extend(data)
            self.admitted += len(data)
        elif data.startswith(b'C '):
            for side, peer in self.peers.items():
                peer.queue.append((3, b'*** CONNECTED to ' + (b'N1CALL' if side == 'A' else b'N0CALL')))
        elif data == b'D':
            for peer in self.peers.values():
                peer.queue.append((3, b'*** DISCONNECTED fm peer'))
        elif data == b'G' and self.queue:
            return self.reply(*self.queue.pop(0))
        return self.reply(0)

    def close(self):
        self.log.close()


def standalone_endpoint():
    from signum.endpoint import Endpoint, Journal
    from signum.staged import PipeOwner
    peers = {}

    class Local(Endpoint):
        def __init__(self, descriptor, cell, side, root, emit):
            self.descriptor, self.cell, self.side = descriptor, cell, side
            self.now = self.sequence = self.host_sequence = 0
            self.next_event = None
            self.response_events = []
            self.got = bytearray()
            self.connected_sample = self.disconnected_sample = self.connected_report = None
            self.negotiated_bandwidth = self.terminal_type = self.first_delivery_sample = None
            self.host_pipe = False
            self.cleanup_status = 'ok'
            self.call = 'N0CALL' if side == 'A' else 'N1CALL'
            self.remote = 'N1CALL' if side == 'A' else 'N0CALL'
            self.config = root / side
            self.config.mkdir()
            (self.config / 'scratch').mkdir()
            self.pactor_state, self.delivered_levels, self.pending_admissions = {}, set(), []
            self.journal = Journal(emit)
            self.emit, self.emit_flow = self.journal.event, self.journal.flow
            native = DeterministicNative(side, peers, (self.config / 'adapter.log').open('xb'))
            self.owner = PipeOwner(None, 'pactor1', self.call, self.remote,
                                   native=native, capture_directory=self.config / 'scratch')

        def close(self):
            self.journal.flush()
            self.owner.close()
            (self.config / 'host-trace.json').write_text(json.dumps(self.owner.native.commands))

    return Local


def standalone_cell(directory):
    from signum.paths import descriptor
    from throughput_plan import build_plans
    from interop_kit import sha256
    with patch('signum.paths.validate'), patch('signum.paths.read_receipt', return_value={}):
        desc = descriptor('pactor1')
    with patch('sweep_backends.resolve', return_value=desc):
        cell = build_plans('throughput-hf/1', [dict(protocol='pactor1', stations=['signum'],
            pairs=[['signum', 'signum']], bandwidths_hz=[500])], disk_budget=2_000_000_000,
            root_seed='1' * 32, full=True, smoke=True, smoke_cells=1)['plans'][0]['cells'][0]
    capture = Path(directory) / 'synthetic-demand.json'
    capture.write_text('{"synthetic_round_bytes":256}\n')
    cell['resolved']['throughput_admissions'] = [dict(feeder=dict(native_round_demand=dict(
        maximum_bytes=256, coverage='all-enabled-native-rounds/1',
        capture=dict(path=str(capture), sha256=sha256(capture)))))] * 2
    return cell


def run(cell, directory, *, reference=None, standalone=False, profile=False):
    from interop_sweep import canonical
    directory = Path(directory)
    directory.mkdir()
    with implementation(reference) as runner, ExitStack() as stack:
        if standalone:
            stack.enter_context(patch.object(runner, 'revalidate', lambda c: None))
            endpoint = standalone_endpoint()
            stack.enter_context(patch.object(runner, 'endpoint_class', lambda d: endpoint))
        profiler = cProfile.Profile() if profile else None
        if profiler:
            profiler.enable()
        row = runner.observe(copy.deepcopy(cell), directory, None)
        if profiler:
            profiler.disable()
            profiler.dump_stats(str(directory.with_suffix('.prof')))
            with directory.with_suffix('.profile.txt').open('w') as stream:
                pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(50)
    (directory / 'observation.json').write_bytes(canonical(row) + b'\n')
    (directory / 'protocol-observation.json').write_bytes(canonical(protocol_observation(row)) + b'\n')
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path, required=True, help='sources extracted from ' + REFERENCE)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--standalone', action='store_true', help='deterministic native double; no ps or native setup')
    parser.add_argument('--plan', type=Path, help='fresh Linux throughput plan.json containing the real cell')
    parser.add_argument('--cell-index', type=int, default=0)
    parser.add_argument('--seconds', type=float, help='explicitly shorten both copies of the cell (minimum > 1)')
    parser.add_argument('--profile', action='store_true')
    args = parser.parse_args(argv)
    if args.standalone == bool(args.plan):
        parser.error('choose exactly one of --standalone and --plan')
    if args.seconds is not None and (not np.isfinite(args.seconds) or args.seconds <= 1):
        parser.error('--seconds must be finite and greater than one')
    if not args.standalone:
        from signum.build import require_platform
        require_platform()
    args.out.mkdir(parents=True, exist_ok=False)
    cell = standalone_cell(args.out) if args.standalone else json.loads(args.plan.read_text())['cells'][args.cell_index]
    seconds = args.seconds if args.seconds is not None else (1.1 if args.standalone else None)
    if seconds is not None:
        resolved = cell['resolved']
        resolved['observation_samples'] = round(seconds * 48000)
        resolved['deadlines']['close_seconds'] = .05 if args.standalone else 2
        resolved['workload']['post_close_seconds'] = .03 if args.standalone else 1
        resolved['capture_samples'] = resolved['observation_samples'] + round(48000 * (
            resolved['deadlines']['close_seconds'] + resolved['workload']['post_close_seconds'])) + 120
    if any(d['worker'].get('throughput', {}).get('endpoint') != 'signum-local/1'
           for d in cell['resolved']['endpoints']):
        parser.error('this comparison requires a Signum self cell')
    (args.out / 'cell.json').write_text(json.dumps(cell, sort_keys=True, indent=2) + '\n')
    from interop_kit import sha256
    (args.out / 'sources.json').write_text(json.dumps({label: {
        name: sha256(root / (name.replace('.', '/') + '.py')) for name in MODULES}
        for label, root in (('reference', args.reference), ('optimized', Path(__file__).resolve().parent.parent))},
        sort_keys=True, indent=2) + '\n')
    for name, reference in (('reference', args.reference), ('optimized', None)):
        print('Running ' + name, flush=True)
        run(cell, args.out / name, reference=reference, standalone=args.standalone, profile=args.profile)
    result = compare(args.out / 'reference', args.out / 'optimized')
    (args.out / 'comparison.json').write_text(json.dumps(result, sort_keys=True, indent=2) + '\n')
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result['identical'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
