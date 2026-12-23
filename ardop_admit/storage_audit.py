# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Bounded IPC rejection regressions; no native qualification claim."""
import argparse
import ast
import io
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

from ardop.host import PENDING_ITEM_CHARGE, PENDING_LIMIT
from ardop.limits import REQUEST_LINE_BYTES, RESPONSE_BYTES, PCM_BLOCK_BYTES, json_bytes
from ardop_admit import HERE, files
from ardop_admit.storage_probe import worker_classes
from interop_kit import sha256, write_receipt


class Input:
    def __init__(self, wire):
        self.buffer = io.BufferedReader(io.BytesIO(wire))
        self.lines = []
        self.raw_bytes = 0
        self.read_sizes = []

    def readline(self, limit):
        if limit != 131073:
            raise ValueError('request line read is not bounded')
        line = self.buffer.readline(limit)
        self.lines.append(len(line))
        return line

    def read(self, n):
        self.read_sizes.append(n)
        blob = self.buffer.read(n)
        self.raw_bytes += len(blob)
        return blob


def observe(wire, levels_path=None):
    path = HERE.parent/'ardop/worker.py'
    tree = ast.parse(path.read_text())
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('exact', 'main')]
    if [n.name for n in nodes] != ['exact', 'main']:
        raise ValueError('worker entry layout differs')
    stream = Input(wire)
    native_calls = []

    def forbidden_native(*args):
        native_calls.append(True)
        raise AssertionError('invalid IPC entered native modem')

    station = SimpleNamespace(complete=forbidden_native, rx=forbidden_native, timer=forbidden_native)
    scope = dict(sys=SimpleNamespace(argv=['worker', 'ardopcf', 'unused'],
                                    stdin=SimpleNamespace(buffer=stream),
                                    stdout=SimpleNamespace(buffer=io.BytesIO())),
                 os=SimpleNamespace(environ={'HFINTEROP_ARDOP_LEVELS': str(levels_path)} if levels_path else {}),
                 Path=Path, install_linux=lambda: None, audit=lambda: None,
                 ArdopB=lambda artifact: station, BoundaryWorker=worker_classes(), json=json,
                 REQUEST_LINE_BYTES=REQUEST_LINE_BYTES, RESPONSE_BYTES=RESPONSE_BYTES,
                 PCM_BLOCK_BYTES=PCM_BLOCK_BYTES, json_bytes=json_bytes, OWN_LEVELS=())
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), scope)
    try:
        scope['main']()
    except ValueError as exc:
        error = str(exc)
    else:
        raise ValueError('expected worker rejection missing')
    return dict(line_bytes=stream.lines, raw_bytes_before_rejection=stream.raw_bytes,
                requested_read_sizes=stream.read_sizes, error=error, native_calls=len(native_calls))


def counterexamples():
    lines, audio = [], []
    for multiple in (1, 2, 8):
        size = 131072 * multiple + 1
        row = observe(b'{"op":"stop"}' + b' '*(size-14) + b'\n')
        if row['error'] != 'oversized request' or row['line_bytes'] != [131073]:
            raise ValueError('request-line allocation regression')
        lines.append(dict(offered_bytes=size, **row))
    for n in (484, 480*16, 480*256):
        wire = json.dumps(dict(op='barrier', at=n, n=n, host=[])).encode() + b'\n' + bytes(n*8)
        row = observe(wire)
        if (row['error'] != 'invalid interval' or row['raw_bytes_before_rejection']
                or row['requested_read_sizes'] or row['native_calls']):
            raise ValueError('PCM allocation regression')
        audio.append(dict(n=n, **row))
    return dict(request_lines=lines, pcm=audio)


def run(out):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    paths = [HERE.parent/'ardop'/name for name in ('worker.py', 'host.py', 'ipc.py', 'native.py', 'audio.py', 'limits.py', 'pep.py',
                                                 'ardopcf/bridge.c')]
    bound = files(*paths, Path(__file__), HERE/'storage_probe.py')
    observed = counterexamples()
    result = dict(schema='hfinterop.ardop-ipc-storage-audit/2', admission=False, complete=True,
                  aggregate_bound_bytes=None, failed_gates=[],
                  execution='exact worker main/exact/class ASTs; in-memory input; native constructor and isolation stubs',
                  pending=dict(limit=PENDING_LIMIT, item_charge=PENDING_ITEM_CHARGE,
                               maximum_empty_items=PENDING_LIMIT//PENDING_ITEM_CHARGE),
                  observations=observed, source_files=bound,
                  inference='readline(131073) caps the allocation before the unchanged 131072-byte rejection. '
                            'Shared interval/stage validation rejects invalid n before exact(n*8); '
                            'accepted reads are at most 3840 bytes. The historical oversized inputs '
                            'now reject with the same errors and no PCM consumption or native calls. '
                            'This proves the IPC input gate only, not aggregate storage.',
                  deferred=['aggregate native/Python/transient storage proof', 'rate ceilings',
                            'shared manifest assembler', 'installed-worker PEP integration',
                            'four feeder witnesses', 'full manifests', 'throughput admissions', 'full-receipt self-pairs'])
    for name, expected in bound.items():
        target = out/'tooling'/Path(name).relative_to(HERE.parent)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(name, target)
        if sha256(target) != expected:
            raise ValueError('audit source changed during archival')
    write_receipt(out/'assessment.json', result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    args = parser.parse_args()
    result = run(args.out)
    print(json.dumps(dict(failed_gates=result['failed_gates'], assessment=str(args.out/'assessment.json'))))
    return 2 if result['failed_gates'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
