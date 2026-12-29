<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Real-time behaviour and audio faults

Staged sessions run on a sample clock, so they pass a modem whatever its
speed. These opt-in measurements record the CPU and memory each endpoint uses
per block of audio, whether it meets its block deadlines when paced against the
wall clock, and how it handles declared sound-card faults. They are off by
default; a plan without them changes only in its harness identity.

## Declaring a measurement

In a sweep specification, add a top-level `realtime` table:

```toml
realtime = { block_ms = 20, paced = true, cpu_kernel = true }
```

For throughput plans use `--realtime-block-ms 20`, with `--paced` and
`--cpu-kernel` as needed. The declaration is part of every cell, and so of the
plan hash and the throughput comparison group.

| Key | Values | Effect |
| --- | --- | --- |
| `block_ms` | integer 1–1000 | Block size. Steps also split at block edges. |
| `paced` | boolean, default false | Run against the wall clock and record deadline misses. |
| `cpu_kernel` | boolean, default false | Time a fixed host CPU kernel at the start of each cell. |

## Cell records

`result.json` gains a `realtime` object. Per endpoint:

- `rtf`: endpoint CPU seconds from launch to reap (the `wait4` figure from
  [CPU accounting](THROUGHPUT.md#cpu-accounting)) per second of audio in sample
  time, so startup and teardown count. Null with `rtf_reason` when that scope
  is incomplete.
- `cpu_per_block`: CPU per block divided by the block duration, as p50, p95,
  p99, max and count. The endpoint's live process tree is sampled at every
  block edge in sample time: each member's own user and system time plus the
  time of children it has reaped (`proc_pid_rusage` on macOS, the per-process
  CPU clock and `/proc` on Linux). Descendants are found from their parents at
  each sample, from task `children` files on Linux or a `/proc` parent scan
  where those are absent, so a process that leaves the tree drops out. When the
  tree's total falls (a member exited before its parent reaped it), that block
  has no CPU figure, the baseline is kept and `tree_shrank` counts it.
  `sampled_cpu_seconds` is the sampled total.
- `service_per_block`: wall time of the endpoint's requests per block, divided
  by the block duration, including their pipe I/O. A throughput feeder offer is
  host input, charged to the station that receives it; the feeder's flow and
  admission observations, inside an offer or around it, are bench work in
  `bench_service_seconds` and charged to neither station.
- `sampled_peak_memory_bytes`: the largest memory sum of the tree over all
  samples: physical footprint on macOS, proportional set size (Pss) on Linux,
  so shared pages are not counted twice. A peak between samples is missed.
  `max_process_peak_rss_bytes` is the largest `ru_maxrss` among the endpoint
  process and its waited descendants, with shared pages counted in full.
- `kernel_units_per_audio_second`: `rtf` divided by the kernel time, when
  `cpu_kernel` is on.

The kernel is a fixed FFT and FIR workload in NumPy; `cpu_kernel.seconds` is
the minimum process CPU time of five runs on the host, measured in the cell
worker. Kernel units put two hosts' figures on a common scale; memory, cache
and instruction-set differences affect a modem and the kernel differently, so
the scaling is approximate. Sampling and the kernel run in the cell worker and
count in `bench_cpu_seconds`.

## Paced mode

Each endpoint is treated as having its own duplex sound card with one block of
output and one block of capture buffering. Block *k* is released at `t0 + k·B`.
All of an endpoint's requests stamped in block *k* are that block's work, and
its TX for block *k* is due at `t0 + (k+1)·B`. Every endpoint request sits on
the audio-callback path: the bench has no separate place for work a modem
would do outside its audio callback. Each endpoint keeps its own virtual clock:
the later of its previous finish and the block release, plus the measured wall
time of each request. A slow peer therefore never makes the other station late.

The runner sleeps until each block's release. A TX request that finishes after
its deadline is a miss: its samples are replaced by silence before the
channel, as a sound card plays silence for a period the application did not
fill, and the late samples are discarded (`late-tx-replaced-by-silence/1`). The
endpoint is not told. Simulated time never waits for a late endpoint, and a
late bench skips its sleep.

At each block edge, an endpoint still busy with work released before the
previous edge has a full capture buffer: the next block of its RX input is
lost, delivered as silence, and its virtual clock restarts at the edge
(`backlogged-station-loses-next-capture-block/1`). One long stall costs one
lost capture block plus the deadlines it missed.

A paced miss replaces the late block and discards its samples, so timing is
unchanged. A declared `underrun` fault inserts silence and delays everything
after it.

A host command, timer or blackout edge can split a block into several steps.
The endpoint then receives that block's input in parts, sooner than a sound
card would deliver it; the deadline and capture checks still apply per block.

Each endpoint's `deadlines` record the missed block count, lateness p50, p95,
p99 and max in milliseconds, silenced samples, overruns, lost capture samples,
the largest backlog in blocks, and the first 256 misses by block and sample,
each with how late the bench was at that block and the endpoint's tree CPU in
it. `bench` records how often the runner itself fell behind.

Endpoints run one request at a time, so a paced run needs a host with spare
capacity; throughput refuses paced cells with more than one worker
(`--workers 1`). A paced session's wall watchdog covers its whole capture plus
300 seconds. Paced rows depend on host timing: they are marked not repeatable,
are never reported as clean controls, and are left out of timing receipts.

## Audio faults

Faults are declared on channel conditions, with `faults` beside the other
condition fields. Each applies at one station seam: `tx-a`, `tx-b` (what the
station's sound card plays) or `rx-a`, `rx-b` (what it captures), counted in
that station's own samples at the nominal 48 kHz.

```toml
[[channel.conditions]]
model = "awgn/1"
snr_db = 15
faults = [
  { kind = "dropout", seam = "rx-b", ms = 20, count = 5, window_seconds = [10, 100] },
  { kind = "slip", seam = "rx-a", samples = -1, at_seconds = 30 },
  { kind = "underrun", seam = "tx-a", ms = 10, at_seconds = 45, repeat = 4, every_ms = 50 },
]
```

| Kind | Fields | Effect |
| --- | --- | --- |
| `dropout` | `ms` | Zeroes that span; timing is unchanged. |
| `slip` | `samples`, ±1–480 | `+k` inserts k repeats of the next sample; `-k` skips k samples. |
| `underrun` | `ms`, TX seams only | Inserts silence; the stream resumes where it stopped, so everything after plays later. |

Every fault takes either `at_seconds`, or a seeded `count` with
`window_seconds` `[start, end)`. Seeded starts come from the indexed Philox
generator, keyed by the root seed, the sweep's realization group (without the
channel model, so every model of a sweep gets the same times), the replicate
and the fault's position in the list. Starts are order statistics over the
window less the faults' own spans, so a seeded declaration never overlaps
itself; a draw that meets an earlier fault on its seam is redrawn under the
next key. `repeat` and `every_ms` turn one fault into a burst.

The planner realizes every fault to exact samples in the cell's
`audio_faults.events`, so the plan hash covers them. Explicit faults that
overlap, faults past the horizon and more than 480 deleted samples on one seam
are refused. A seam with a deletion starts that many samples late, so a
deletion never needs a sample that has not arrived; the plan records that delay
in `audio_faults.preroll_samples`, and each seam's receipt records it with the
net delay at the end. Faulted cells are never reported as clean controls; their
throughput channel name carries `+faults` (paced cells carry `+paced`).
Declared faults and the `realtime` declaration are part of a row's comparison
condition, so sweep summaries, `compare` and the report's condition classes
keep faulted and paced rows apart from plain ones.

For throughput plans, `--faults FILE` applies a JSON list of the same entries
to every cell. TX and RX audio files hold what the seams played and captured,
after paced silence, lost capture and faults, so `transmit_bandwidth` measures
the faulted TX.
