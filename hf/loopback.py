# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""PACTOR-1 ARQ between two sample-clocked hfkernels over an identity channel.

usage: python3 -m hf.loopback <hfkernel> <output directory> [block ...]

Caller A and answerer B share one 48 kHz bus clock; each hears the other's
TX after a fixed 50 ms. The script connects, sends text A->B, turns the
link round, sends text B->A, has A take the link back and QRT. It runs once
per bus block size (default 480 480 137) and fails unless both texts arrive,
both stations close cleanly and every run produces the same event logs and
PCM.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import numpy as np
from interop_kit import rig
from single_impl.audio import Convert, pcm16
from hf.hfapp import Kernel, NAMES, ERRORS, DATA_RECEIVE

BUS = 48000
RATIO = 6
FRAGMENT = 64 * RATIO
LATENCY = BUS // 20
HORIZON = 120 * BUS
REACT = BUS // 2
CALLS = dict(A='HFA1', B='HFB2')
TEXT = dict(A=b'THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG 0123456789\r',
            B=b'PACK MY BOX WITH FIVE DOZEN LIQUOR JUGS 9876543210\r')
TONES = (1275, 1475)


class Station:
    def __init__(self, kernel):
        self.kernel, self.down, self.up = kernel, Convert(), Convert()
        self.pending = np.zeros(0)
        self.hashes = {k: hashlib.sha256() for k in ('native_rx', 'native_tx', 'bus_tx')}

    def block(self, heard):
        rx, _ = pcm16(self.down.down(heard))
        tx = self.kernel.step(rx)
        if len(tx):
            self.pending = np.concatenate([self.pending, self.up.up(tx / 32768)])
        out, self.pending = self.pending[:len(heard)], self.pending[len(heard):]
        self.hashes['native_rx'].update(rx.tobytes())
        self.hashes['native_tx'].update(tx.tobytes())
        self.hashes['bus_tx'].update(pcm16(out)[0].tobytes())
        return out


def quantized(sample):
    return -(-sample // FRAGMENT) * FRAGMENT


def run(binary, out, block):
    out.mkdir(parents=True, exist_ok=True)
    tx = {side: np.zeros(HORIZON + LATENCY) for side in 'AB'}
    schedule = []
    with tempfile.TemporaryDirectory() as tmp:
        stations = {}
        for side in 'AB':
            log = open(out/f'hfkernel-{side}.log', 'wb')
            stations[side] = Station(Kernel(binary, Path(tmp)/f'hfapp-{side}', log))
        k = {side: s.kernel for side, s in stations.items()}
        for side, other in (('A', 'B'), ('B', 'A')):
            # Ideal rig: no key-up delay; PACTOR's compiled-in leads are in rig('hf').
            k[side].set_pactor(CALLS[other], CALLS[side], txdelay_ms=0)
            k[side].pactor_standby()
            # Mode start resets the tones; set them, then restart so standby's
            # receive requests are made with them.
            k[side].set_fsk(*TONES)
            k[side].pactor_standby()
        schedule.append((BUS, 'A', 'pactor_arq', ()))
        reached = set()
        end = HORIZON
        now = 0

        def react(name, event_sample, side, method, *args):
            if name in reached: return
            reached.add(name)
            at = quantized(event_sample * RATIO + REACT)
            assert at > now
            schedule.append((at, side, method, args))

        while now < end:
            for _, side, method, args in [s for s in schedule if s[0] == now]:
                getattr(k[side], method)(*args)
            schedule = [s for s in schedule if s[0] > now]
            stop = min([now + block, end] + [s[0] for s in schedule])
            for side, other in (('A', 'B'), ('B', 'A')):
                lo, hi = now - LATENCY, stop - LATENCY
                heard = np.concatenate([np.zeros(min(stop - now, max(0, -lo))), tx[other][max(0, lo):max(0, hi)]])
                tx[side][now:stop] = stations[side].block(heard)
            now = stop
            for at, kind, err, _ in k['A'].events:
                if kind == 550 and err == 0:
                    react('connected', at, 'A', 'transmit', TEXT['A'])
            for side, other in (('B', 'A'), ('A', 'B')):
                if TEXT[other] in k[side].received():
                    at = next(a for a, kind, _, _ in reversed(k[side].events) if kind == DATA_RECEIVE)
                    if side == 'B':
                        react('b-heard', at, 'B', 'transmit', TEXT['B'])
                        react('b-turn', at, 'B', 'iss')
                    else:
                        # Only the ISS sends QRT; as IRS, A must take the link first.
                        react('a-heard', at, 'A', 'iss')
                        react('a-qrt', at, 'A', 'qrt')
            down = [max((a for a, kind, _, _ in k[s].events if kind == 552), default=None) for s in 'AB']
            if 'a-heard' in reached and None not in down and end == HORIZON:
                end = min(HORIZON, quantized(max(down) * RATIO + 2 * BUS))

        logs = {}
        for side in 'AB':
            lines = [json.dumps(dict(sample=a, type=NAMES.get(kind, kind), err=ERRORS.get(err, err),
                                     text=p.decode('latin-1')))
                     for a, kind, err, p in k[side].events]
            (out/f'events-{side}.jsonl').write_text('\n'.join(lines) + '\n')
            logs[side] = hashlib.sha256('\n'.join(lines).encode()).hexdigest()
        result = dict(
            block=block, bus_rate=BUS, native_rate=BUS // RATIO, latency_bus_samples=LATENCY,
            end_bus_samples=end, rig=rig('hf'), calls=CALLS,
            received={s: k[s].received().decode('latin-1') for s in 'AB'},
            delivered={'A->B': TEXT['A'] in k['B'].received(), 'B->A': TEXT['B'] in k['A'].received()},
            closed={s: any(kind == 552 and err == 0 for _, kind, err, _ in k[s].events) for s in 'AB'},
            states={s: [(a, NAMES.get(kind, kind), ERRORS.get(err, err)) for a, kind, err, _ in k[s].events
                        if kind >= 300] for s in 'AB'},
            event_sha256=logs,
            pcm_sha256={s: {n: h.hexdigest() for n, h in stations[s].hashes.items()} for s in 'AB'},
            exit={s: k[s].close() for s in 'AB'},
        )
    (out/'result.json').write_text(json.dumps(result, indent=1) + '\n')
    return result


def main(binary, out, blocks):
    results = [run(Path(binary), Path(out)/f'run{i}-block{b}', b) for i, b in enumerate(blocks)]
    same = lambda key: all(r[key] == results[0][key] for r in results)
    verdict = dict(blocks=blocks, delivered=results[0]['delivered'], closed=results[0]['closed'],
                   identical_events=same('event_sha256'), identical_pcm=same('pcm_sha256'),
                   event_sha256=results[0]['event_sha256'], pcm_sha256=results[0]['pcm_sha256'])
    (Path(out)/'verdict.json').write_text(json.dumps(verdict, indent=1) + '\n')
    print(json.dumps(verdict, indent=1))
    ok = (verdict['identical_events'] and verdict['identical_pcm'] and all(verdict['delivered'].values())
          and all(verdict['closed'].values()))
    return 0 if ok else 1


if __name__ == '__main__':
    if len(sys.argv) < 3: raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1], sys.argv[2], [int(b) for b in sys.argv[3:]] or [480, 480, 137]))
