# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Prepared native bench checks; never fetch or build a peer."""
import os
import struct
import subprocess
import time

import numpy as np
import pytest

from interop_ipc import read_exact, write_all
from interop_kit import load_kit


class Pipe:
    def __init__(self, fragment=0, delay=0):
        if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
            pytest.skip('set HFINTEROP_TEST_NATIVE_FLOW=1 with prepared adapters')
        self.fragment, self.delay = fragment, delay
        self.p = subprocess.Popen([str(load_kit('verityrf').PROBE), 'station', '500',
                                   'N0AAA', 'N0BBB', 'true', 'OFF'],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, bufsize=0)

    def request(self, command, samples=None, count=0):
        packet = command.encode()+b'\n'
        if samples is not None:
            packet += np.asarray(samples, '<f8').tobytes()
        try:
            size = self.fragment or len(packet)
            for i in range(0, len(packet), size):
                write_all(self.p.stdin, packet[i:i+size], timeout=10)
            if self.delay:
                time.sleep(self.delay)
            def read(n):
                step = min(n, self.fragment) if self.fragment else n
                return b''.join(read_exact(self.p.stdout, min(step, n-i), timeout=10)
                                for i in range(0, n, step)) if n else b''
            length, = struct.unpack('<I', read(4))
            events = read(length).decode()
            pcm = read(count*8)
            return events, pcm
        except (EOFError, BrokenPipeError):
            raise AssertionError(self.p.stderr.read().decode()) from None

    def close(self):
        self.p.kill()
        self.p.communicate(timeout=10)


def boundary(p, at, samples):
    for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
        x = samples if stage == 'RX' else None
        events, _ = p.request(f'STAGE {at} {stage} {len(x) if x is not None else 0}', x)
        assert f'STAGE-ACK {at} {stage}' in events
        if stage == 'COMPLETE':
            assert 'PTT OFF' not in events  # belongs to TX-COMPLETE
    events, _ = p.request(f'STAGE {at} TIMERS 0')
    assert f'STAGE-ACK {at} TIMERS' in events
    events, _ = p.request(f'BARRIER {at}')
    ack = next(e for e in events.splitlines() if e.startswith('BARRIER-ACK '))
    _, stamp, deadline = ack.split()
    assert int(stamp) == at and int(deadline) > at
    return int(deadline)


def test_parked_sample_deadline_and_split_rx():
    p = Pipe()
    try:
        assert boundary(p, 0, []) == 480
        # TX must be frozen, with no clock progress or continuation dispatch.
        events, pcm = p.request('TX 0 137', count=137)
        assert np.all(np.frombuffer(pcm, '<f8') == 0)
        assert boundary(p, 137, np.zeros(137)) == 480
        p.request('TX 137 343', count=343)
        assert boundary(p, 480, np.zeros(343)) == 960
        events, _ = p.request('HOST 480 0 CONNECT')
        assert 'HOST-ACK 480 0' in events
        events, _ = p.request('BARRIER 480')
        assert int(events.split('BARRIER-ACK 480 ')[1].split()[0]) > 480
    finally:
        p.close()


def test_tx_completion_parks_until_preceding_rx_is_admitted():
    p = Pipe()
    try:
        boundary(p, 0, [])
        p.request('HOST 0 0 CONNECT')
        at = 0
        # With no listener imposing its 480-sample grid, PTT edges split input
        # blocks. Sent starts a hearing wait before this boundary's RX stage.
        while at < 6*48000:
            events, _ = p.request(f'BARRIER {at}')
            deadline = int(events.split(f'BARRIER-ACK {at} ')[1].split()[0])
            n = min(480, deadline-at, 6*48000-at)
            assert n > 0
            p.request(f'TX {at} {n}', count=n)
            at += n
            boundary(p, at, np.zeros(n))
    finally:
        p.close()


