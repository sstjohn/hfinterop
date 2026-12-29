<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Ion HF staged PCM bench

This kit runs Ion HF with generated audio on a sample clock, in self-pairs and in pairs
with [hfmodem-ion](../hfmodem-ion/README.md), for contact and throughput cells. Both need
a current qualification (below); without one they are planned `not-applicable`
(`native-qualification-required`).
It provides native-reference checks and tools to prepare throughput comparisons.
The offline build uses the pinned Apache-2.0 `ion` and `ion-dsp` cores.
[pin.json](pin.json) fixes the source inventory, archive and compiler release.
<a id="explicit-evidence-and-admission"></a>

## Prepare and check the endpoint

```sh
hfinterop --kit ion setup --offline
hfinterop --kit ion demand --out /private/evidence/native-demand
hfinterop --kit ion flow --out /private/evidence/native-flow
hfinterop --kit ion tx --out /private/evidence/tx-fixtures
hfinterop --kit ion replay --out /private/evidence/replay
# Save executed installed qualification tests as /private/evidence/installed-green.xml.
hfinterop --kit ion admit --out /private/evidence
hfinterop --kit ion preflight
hfinterop --kit ion campaign --out /private/campaign --validation /private/channel-validation.json
```

## Runtime behavior

The runtime dependencies of the two Rust crates are the standard library and
each other. Setup requires the pinned compiler already installed on Linux ARM64;
it never installs a toolchain or downloads sources. Put `rustc` on `PATH`. Before
setup, make the pinned archive from an
[Ion HF](https://github.com/jesseforkum/ion-hf) clone with
`git archive --format=tar COMMIT`, compress it with gzip mtime 0, and save it
under the `archive` name in [pin.json](pin.json), in `single-impl/archives` below
`HFMODEM_INTEROP_CACHE`. The ordinary core is compiled separately and remains
unchanged. The staged core adds queue observations, renderer notifications and
diagnostic constructors, with one read-only hook at the native Node renderer. No
diagnostic constructor runs in a live endpoint.

The native `Node` preserves all receivers, carrier sense, stream tone responses,
lead-in silence, adaptive ARQ, HARQ, stream modes and callsign-derived session
seeds. The native default width is 2,450 Hz. Native input remains uncompressed.
The application polling cadence is 480 samples. Exact playback completion splits
an interval and invokes `Node::tx_done`; unrelated channel partitions do not add
native timer polls. RX still receives every partition, at most 480 samples. Native
operator journals are retained. Experimental `ION_*` environment overrides are
absent from this default configuration.

The endpoint uses the common sample clock, byte feeder and payload-prefix
checker. It verifies received bytes as they arrive. Every
HOST stage tops pending application input up to the shared 16,384-byte limit.
Native ARQ and stream objects have separate ownership. A stream falling back to
the native queue does not grant new application credit. The process has a 2 GiB
address-space ceiling, 256 MiB file ceiling and a 65,536-byte aggregate native
input bound. Native code has no network, radio or audio-device access.

## Required evidence

The demand check compares complete native rounds at the shared host limit
(`HIGH`) and at 65,536 bytes: every level of the 17-level 2.45 kHz ARQ ladder
(`WIDE_LEVELS`; the 500 Hz levels are not covered), both burst-length policies and cue requests, and every stream
option under both block-length policies. A shortened round is a shared harness
defect. Native held-queue probes exercise admission before connection, framing
without retirement, refill with retained native ARQ, and a short final offer.

TX fixtures cover complete native transmissions, including ordinary lead
silence, all 2.45 kHz ladder levels, maximum native fresh and HARQ trains, mixed
parity/fresh trains, rate-transition/chase spans, slice positions, stream
options and control waveforms. Four deterministic payload/session seeds are
rendered per shape. The staged Node output must equal a separate ordinary-core
renderer byte for byte, before and after one level adjustment per complete
transmission toward active 0.12 RMS. The common measurement independently
rejects clipping, nonfinite samples and level error above 0.10 dB, and records
occupied bandwidth without nominal-class exclusion. All
waveform/code/slot/cue/stream-option RX vectors use separately linked ordinary
and staged native receivers with identical inputs and output comparison. Each
vector but the tones is heard after 1 s of silence, as a running receiver would
hear it, and its decode point counts from the burst's first sample. Native
tone vectors also require the expected detected message. `tx` writes the plan,
then renders, compares and measures fixtures in batches of 64. It keeps only the
capture of each RX vector, the first seed of each planned waveform, code, slot,
cue and stream option, and requires the rendered shapes to pick the same set.
It reserves those captures and one batch from native duration bounds. Admission
plans, renders, measures and decodes everything again beside the evidence; the
plan, the measurement journal, the kept captures and the RX vectors must match.

Native sessions send 519- and 16,391-byte vectors through the common feeder,
retire native ownership, disconnect and retain five seconds of final audio. Each
runs twice before and after calibration, comparing journals and all four PCM
streams exactly. The short vector additionally compares the unchanged core's RX,
TX, native journals and lifecycle. Enabling throughput requires executed tests,
retained native captures, all repeats, successful cleanup and current source,
compiler, runtime and adapter bindings. A build alone never removes exclusion.

The campaign uses `initial-single/1` and the common report, workload, channel,
flow and bandwidth/Shannon metrics. It runs each selected cell twice and reports
only the first realization; repeats do not increase the independent sample
count. All captures and reports are private evidence. Future use fails closed
when retained evidence changes. The candidate's build field remains
`qualified=false`: only its separate record of passed throughput checks can
enable it for the common runner.
