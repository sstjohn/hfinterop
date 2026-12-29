# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Speed-pass identity checks; direct execution needs no ps or native kit."""
from contextlib import ExitStack
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
from types import FunctionType, SimpleNamespace as NS
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import numpy as np
from scipy import fft
from channel_filters import AnalyticFilter, TAPS, TILE, coefficients
from shrike.flow import NativeFlow, retained_bytes
from throughput_runner import journal_log_bytes
import sweep_runner


class ReferenceFilter:
    """Overlap-save path without the silent-tile shortcut."""
    def __init__(self):
        self.history = np.zeros(TAPS-1)
        self.pending = np.empty(0)
        self.ready = np.zeros(TILE, dtype=complex)
        self.nfft = fft.next_fast_len(TAPS-1+TILE)
        self.response = fft.fft(coefficients(), self.nfft, workers=1)

    def process(self, samples):
        self.pending = np.concatenate((self.pending, samples))
        rendered = [self.ready]
        while len(self.pending) >= TILE:
            x, self.pending = self.pending[:TILE], self.pending[TILE:]
            window = np.concatenate((self.history, x))
            y = fft.ifft(fft.fft(window, self.nfft, workers=1)*self.response, workers=1)
            rendered.append(y[TAPS-1:TAPS-1+TILE])
            self.history = window[-(TAPS-1):].copy()
        ready = np.concatenate(rendered) if len(rendered) > 1 else self.ready
        out, self.ready = ready[:len(samples)].copy(), ready[len(samples):].copy()
        return out


def reference_retained_bytes(*roots):
    """Recursive accounting without the tuple fast path."""
    seen = set()
    def size(value):
        if id(value) in seen:
            return 0
        seen.add(id(value))
        if isinstance(value, (bytes, bytearray, memoryview)):
            return len(value)
        if hasattr(value, 'nbytes'):
            return value.nbytes
        if isinstance(value, dict):
            return sum(size(v) for v in value.values())
        if isinstance(value, (list, tuple)):
            return sum(map(size, value))
        if isinstance(value, FunctionType):
            return sum(size(c.cell_contents) for c in value.__closure__ or ())
        if hasattr(value, '_callbacks'):
            return size(value._callbacks)
        return 0
    return sum(map(size, roots))


class FilterTests(unittest.TestCase):
    def test_random_windows_zero_runs_and_reference_state(self):
        rng = np.random.default_rng(20261216)
        for partition in ([1, 119, 120, 121, 480, 17], [3704], [137, 343]):
            reference, current = ReferenceFilter(), AnalyticFilter()
            samples = np.concatenate((np.zeros(8000), rng.normal(size=997),
                np.zeros(TAPS-2), rng.normal(size=1), np.zeros(10000),
                rng.normal(size=240), np.full(8000, -0.), np.zeros(8000)))
            offset = index = 0
            while offset < len(samples):
                n = partition[index % len(partition)]
                block = samples[offset:offset+n]
                self.assertEqual(reference.process(block).tobytes(), current.process(block).tobytes())
                for field in ('history', 'pending', 'ready'):
                    self.assertEqual(getattr(reference, field).tobytes(), getattr(current, field).tobytes())
                self.assertEqual(reference.process([]).tobytes(), current.process([]).tobytes())
                offset += n
                index += 1

    def test_zero_reuse_and_output_ownership(self):
        reference, current = ReferenceFilter(), AnalyticFilter()
        expected = reference.process(np.zeros(TILE*4))
        with patch('channel_filters.fft.fft', wraps=fft.fft) as forward:
            actual = current.process(np.zeros(TILE*4))
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertEqual(forward.call_count, 0)
        actual[:] = 123
        self.assertEqual(current.process(np.zeros(TILE)).tobytes(), reference.process(np.zeros(TILE)).tobytes())
        self.assertFalse(current.zero_output.flags.writeable)

    def test_signed_zero_nonfinite_and_complex_use_reference_path(self):
        for value in (-0., np.nan, np.inf, -np.inf, complex(-0., -0.)):
            with self.subTest(value=value), np.errstate(invalid='ignore'):
                reference, current = ReferenceFilter(), AnalyticFilter()
                block = np.full(TILE*2, value)
                expected = reference.process(block)
                with patch('channel_filters.fft.fft', wraps=fft.fft) as forward:
                    self.assertEqual(current.process(block).tobytes(), expected.tobytes())
                    self.assertEqual(forward.call_count, 2)