def trace_run(fragment=0, delay=0, reverse=False, flow=False):
    """A real two-way PCM link, with endpoint order varied inside each stage."""
    import hashlib
    pipes = [Pipe(fragment, delay), Pipe(fragment, delay)]
    # Each station needs the opposite call identity.
    pipes[1].close()
    pipes[1].p = subprocess.Popen([str(load_kit('verityrf').PROBE), 'station', '500',
                                 'N0BBB', 'N0AAA', 'true', 'OFF'],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, bufsize=0)
    trace, got, connected = [], [bytearray(), bytearray()], set()
    sequence = [0, 0]
    order = [1, 0] if reverse else [0, 1]
    sent = False
    observations = [[], []]
    payloads = [bytes(range(256)), bytes(reversed(range(256)))]
    def request(side, command, samples=None, count=0):
        events, pcm = pipes[side].request(command, samples, count)
        for event in events.splitlines():
            if event.startswith('CONNECTED '): connected.add(side)
            if event.startswith('DATA:'): got[side].extend(bytes.fromhex(event[5:]))
        return events, pcm
    def both(commands, samples=None, count=0):
        replies = {}
        for side in order:
            replies[side] = request(side, commands[side], None if samples is None else samples[side], count)
        for side in (0, 1):
            events, pcm = replies[side]
            trace.append((commands[side], side, events, hashlib.sha256(pcm).hexdigest()))
        return [replies[side] for side in (0, 1)]
    at, heard = 0, [np.empty(0), np.empty(0)]
    try:
        while at < 60*48000:
            for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                x = heard if stage == 'RX' else None
                n = len(heard[0]) if x is not None else 0
                both([f'STAGE {at} {stage} {n}']*2, x)
            if at == 0:
                events, _ = request(0, 'HOST 0 0 CONNECT')
                trace.append(('connect', events))
                sequence[0] += 1
            if len(connected) == 2 and not sent:
                for side in (0, 1):
                    events, _ = request(side, f'HOST {at} {sequence[side]} SEND {payloads[side].hex()}')
                    trace.append(('send', side, at, events))
                    sequence[side] += 1
                sent = True
            both([f'STAGE {at} TIMERS 0']*2)
            if flow:
                for side in (0, 1):
                    events, _ = request(side, f'FLOW {at}')
                    values = next(e for e in events.splitlines() if e.startswith('FLOW '))
                    stamp, pending, arq, free, admitted, encoded = map(int, values.split()[1:])
                    assert stamp == at and pending + arq <= 65536 and encoded <= 67108864
                    if sent:
                        assert admitted == len(payloads[side])
                        observations[side].append((pending, arq))
            replies = both([f'BARRIER {at}']*2)
            deadlines = [int(e.split(f'BARRIER-ACK {at} ')[1].split()[0]) for e, _ in replies]
            assert min(deadlines) > at
            n = min(480, min(deadlines)-at, 60*48000-at)
            replies = both([f'TX {at} {n}']*2, count=n)
            heard = [np.frombuffer(replies[1][1], '<f8'), np.frombuffer(replies[0][1], '<f8')]
            at += n
        assert connected == {0, 1}
        assert got == [payloads[1], payloads[0]]
        if flow:
            for states in observations:
                assert any(arq > 0 for pending, arq in states)
                assert any(pending == 0 and arq > 0 for pending, arq in states)
                assert states[-1] == (0, 0)  # native acknowledgements retired ARQ
        assert any(item[-1] != hashlib.sha256(b'').hexdigest() for item in trace if len(item) == 4)
        return trace
    finally:
        for p in pipes: p.close()


def test_native_pcm_events_repeat_serial_parallel_and_fragmented():
    from concurrent.futures import ThreadPoolExecutor
    baseline = trace_run()
    assert trace_run(reverse=True) == baseline
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [pool.submit(trace_run, 97, 0, True), pool.submit(trace_run, 251, 0.00001, False)]
        for run in runs:
            assert run.result() == baseline


def test_peer_free_combined_sample_wait_metadata_is_kit_independent(monkeypatch):
    from types import SimpleNamespace
    import sweep_backends as backends
    wait = dict(kind='sample-arrival-or-timeout/1', stage='RX',
                clock='sample', quiescence='parked',
                next_event_sample='min(requested-sample,timeout-sample)')
    kit = SimpleNamespace(SWEEP_CAPABILITY=dict(status='ready', native_wait=wait),
                          validate_probe=lambda: None, selection=lambda: {'probe_path': '/probe'},
                          RECEIPT='/receipt')
    monkeypatch.setattr(backends, 'load_kit', lambda _: kit)
    assert backends.resolve('vara', 'xara', 'adapter-default')['worker']['native_wait'] == wait
