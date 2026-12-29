<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Data2G staged PCM bench

The kit speaks `data2g/1.0` and pairs with itself and with
[hobby](../hobby/README.md).
The Linux ARM64 build uses Data2G v1.0.0-beta4, commit
`ed910284f53592f286f74bbf2b9516fc6ce95e19`, under Artistic-2.0 and
`LICENSE_exception`. [pin.json](pin.json) fixes the unprefixed git archive and
source inventory. Setup fetches the repository, verifies the release tag and
exact commit, constructs `git archive --format=tar COMMIT`, then compresses with
mtime zero and compression level nine. It verifies both digests before building.
`setup --offline` uses the same verified cache. No upstream files ship here.

CMake 3.24 or later, a C++20 compiler, system zlib development files, threads,
Python 3.13 or later and the bench numerical dependencies must be installed.
The native CMake target `data2g_core` is complete at this pin. It includes the
ARQ engine and device-free Host API, so the adapter uses the C++ core instead
of loading Data2G's Python package or Qt application. Separate pristine source
copies build the adapter and ordinary reference. Qt, audio-device backends,
rig-control dependencies, application servers and Python bindings are disabled.
The build requires system zlib and disables CMake dependency downloads.

The native `Engine.step` runs synchronously in 80-sample blocks at 8 kHz.
At RX, the owner accumulates the preceding channel interval. HOST admits data
inline through `Host.data_in`; TIMERS executes one complete native block only
on each 480-sample grid boundary. Its returned audio plays during the following
interval. All native RX results, host events and due timer work are drained at
that same boundary before the shared barrier acknowledges quiescence, including
at the observation cutoff. This combined synchronous call has no protocol
wall-clock timing. Smaller channel partitions never add native timer polls.
Native PTT and transmit completion remain those of the complete native block;
the adapter does not manufacture early completion callbacks.

The shared causal FIR converts 8/48 kHz with continuous filter state and a
192-bus-sample delay in each direction. The fixed block pipeline adds 10 ms.
Each complete native keydown supplies one scalar toward active 0.12 RMS, including
its converted FIR tail. Playback never gates or shortens native audio. Native
carrier sensing, adaptive GearPolicy, size hints, duplication, HARQ, nods,
identification, disconnect behavior and the CAP_NOFRONT offer remain enabled;
the recorded rate ceiling uses each burst's own front. Compression is off through
`DATA2G_COMPRESS=0`; other experiment overrides are cleared and the native decoder pool uses one thread.

`ptt_delay_s=0` clears configurable key-up delay; there is no added tail or
recovery delay. `dd_budget_s=nullopt` removes wall-time decoder budgeting,
while decision-directed decoding remains enabled. Worker mode and threaded TX
prebuffering are off. The advertised `t_turn` remains 1 s. Pinned documentation
says replies wait `t_turn + 1 s`; both pinned implementations instead use
`REPLY_START_S=2.5 s`, yielding the initial 3.5 s reply-start window. Native
reply-hold and disconnect airtime extensions remain intact. The shared
`interop_kit.rig('data2g')` records these fixed timings and the adapter delays.
[SEAMS.md](SEAMS.md) indexes the exact upstream interfaces and this discrepancy.

Native `Session.queued_bytes` distinguishes unsent application data from
unacknowledged retained data. `Host` uses zero BUFFER credit, preserving the
plain aggregate count. The common `NativeCredit` retains the framed frontier
through smaller retries. Every HOST stage tops pending input up to 16,384 bytes
in offers of at most 256 bytes. Actual synchronous queue growth establishes
native admission; receiver delivery never grants credit. Aggregate application
ownership is limited to 65,536 bytes. Isolated workers have a 2 GiB address-space
limit, a 256 MiB file limit, bounded IPC, private directories and owned process
group cleanup. Kernel socket/device restrictions are installed before loading
native code.

## Explicit evidence and admission

```sh
hfinterop --kit data2g setup
hfinterop --kit data2g demand --out /private/evidence/native-demand
hfinterop --kit data2g flow --out /private/evidence/native-flow
hfinterop --kit data2g tx --out /private/evidence/tx-fixtures
hfinterop --kit data2g replay --out /private/evidence/replay
HFINTEROP_TEST_DATA2G_NATIVE=1 python -m pytest --noconftest \
  tests/test_staged_data2g.py tests/test_data2g_admission.py \
  tests/test_ideal_rigs.py tests/test_throughput_bandwidth.py \
  tests/test_freedata_ion_review.py \
  --junitxml=/private/evidence/installed-green.xml
hfinterop --kit data2g admit --out /private/evidence
hfinterop --kit data2g preflight
hfinterop --kit data2g campaign --out /private/campaign \
  --validation /private/channel-validation.json
```

Without setup, the first two Data2G test modules run peer-free regressions and
skip explicitly native checks. No import, help, preflight or campaign builds
or fetches missing dependencies. All evidence paths are operator-owned; allow
space for one batch of TX fixtures, two complete replay passes and campaign
audio. Failed or skipped required tests cannot qualify a build.

Demand compares complete native rounds with HIGH and 65,536-byte native queues,
across allowed modes, caps, size hints and duplication choices. Held-queue probes
and ownership tests distinguish pending, framed and short final offers. TX
fixtures cover adaptive OFDM/CPM modes, size policies, RVs, controls, ID and nod
patterns and ID-prefixed keydowns, with four data seeds. A separately linked ordinary core renders the
same native wire objects. The shared measurement code checks level, clipping
and occupied bandwidth after conversion, including the tail; nominal caps never
exclude wider waveforms. `tx` writes the plan, then renders, compares and
measures fixtures in batches of 64 and keeps none of their audio, since no
receiver or later check reads it. It reserves one batch from the native burst
durations. Admission plans, renders and measures every fixture again beside the
evidence; the plan and the measurement journal must match. Live native shapes outside retained coverage fail.

Two-engine sessions follow the source's `tests/test_engine.py` harness: only
returned PCM connects engines. The common feeder delivers 519- and 16,391-byte
streams at each cap, twice before and after calibration, through retirement,
disconnect and a five-second audio tail. An independent ordinary-core driver
replays every retained native input and host operation, requiring identical
native PCM, decoded bytes and native INFO journals. Repeats require identical shared PCM
and lifecycle receipts. Build, runtime, compiler, adapter and retained evidence
hashes bind admission. Setup always leaves `qualified=false`; only an explicit
separate qualification receipt exposes a throughput backend.

The campaign uses `single_impl/campaign.py` gates and the common
`initial-single/1` plan and reports. It repeats each cell, retaining only the
first realization for independent sample counts. Missing evidence keeps a
candidate excluded; stale evidence fails preflight. All observations and reports
remain private operator artifacts.
