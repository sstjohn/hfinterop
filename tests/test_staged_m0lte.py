# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Combined native steps acknowledge offers separately from parser admission."""
import numpy as np
from ardop.worker import BoundaryWorker


class Combined:
    combined_step = True
    clips = 0
    def __init__(self): self.queued = []; self.dispatched = []
    def complete(self, at): self.queued.append(('complete', at))
    def rx(self, samples, at): self.queued.append(('rx', at))
    def host(self, command, at): self.queued.append(('host', at, command))
    def timer(self, at):
        self.dispatched.extend(self.queued + [('timer', at)])
        self.queued.clear()
    def events(self): return []
    def next_event(self): return 480
    def output(self, n): return np.zeros(n)


def test_combined_admission_only_after_native_step():
    native = Combined()
    worker = BoundaryWorker(native, 'm0lte')
    for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
        response, _ = worker.request(dict(op='stage', stage=stage, at=0, n=0))
        assert not response['host_admissions']
    response, _ = worker.request(dict(op='host', at=0, host=[dict(
        at=0, seq=0, kind='command', hex=b'MYCALL N0AAA\r'.hex())]))
    assert not response['host_admissions'] and not native.dispatched
    response, _ = worker.request(dict(op='stage', stage='TIMERS', at=0))
    assert response['host_admissions'] == [dict(at=0, submitted_at=0, seq=0,
                                               kind='command', command='MYCALL N0AAA')]
    assert native.dispatched == [('complete', 0), ('host', 0, 'MYCALL N0AAA'), ('timer', 0)]
    response, _ = worker.request(dict(op='sync', at=0))
    assert response['next_boundary'] == 480
    worker.request(dict(op='pull', n=480))
    assert native.dispatched[-1] == ('timer', 0)


def native_trace(directory, fragment=0, delay=False, reverse=False, flow=False):
    import hashlib
    import json
    import time
    from pathlib import Path
    from ardop.pair import Endpoint, Cable
    from ardop.sources import validate
    root = Path(directory); root.mkdir()
    record = validate('m0lte', require_enabled=False)
    ends = [Endpoint(record, side, root) for side in ('A', 'B')]
    order = (1, 0) if reverse else (0, 1)
    trace = []
    heard = [np.empty(0), np.empty(0)]
    cables = [Cable(), Cable()]
    payload = [bytes(range(256)), bytes(reversed(range(256)))]
    sent = False
    observations = [[], []]
    def request(side, req, raw=b'', size=0):
        ep = ends[side]
        reply, pcm = ep.process.request(req, raw, size)
        ep.handle(reply)
        trace.append((side, req, reply, hashlib.sha256(pcm).hexdigest()))
        return pcm
    try:
        for i, ep in enumerate(ends):
            ep.process.write_chunk = fragment or None
            for cmd in (f'MYCALL N0{"AAA" if i == 0 else "BBB"}', 'PROTOCOLMODE ARQ',
                        'LISTEN TRUE', 'ARQBW 500FORCED', 'ARQTIMEOUT 120'):
                ep.host(cmd, 0)
        ends[0].host('ARQCALL N0BBB 5', 0)
        at = 0
        while at < 90*48000:
            for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                for i in order:
                    x = heard[i] if stage == 'RX' else np.empty(0)
                    request(i, dict(op='stage', stage=stage, at=at, n=len(x)), np.asarray(x, '<f8').tobytes())
            if all(ep.connected for ep in ends) and not sent:
                for i, ep in enumerate(ends): ep.data(payload[i], at)
                sent = True
            for i in order:
                ep = ends[i]
                for offer in ep.offers:
                    request(i, dict(op='host', at=at, host=[offer]))
                ep.offers.clear()
            for i in order: request(i, dict(op='stage', stage='TIMERS', at=at))
            for i in order: request(i, dict(op='sync', at=at))
            if flow:
                for i, ep in enumerate(ends):
                    state, _ = ep.process.request(dict(op='flow', at=at))
                    again, _ = ep.process.request(dict(op='flow', at=at))
                    assert state['flow'] == again['flow']  # wall/IPC reads cannot retire ARQ
                    f = state['flow']
                    assert f['sample'] == at and min(f['host_pending'], f['native_arq']) >= 0
                    assert f['native_free'] == 65536-f['host_pending']-f['native_arq']
                    assert 0 <= f['encoded_storage'] <= 67108864
                    if f['native_arq'] > 0:
                        assert f['encoded_storage'] > 0  # retained native retry frame
                    if sent:
                        assert f['admitted'] == len(payload[i])
                        observations[i].append((f['host_pending'], f['native_arq']))
            due = [ep.next_due for ep in ends]
            assert all(d is not None and d > at for d in due)
            n = min(480-at%480, min(due)-at, 90*48000-at)
            pcm = {}
            for i in order:
                pcm[i] = np.frombuffer(request(i, dict(op='pull', n=n), size=n*8), '<f8')
            heard = [cables[0].exchange(pcm[1]), cables[1].exchange(pcm[0])]
            at += n
            if delay and at%48000 == 0: time.sleep(.001)
        assert all(ep.ever_connected for ep in ends)
        assert [bytes(ep.got) for ep in ends] == [payload[1], payload[0]]
        if flow:
            for states in observations:
                assert any(arq and pending for pending, arq in states)
                assert all(arq < 256 for _, arq in states) and states[-1] == (0, 0)
        # Endpoint execution order is irrelevant; preserve each endpoint's causal order.
        traces = [[item for item in trace if item[0] == side] for side in (0, 1)]
        (root/'trace.json').write_text(json.dumps(traces, separators=(',', ':')))
        return hashlib.sha256(json.dumps(traces, separators=(',', ':')).encode()).hexdigest()
    finally:
        for ep in ends: ep.process.close_checked()


def test_native_repeat_scheduling_fragmentation_serial_parallel(tmp_path):
    import os
    import pytest
    if not os.environ.get('HFINTEROP_TEST_NATIVE_FLOW'):
        pytest.skip('requires explicit setup of candidate adapter')
    baseline = native_trace(tmp_path/'baseline')
    assert native_trace(tmp_path/'repeat') == baseline
    assert native_trace(tmp_path/'scheduled', fragment=97, delay=True, reverse=True) == baseline
    from concurrent.futures import ProcessPoolExecutor
    import multiprocessing
    with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context('spawn')) as pool:
        futures = [pool.submit(native_trace, tmp_path/f'parallel-{i}', fragment, True, bool(i))
                   for i, fragment in enumerate((17, 251))]
        assert [f.result() for f in futures] == [baseline, baseline]
