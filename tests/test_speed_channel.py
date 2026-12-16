# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Byte equality against the retained sources, including checkpoint resumes."""
import argparse
import cProfile
from dataclasses import asdict
import importlib
import json
from pathlib import Path
import pstats
import sys
import time
import types

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
from interop_channel import Channel, ChannelSpec, LevelStats, Tap, PRESETS, spec_from_dict
from propagation import ChannelSpec2
from channel_rng import canonical


def reference(root):
    package = types.ModuleType('_speed_reference')
    package.__path__ = [str(root)]
    sys.modules[package.__name__] = package
    return importlib.import_module('_speed_reference.interop_channel')


def run(root, out):
    old = reference(root)
    out.mkdir(parents=True, exist_ok=False)
    stats = [old.LevelStats(), LevelStats(), LevelStats()]
    for block in (np.array([]), np.array([0., -0., np.nan, np.inf, -np.inf, 1., -1.]),
                  np.arange(23.) / 21, np.array([1e-150, -1e-150])):
        stats[0].add(block)
        stats[1].add(block, duplicate=stats[2])
        assert canonical(stats[0].receipt()) == canonical(stats[1].receipt()) == canonical(stats[2].receipt())
    rows = []
    common = dict(root_seed_hex='1234567890abcdef'*2, realization_group='speed-pass/1', horizon_samples=48000)
    for model in PRESETS:
        tap_spec = ChannelSpec(**common, model=model)
        for spread in (None, .0001, .73, 10.):
            a = old.Tap(old.spec_from_dict(asdict(tap_spec)), 1, spread=spread)
            b = Tap(tap_spec, 1, spread=spread)
            for start, size in ((-19, 1), (4091, 17), (0, 20000), (123, 480),
                                (24000, 9217), (4091, 17), (2**36, 480)):
                assert a.samples(start, size).tobytes() == b.samples(start, size).tobytes()
                assert len(b.interpolated) <= 4
            copy = b.samples(0, 20)
            copy[:] = 999
            assert a.samples(0, 20).tobytes() == b.samples(0, 20).tobytes()
            for count in (0, -1):
                errors = []
                for tap in (a, b):
                    try: tap.samples(0, count)
                    except Exception as exc: errors.append((type(exc).__name__, str(exc)))
                assert len(errors) == 2 and errors[0] == errors[1]
    specs = [ChannelSpec(**common, model='identity/1', noise_enabled=False),
             ChannelSpec(**common, noise_enabled=False),
             ChannelSpec(**common, offset_hz=13, drift_hz_per_s=.3, phase0_rad=.2,
                         blackouts=((1100, 1300),)),
             ChannelSpec(**common, model='watterson-moderate/1'),
             ChannelSpec2(**common, path_profile='short+long/1', delay_seconds=.003,
                          echo_excess_seconds=.06, model='watterson-flutter/1'),
             ChannelSpec2(**common, clock_a=dict(mean_ppm=100), clock_b=dict(mean_ppm=-50))]
    rng = np.random.default_rng(171)
    for case, spec in enumerate(specs):
        for partition in ([5], [137, 343], [480]):
            # A shorter tiny-partition cell keeps this a direct, bounded regression.
            count = 6000 if partition == [5] else 12000
            original = old.Channel(old.spec_from_dict(asdict(spec)))
            blocks, remaining, i = [], count, 0
            while remaining:
                n = min(remaining, partition[i % len(partition)])
                size = original.input_count(n) if getattr(original, 'clock_enabled', False) else n
                kwargs = dict(bus_count=n) if getattr(original, 'clock_enabled', False) else {}
                x = rng.normal(0, .12, size)
                blocks.append((x, kwargs))
                # Only the input count law uses the clock position here.
                original.at += n
                remaining -= n
                i += 1
            results = []
            for label, module in (('reference', old), ('optimized', sys.modules['interop_channel'])):
                channel = module.Channel(module.spec_from_dict(asdict(spec)))
                profiler = cProfile.Profile()
                started = time.perf_counter()
                profiler.enable()
                pcm = []
                for index, (x, kwargs) in enumerate(blocks):
                    pcm.append(channel.process(x, **kwargs).tobytes())
                    if index == len(blocks)//2:
                        checkpoint = channel.checkpoint()
                        channel = module.Channel.restore(json.loads(json.dumps(checkpoint)))
                profiler.disable()
                elapsed = time.perf_counter()-started
                stem = out / f'{case}-{partition[0]}-{label}'
                profiler.dump_stats(str(stem)+'.prof')
                with open(str(stem)+'.txt', 'w') as stream:
                    pstats.Stats(profiler, stream=stream).strip_dirs().sort_stats('cumulative').print_stats(35)
                payload = b''.join(pcm)
                receipt = canonical(channel.receipt())
                final_state = canonical(channel.checkpoint())
                Path(str(stem)+'.f64le').write_bytes(payload)
                Path(str(stem)+'.receipt.json').write_bytes(receipt)
                results.append((payload, receipt, final_state, canonical(checkpoint), elapsed))
            assert results[0][:4] == results[1][:4], (case, partition)
            rows.append(dict(case=case, partition=partition, samples=count, identical=True,
                             seconds=[r[-1] for r in results], speedup=results[0][-1]/results[1][-1]))
    (out/'comparison.json').write_text(json.dumps(rows, indent=2)+'\n')
    print(json.dumps(rows, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reference', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    run(args.reference, args.out)