class FlowTests(unittest.TestCase):
    def test_random_shared_roots_match_reference(self):
        rng = np.random.default_rng(316)
        for _ in range(80):
            blobs = [rng.bytes(int(rng.integers(0, 257))) for _ in range(50)]
            spans = tuple(blobs[int(i)] for i in rng.integers(0, len(blobs), 470))
            array = rng.normal(size=20)
            view = memoryview(blobs[0])
            cycle = [spans, array, view, bytearray(blobs[1])]
            cycle.append(cycle)
            def callback():
                return cycle
            roots = (blobs[0], spans, spans, {b'uncounted-key': cycle},
                     (callback, NS(_callbacks=(callback, spans))), array, view)
            self.assertEqual(retained_bytes(*roots), reference_retained_bytes(*roots))
            self.assertEqual(retained_bytes(spans), sum(len(b) for b in {id(b): b for b in spans}.values()))

    def test_equal_bytes_distinct_identity_and_tuple_subclasses(self):
        a, b = bytes(bytearray(b'payload')), bytes(bytearray(b'payload'))
        self.assertIsNot(a, b)
        class SizedTuple(tuple):
            nbytes = 71
        roots = (a, (a, b, (a, b)), SizedTuple((a, b)), {a: b})
        self.assertEqual(retained_bytes(*roots), 85)
        self.assertEqual(retained_bytes(*roots), reference_retained_bytes(*roots))

    def test_snapshot_payload_and_encoded_bound_match_reference(self):
        from channel_rng import canonical
        blobs = [bytes(bytearray(b'x'*n)) for n in (1, 2, 3, 4)]
        spans = [NS(remaining=len(b), original=b, atomic=False) for b in blobs*100]
        total = sum(len(s.original) for s in spans)
        ledger = NS(spans=spans, wire_pending=total, pending=total, confirmed=0, discarded=0)
        f = NS(queued_wire=total, inflight_wire=0, host_pending_original=7,
               accepted_original=total, confirmed_original=0)
        pcm = np.arange(120.)
        tx = NS(pcm=pcm)
        runtime = NS(ptc=NS(settings={'MODE': '0'}, arq=NS(payload_ledger=ledger, _outbuf=blobs[0])),
                     _buffer=pcm, _host_queue=[(0, 'data', blobs[1]), (0, 'other', b'ignored')],
                     _pending=(tx,), _held=NS(reply=NS(audio=pcm)), _p4_cache={('body', blobs[2]): pcm},
                     native_capacity=65536, sample=120, flow=lambda: f)
        reference, current = NativeFlow(), NativeFlow()
        for queued in (total, total-20, total, total-100, 0):
            f.queued_wire = queued
            f.inflight_wire = total-queued
            with patch('shrike.flow.retained_bytes', reference_retained_bytes):
                expected = reference.snapshot(runtime, [tx])
            self.assertEqual(canonical(current.snapshot(runtime, [tx])), canonical(expected))
        runtime._buffer = NS(nbytes=67108865)
        for account in (reference_retained_bytes, retained_bytes):
            with patch('shrike.flow.retained_bytes', account):
                with self.assertRaisesRegex(ValueError, 'encoded storage exceeds bound'):
                    NativeFlow().snapshot(runtime, [tx])


