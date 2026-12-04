# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Prepared Kestrel staged contract and byte-exact local replay evidence."""
import hashlib
import os
import subprocess

import numpy as np
import pytest

from interop_kit import load_kit
from test_staged_verityrf import Pipe as FramedPipe


class Pipe(FramedPipe):
    def __init__(self, side=0, fragment=0, delay=0):
        if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
            pytest.skip('set HFINTEROP_TEST_NATIVE_FLOW=1 with prepared Kestrel')
        kit = load_kit('kestrel')
        kit.validate()
        self.fragment, self.delay = fragment, delay
        calls = ['N0CALL', 'N1CALL']
        self.p = subprocess.Popen(kit.station_argv(500, calls[side], calls[1-side], 'true', 'OFF'),
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, bufsize=0)


def flow(p, at):
    events, _ = p.request(f'FLOW {at}')
    return tuple(map(int, events.strip().split()[1:]))


def test_native_deferred_admission_and_read_only_flow():
    p = Pipe()
    try:
        for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
            p.request(f'STAGE 0 {stage} 0')
        p.request('HOST 0 0 CONNECT')  # suspends inside the connect waveform
        for i in range(32):
            p.request(f'HOST 0 {i+1} SEND {bytes(range(256)).hex()}')
            state = flow(p, 0)
            assert state[:5] == (0, (i+1)*256, 0, 65536-(i+1)*256, (i+1)*256)
            assert 0 < state[5] <= 67108864
            assert flow(p, 0) == state
        p.request('STAGE 0 HOST 0')
        p.request('STAGE 0 TIMERS 0')
        before = p.request('BARRIER 0')
        flow(p, 0)
        assert p.request('BARRIER 0') == before  # observation never dispatches
    finally:
        p.close()


def trace_run(fragment=0, delay=0, reverse=False):
    from interop_channel import Duplex, ChannelSpec
    channel = Duplex(ChannelSpec(model='identity/1', noise_enabled=False,
                                 root_seed_hex='0'*32, realization_group='kestrel-replay/1'), staged=True)
    pipes = [Pipe(i, fragment, delay) for i in (0, 1)]
    order = [1, 0] if reverse else [0, 1]
    transcript = hashlib.sha256()
    connected, received = set(), [bytearray(), bytearray()]
    payloads = [bytes(range(256)), bytes(reversed(range(256)))]
    seen_arq = [False, False]
    def request(side, command, samples=None, count=0):
        events, pcm = pipes[side].request(command, samples, count)
        for event in events.splitlines():
            if event.startswith('CONNECTED '): connected.add(side)
            if event.startswith('DATA:'): received[side].extend(bytes.fromhex(event[5:]))
        return events, pcm
    def both(commands, samples=None, count=0):
        replies = {i: request(i, commands[i], None if samples is None else samples[i], count)
                   for i in order}
        for i in (0, 1):
            events, pcm = replies[i]
            transcript.update(repr((i, commands[i], events, hashlib.sha256(pcm).hexdigest())).encode())
        return [replies[i] for i in (0, 1)]
    at, heard, sent = 0, [np.empty(0), np.empty(0)], [False, False]
    states = None
    try:
        while at < 120*48000:
            for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                n = len(heard[0]) if stage == 'RX' else 0
                both([f'STAGE {at} {stage} {n}']*2, heard if stage == 'RX' else None)
            if at == 48000:
                transcript.update(repr(request(0, 'HOST 48000 0 CONNECT')).encode())
            for i in (0, 1):
                if len(connected) == 2 and not sent[i] and (i == 0 or received[1] == payloads[0]):
                    transcript.update(repr(request(i, f'HOST {at} {1-i} SEND {payloads[i].hex()}')).encode())
                    sent[i] = True
            for stage in ('HOST', 'TIMERS'):
                both([f'STAGE {at} {stage} 0']*2)
            states = [tuple(map(int, e.strip().split()[1:])) for e, _ in both([f'FLOW {at}']*2)]
            for i, (stamp, pending, arq, free, admitted, encoded) in enumerate(states):
                assert stamp == at and pending+arq+free == 65536 and encoded <= 67108864
                assert admitted == (256 if sent[i] else 0)
                seen_arq[i] |= arq > 0
            replies = both([f'BARRIER {at}']*2)
            deadlines = [e.split(f'BARRIER-ACK {at} ')[1].split()[0] for e, _ in replies]
            nexts = [int(d) for d in deadlines if d != 'none']
            assert all(d > at for d in nexts)
            if received == [payloads[1], payloads[0]] and all(s[1:3] == (0, 0) for s in states):
                break
            n = min([480, 120*48000-at] + [d-at for d in nexts])
            if at < 48000: n = min(n, 48000-at)
            replies = both([f'TX {at} {n}']*2, count=n)
            heard = channel.advance(np.frombuffer(replies[0][1], '<f8'),
                                    np.frombuffer(replies[1][1], '<f8'))
            at += n
        assert connected == {0, 1}
        assert received == [payloads[1], payloads[0]]
        assert all(seen_arq)
        assert all(s[1:3] == (0, 0) for s in states)
        return transcript.hexdigest()
    finally:
        for p in pipes: p.close()


def test_native_repeat_scheduling_fragmentation_serial_parallel():
    from concurrent.futures import ThreadPoolExecutor
    baseline = trace_run()
    assert trace_run() == baseline
    assert trace_run(reverse=True) == baseline
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [pool.submit(trace_run, 97, 0, True), pool.submit(trace_run, 251, .00001)]
        assert all(run.result() == baseline for run in runs)
