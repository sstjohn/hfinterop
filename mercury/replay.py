# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Candidate replay through native retirement, disconnect and five-second tail.

Identity replay is a repeatability witness, not a native timing equivalence proof
or a busy/loss/retry qualification. Cleanup receipts cover worker termination.
"""
import hashlib
import json
from pathlib import Path
import sys
import time

import numpy as np
from ardop.sources import environment
from interop_channel import ChannelSpec, Duplex
from interop_ipc import write_all
from single_impl.ipc import Process
from mercury.staged_build import validate_candidate

CALLS = ('W9AAA', 'W9BBB')
PAYLOADS = (bytes(range(256)), bytes(reversed(range(256))))


class FragmentedProcess(Process):
    def request(self, request, pcm=b'', size=0):
        raw = json.dumps(request).encode()+b'\n'+pcm
        for start in range(0, len(raw), 97):
            write_all(self.process.stdin, raw[start:start+97], self.timeout)
        return self.read(size)


def replay(directory, *, reverse=False, fragmented=False, bandwidth=500, calibrated=False):
    base, candidate = validate_candidate()
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    channel = Duplex(ChannelSpec(model='identity/1', noise_enabled=False,
                                root_seed_hex='0'*32, realization_group='mercury-staged-replay/1'), staged=True)
    pipes = []
    got = [bytearray(), bytearray()]
    connected = [False, False]
    disconnected = [None, None]
    keyed = [False, False]
    delivered_at = retired_at = disconnect_request = tail_end = None
    sent = [False, False]
    trace = [hashlib.sha256(), hashlib.sha256()]
    pcm_hashes = [hashlib.sha256(), hashlib.sha256()]
    events_file = (directory/'events.jsonl').open('x')
    order = (1, 0) if reverse else (0, 1)
    flows = [None, None]
    at = 0
    deadline = time.monotonic()+900
    try:
        for side in (0, 1):
            root = directory/CALLS[side]; root.mkdir()
            env = environment(root)
            env.update(NUMBA_NUM_THREADS='1', RAYON_NUM_THREADS='1')
            cls = FragmentedProcess if fragmented else Process
            pipe = cls([base['python'], '-I', '-B', str(Path(__file__).with_name('sample_worker.py')),
                        candidate['artifact'], CALLS[side], str(bandwidth),*(['--calibrated'] if calibrated else [])],
                       root/'worker.log', env=env, cwd=root, timeout=60)
            pipes.append(pipe)
            ready, _ = pipe.read()
            if ready != dict(ready=True, candidate=True, throughput_eligible=False):
                raise RuntimeError('sample candidate ready reply differs')

        def request(side, value, pcm=b'', size=0):
            result, audio = pipes[side].request(value, pcm, size)
            entry = dict(sample=at, request=value, result=result,
                         tx_pcm_sha256=hashlib.sha256(audio).hexdigest())
            trace[side].update(json.dumps(entry, sort_keys=True, separators=(',', ':')).encode()+b'\n')
            if isinstance(result, list):
                for event in result:
                    events_file.write(json.dumps(dict(sample=at, side=side, **event), sort_keys=True)+'\n')
                    if event.get('native_tnc', '').startswith('CONNECTED '): connected[side] = True
                    if event.get('native_tnc', '') == 'DISCONNECTED': disconnected[side] = at
                    if event.get('native_tnc', '') == 'PTT ON': keyed[side] = True
                    if event.get('native_tnc', '') == 'PTT OFF': keyed[side] = False
                    if 'data_hex' in event: got[side].extend(bytes.fromhex(event['data_hex']))
            return result, audio

        heard = [np.empty(0), np.empty(0)]
        limit = 480*48000
        while at <= limit:
            if time.monotonic() >= deadline: raise TimeoutError('replay wall watchdog exceeded')
            for stage in ('COMPLETE', 'TX-COMPLETE', 'RX'):
                for side in order:
                    x = heard[side] if stage == 'RX' else np.empty(0)
                    request(side, dict(op='stage', sample=at, stage=stage, count=len(x)),
                            np.asarray(x, dtype='<f8').tobytes())
            if at == 48000:
                request(0, dict(op='host', kind='command', hex=b'CONNECT W9AAA W9BBB\r'.hex()))
            if retired_at is not None and disconnect_request is None:
                disconnect_request = at
                request(0, dict(op='host', kind='command', hex=b'DISCONNECT\r'.hex()))
            for side in order:
                if all(connected) and not sent[side] and (side == 0 or got[1] == PAYLOADS[0]):
                    request(side, dict(op='host', kind='send', hex=PAYLOADS[side].hex()))
                    sent[side] = True
            for stage in ('HOST', 'TIMERS'):
                for side in order: request(side, dict(op='stage', sample=at, stage=stage))
            barriers = [None, None]
            for side in order:
                flows[side] = request(side, dict(op='flow'))[0]
                barriers[side] = request(side, dict(op='barrier'))[0]
                # Repeated observations must be byte-equivalent and not dispatch.
                if request(side, dict(op='flow'))[0] != flows[side]:
                    raise RuntimeError('flow observation advanced native work')
                if request(side, dict(op='barrier'))[0] != barriers[side]:
                    raise RuntimeError('barrier observation advanced native work')
            if got == [bytearray(PAYLOADS[1]), bytearray(PAYLOADS[0])] and delivered_at is None:
                delivered_at = at
            if delivered_at is not None and retired_at is None and all(
                    f['retired'] == len(PAYLOADS[i]) and f['host_pending'] == f['native_arq'] == 0
                    for i, f in enumerate(flows)):
                retired_at = at
            if all(t is not None for t in disconnected) and tail_end is None:
                if disconnect_request is None:
                    raise RuntimeError('native disconnect preceded the requested close')
                tail_end = max(disconnected)+5*48000
            if tail_end is not None and at == tail_end:
                if any(keyed) or any(f['host_pending'] or f['native_arq'] for f in flows):
                    raise RuntimeError('native tail retained PTT or application ownership')
                break
            if at == limit: raise RuntimeError('native replay retirement/close deadline exceeded')
            count = min(480, limit-at)
            if tail_end is not None: count = min(count, tail_end-at)
            if at < 48000: count = min(count, 48000-at)
            for state in barriers:
                if state['sample'] != at: raise RuntimeError('native barrier stamp differs')
                due = state['next_sample']
                if due is not None:
                    if due <= at or due % 6: raise RuntimeError('invalid native deadline')
                    count = min(count, due-at)
            transmitted = [None, None]
            for side in order:
                _, pcm = request(side, dict(op='tx', sample=at, count=count), size=count*8)
                pcm_hashes[side].update(pcm)
                transmitted[side] = np.frombuffer(pcm, '<f8')
            heard = channel.advance(*transmitted)
            at += count
        if not all(connected): raise RuntimeError('missing native connection witness')
        if got != [bytearray(PAYLOADS[1]), bytearray(PAYLOADS[0])]:
            raise RuntimeError('native delivery changed during retirement or teardown')
        result = dict(schema='hfinterop.mercury-staged-replay/2', sample=at,
                      endpoint='native-retirement-disconnect-tail',
                      delivered_sample=delivered_at, retired_sample=retired_at,
                      disconnect_request_sample=disconnect_request, disconnected_samples=disconnected,
                      tail_end_sample=tail_end, final_keyed=keyed,
                      seed='0'*32, bandwidth=bandwidth, connected=connected,
                      received=[bytes(x).hex() for x in got],
                      transcripts=[x.hexdigest() for x in trace],
                      tx_pcm=[x.hexdigest() for x in pcm_hashes], final_flow=flows,
                      candidate_binding=candidate['binding'], throughput_qualified=False)
        result['calibrated']=calibrated
        (directory/'result.json').write_text(json.dumps(result, indent=2)+'\n')
        return result
    finally:
        events_file.close()
        (directory/'partial.json').write_text(json.dumps(dict(
            sample=at, connected=connected, received_bytes=[len(x) for x in got],
            delivered_sample=delivered_at, retired_sample=retired_at,
            disconnected_samples=disconnected, tail_end_sample=tail_end,
            transcripts=[x.hexdigest() for x in trace], tx_pcm=[x.hexdigest() for x in pcm_hashes],
            flow=flows, candidate_binding=candidate['binding']), indent=2)+'\n')
        cleanup = [p.close() for p in pipes]
        (directory/'cleanup.json').write_text(json.dumps(cleanup, indent=2)+'\n')
        if any(row.get('error') or row.get('live_processes') or row.get('returncode') != 0 for row in cleanup):
            raise RuntimeError('sample worker cleanup failed')


if __name__ == '__main__':
    if len(sys.argv) not in (2,3) or sys.argv[2:] not in ([],['--calibrated']):
        raise SystemExit('usage: python -m mercury.replay OUTPUT [--calibrated]')
    out = Path(sys.argv[1]); out.mkdir(exist_ok=False)
    results = []
    for bandwidth in (500, 2300, 2750):
        first = replay(out/f'{bandwidth}-first', bandwidth=bandwidth,calibrated=len(sys.argv)==3)
        second = replay(out/f'{bandwidth}-second', bandwidth=bandwidth, reverse=True, fragmented=True,calibrated=len(sys.argv)==3)
        if first != second: raise RuntimeError(f'{bandwidth}: same-seed bit-identical replay failed')
        results.append(first)
    (out/'replay-twice.json').write_text(json.dumps(results, indent=2)+'\n')