class JournalTests(unittest.TestCase):
    def test_dynamic_membership_growth_replacement_and_symlinks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)/'root'
            root.mkdir()
            cache = {}
            def check():
                expected = sum(p.stat().st_size for p in root.glob('*/*.log'))
                self.assertEqual(journal_log_bytes(root, cache), expected)
            check()
            (root/'A').mkdir()
            (root/'A'/'adapter.log').write_bytes(b'abc')
            check()
            # Literal sizes: Path.glob in check() calls os.scandir on some Pythons.
            with patch('throughput_runner.os.scandir', wraps=os.scandir) as scan:
                self.assertEqual(journal_log_bytes(root, cache), 3)
                with (root/'A'/'adapter.log').open('ab') as stream:
                    stream.write(b'growth')
                self.assertEqual(journal_log_bytes(root, cache), 9)
                self.assertEqual(scan.call_count, 0)
            (root/'A'/'adapter.log').write_bytes(b'x')
            check()
            (root/'A'/'.hidden.log').write_bytes(b'hidden')
            (root/'ignored.log').write_bytes(b'ignored')
            (root/'A'/'nested').mkdir()
            (root/'A'/'nested'/'deep.log').write_bytes(b'ignored')
            (root/'linked').symlink_to(root/'A', target_is_directory=True)
            check()
            (root/'A'/'replacement').write_bytes(b'replacement')
            (root/'A'/'replacement').replace(root/'A'/'adapter.log')
            check()
            (root/'A'/'.hidden.log').unlink()
            check()
            external = Path(temporary)/'external'
            (root/'future').symlink_to(external, target_is_directory=True)
            check()
            external.mkdir()
            (external/'late.log').write_bytes(b'late')
            check()
            (root/'linked').unlink()
            (root/'A').rename(root/'B')
            check()
            self.assertNotIn(str(root/'A'), cache)

    def test_directory_replacement_with_preserved_mtime_and_dangling_log(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root/'A').mkdir()
            (root/'A'/'old.log').write_bytes(b'old')
            cache = {}
            self.assertEqual(journal_log_bytes(root, cache), 3)
            stamp = (root/'A').stat()
            (root/'A').rename(root/'old')
            (root/'A').mkdir()
            (root/'A'/'new.log').write_bytes(b'new log')
            os.utime(root/'A', ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(journal_log_bytes(root, cache), 10)
            (root/'A'/'broken.log').symlink_to(root/'missing')
            with self.assertRaises(FileNotFoundError):
                journal_log_bytes(root, cache)
            self.assertEqual(journal_log_bytes(root/'absent', cache), 0)


class PipeTests(unittest.TestCase):
    def test_constructor_sets_nonblocking_once_for_repeated_exchanges(self):
        with tempfile.TemporaryDirectory() as temporary, ExitStack() as stack:
            reader, writer = os.pipe()
            source = stack.enter_context(os.fdopen(reader, 'rb', buffering=0))
            sink = stack.enter_context(os.fdopen(writer, 'wb', buffering=0))
            process = NS(stdin=sink, stdout=source, pid=os.getpid())
            descriptor = dict(worker=dict(kind='staged-pipe', argv=['unused']))
            cell = dict(bandwidth_hz=500, resolved=dict(native_controls=dict(registered=False, compression='OFF'),
                                                     deadlines=dict(wall_seconds=30)))
            stack.enter_context(patch('sweep_runner.subprocess.Popen', return_value=process))
            stack.enter_context(patch('sweep_runner.process_identity', return_value='synthetic'))
            blocking = stack.enter_context(patch('sweep_runner.os.set_blocking', wraps=os.set_blocking))
            endpoint = sweep_runner.ProcessEndpoint(descriptor, cell, 'A', Path(temporary), lambda e: None)
            self.assertFalse(os.get_blocking(sink.fileno()))
            stack.enter_context(patch('sweep_runner.read_exact', side_effect=[struct.pack('<I', 0), b'']*3))
            for _ in range(3):
                self.assertEqual(endpoint.exchange('FLOW 0', None, 0), ([], b''))
            self.assertEqual(source.read(21), b'FLOW 0\n'*3)
            blocking.assert_called_once_with(sink.fileno(), False)

    def test_short_writes_and_backpressure_keep_bytes_and_deadline(self):
        reader, writer = os.pipe()
        with os.fdopen(reader, 'rb', buffering=0) as source, os.fdopen(writer, 'wb', buffering=0) as sink:
            os.set_blocking(sink.fileno(), False)
            actual_write = os.write
            calls = 0
            def fragmented(fd, data):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise BlockingIOError()
                return actual_write(fd, data[:3])
            data = bytes(range(256))*2
            with patch('sweep_runner.os.write', fragmented):
                sweep_runner.write_all(sink, data, time.monotonic()+1)
            self.assertEqual(source.read(len(data)), data)
            with self.assertRaisesRegex(TimeoutError, 'backpressure watchdog'):
                sweep_runner.write_all(sink, b'x'*1_000_000, time.monotonic()+.02)
            self.assertFalse(os.get_blocking(sink.fileno()))


@unittest.skipUnless(os.environ.get('HFINTEROP_SPEED_PROCESS_TESTS') == '1',
                     'requires ps-capable process identity and group cleanup')
class ProcessTests(unittest.TestCase):
    def test_real_pipe_replies_and_cleanup(self):
        script = ('import sys, struct\n'
                  'for line in sys.stdin.buffer:\n'
                  '    event = b"ECHO " + line\n'
                  '    sys.stdout.buffer.write(struct.pack("<I", len(event)) + event)\n'
                  '    sys.stdout.buffer.flush()\n')
        with tempfile.TemporaryDirectory() as temporary:
            descriptor = dict(worker=dict(kind='staged-pipe', argv=[sys.executable, '-I', '-B', '-c', script]))
            cell = dict(bandwidth_hz=500, resolved=dict(native_controls=dict(registered=False, compression='OFF'),
                                                     deadlines=dict(wall_seconds=30)))
            endpoint = sweep_runner.ProcessEndpoint(descriptor, cell, 'A', Path(temporary), lambda e: None)
            try:
                for command in ('FIRST', 'SECOND'):
                    self.assertEqual(endpoint.exchange(command, None, 0), (['ECHO '+command], b''))
            finally:
                endpoint.close()
            self.assertEqual(endpoint.cleanup_status, 'ok')
            self.assertEqual(endpoint.process.returncode, 0)
            self.assertEqual(endpoint.cleanup_result['live_processes'], 0)


@unittest.skipUnless(os.environ.get('HFINTEROP_SPEED_NATIVE_PLAN') and os.environ.get('HFINTEROP_SPEED_REFERENCE'),
                     'requires a prepared native plan, retained sources, and ps-capable process cleanup')
class NativeEqualityTests(unittest.TestCase):
    def test_native_plan_cells_against_retained_sources(self):
        import json
        plan = Path(os.environ['HFINTEROP_SPEED_NATIVE_PLAN'])
        reference = Path(os.environ['HFINTEROP_SPEED_REFERENCE'])
        with tempfile.TemporaryDirectory() as temporary:
            for index, _ in enumerate(json.loads(plan.read_text())['cells']):
                subprocess.run([sys.executable, '-B', str(ROOT/'speed_check.py'), '--reference', str(reference),
                                '--plan', str(plan), '--cell-index', str(index),
                                '--out', str(Path(temporary)/str(index))], check=True)


if __name__ == '__main__':
    unittest.main()
