<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Single-implementation PCM benches

Mercury and FreeDATA have separate wire-protocol identities and self-pair
series. These benches operate on generated audio only. A self-pair records
`pair_kind=self`, `interop=not-applicable`, reason
`no-second-implementation`, and an interop denominator of zero. Connection,
delivery, integrity and cleanup still have ordinary outcomes. Cross-protocol
pairs are rejected before execution. Missing builds or fidelity are preflight
errors, never structural N/A.

## Required surfaces and pins

| Kit | Source commit | Native surface | Settings (Hz) | Platform |
| --- | --- | --- | --- | --- |
| Mercury | `86f218b79ee599cefce1b123cc4dc3e25e65be99` | CR TNC parser and binary data over private IPC; native ARQ/carousel and bundled PHY | 500, 2300, 2750 | Linux ARM64; macOS not yet |
| FreeDATA | `2b3f037db7aefa5c693acbbf51548fd43cd0e1c3` | Raw ARQ command/event objects over private IPC; native Python ARQ and codec2 | 250, 500, 1700, 2438 | Linux ARM64; macOS not yet |

FreeDATA's codec2 source is pinned to
`310777b1c6f1af0bc7c72f5b32f80f6fd9136962`. Mercury retains its bundled
FreeDV modifications, MFSK and PSK implementations. The two PHY dependencies
are not interchangeable. Source archive and complete inventory hashes and
licence declarations are in [pins.json](../single_impl/pins.json).

Mercury's additional TCP frontend, FreeDATA P2P and network frontends,
Ion HF, Coppa, OpenPulseHF and non-Linux platforms are deferred. A host API
name does not imply waveform compatibility.

## Setup and evidence

The 0.3.4 self-pair kits are supported on Linux ARM64; macOS is not yet
qualified. Setup requires Linux ARM64, Python 3.13 or later, GCC, Make and CMake. Use a native
Linux filesystem for the installation, cache and run directories: a filesystem
that cannot enforce Landlock rules is rejected. `HFMODEM_INTEROP_CACHE` selects
an external cache parent; the two kits and all pristine archives have separate
namespaces below `single-impl`.

```sh
hfinterop --kit mercury setup
hfinterop --kit mercury fidelity --out /absolute/private/mercury-fidelity
hfinterop --kit mercury preflight
hfinterop --kit freedata setup
hfinterop --kit freedata fidelity --out /absolute/private/freedata-fidelity
hfinterop --kit freedata preflight
```

Setup alone writes a candidate receipt. Fidelity enables the paced adapter only
when every required check passes and retained evidence matches the build
binding. Setup records exact platform, compiler, Python, dependencies, source
copies, adapter inputs and artifact hashes. FreeDATA dependencies use a
hash-locked wheel inventory; codec2 is built from source. Mercury also builds a
separate pristine native reference archive. Its receipt also hashes installed
NumPy/SciPy code, extension libraries, bundled numerical libraries and metadata;
a dependency change requires fresh setup and fidelity. No moving installer or prebuilt
codec is used. `setup --offline` rebuilds from the verified archive/source and
wheel caches, without fetching. Failed setup preserves any valid enabled
receipt. Ordinary imports, help, preflight, scenarios and selftests never fetch
or compile. Runs fail closed on stale or missing receipts.

Mercury fidelity compares independently linked native and adapter backend
vectors across HF startup/control modes, including custom MFSK/PSK modes,
then compares fragmented CR commands with the original native line entry.
FreeDATA compares native modulator bursts with independent codec2 API
construction and checks raw command bytes. For every HF mode, worker RX
(`Native.step`, including float conversion and partition buffering) is compared
with a separate process using the native audio callback and RX processing
entry. Both receive the same paced 48 kHz burst and silence vectors, with a
two-second audio tail and bounded decoder drain. Ordered decoded PHY frames
must match exactly, including empty results; these probes stop ARQ dispatch
so arbitrary PHY vector bytes are not treated as application commands.
The reference and adapter may agree on a native decode failure; that is not a
successful decode claim. Isolation, actual queue observations, paced timing,
conversion partition invariance and process retirement are separate checks.
Evidence describes the scope and differences; it does not qualify staged
scheduling or all possible native behaviors.

## Audio, timing and isolation

Both endpoints are fresh processes with private home/config/cache directories.
Only their 48 kHz mono float64 little-endian PCM crosses the causal channel,
in 480-sample partitions. Mercury uses a pinned stateful 6:1 FIR conversion
with 192 bus samples of delay in each direction, unity gain, PCM16 scale 32768,
round-to-nearest/ties-to-even and explicit saturation. Filters persist across
frames. FreeDATA retains its native codec2 8/48 kHz resampler and RF frontend:
50 ms playback blocks and 100 ms RX DSP blocks are buffered continuously.
Its configured native gain and auto-level/busy policies remain active.
Playback completion is observed after the last local output partition.

Native asynchronous workers and wall-time waits cannot acknowledge the staged
barrier order. Both surfaces therefore declare `combined-native-step` and run
as `paced-diagnostic/1`, excluded from deterministic throughput. Native protocol
timers and random backoff are retained, with seeded native PRNGs for FreeDATA;
pacing lateness is recorded. No synthetic barrier or frozen decoder clock is
claimed. Ppm/delay/echo extensions are not enabled here.

The worker installs kernel socket/device restrictions before loading native
code. Mercury omits socket reactors, hardware, UI and persistence startup;
FreeDATA does not start its server/context services, and every PortAudio
entry point is refused. Native modulation, RX DSP, dispatch, raw ARQ and
timers remain in use; upstream decoded-frame TESTMODE is never enabled.
Logical PTT is retained. There are no leased TCP ports on these IPC surfaces.
Every worker has bounded IPC and owned process-group cleanup. Each endpoint
gets a 30-second EOF grace before forced retirement, allowing Mercury's native
25-second active-session disconnect deadline. Cleanup is additional to the
pair's traffic budget; nonzero exits or surviving processes fail the run.
Commands request
nice 19 and single-threaded numerical libraries.

## Scenarios

```sh
hfinterop --kit mercury scenarios
hfinterop --kit freedata scenarios
hfinterop --kit mercury pair --bw 500 --caller A --direction 'A->B' \
  --channel clean --out /absolute/private/mercury-clean
hfinterop --kit freedata pair --bw 500 --caller B --direction 'B->A' \
  --channel fading --out /absolute/private/freedata-fading
```

`scenarios` enumerates every setting, both callers and both directions.
`pair` defaults to two exact-byte messages in opposite directions, a 90-second
wall budget and a fresh output directory. Choose `identity`, filtered `clean`,
`awgn` or selected moderate `fading`; noise uses SNR2500 with a recorded seed.
`--seconds` is bounded to 600 and `--payload-bytes` to 65536. Caller and bulk
direction are distinct selections. `--peer-bw` sets B independently; the inventory
also enumerates unequal settings under the native minimum-ceiling negotiation. `bulk`, `sizes-turns`,
`idle-close-reconnect`, `host-fragmentation`, `backpressure`, `loss`,
`wrong-target`, `listen-off` and `directional-blackout` are explicit scenarios.
FreeDATA's messages are independent message sessions: its caller is the message
sender (`message-session-caller-is-sender` for an independent opposite direction); persistent turn/close,
TNC fragmentation and listen-off operations are marked
`message-session-operation-unsupported`, not simulated as native controls.
Backpressure passes require a native busy/full rejection or an observed full host ring,
as well as exact delivery. A small Mercury payload may never cause pressure
and must then fail with `pressure-unobserved`. FreeDATA probes its busy
whole-object slot with a second offer. Reconnect requires native
CONNECTED → DISCONNECTED → CONNECTED events at both endpoints; a missing
transition reports `reconnection-unobserved`. The idle interval starts only
after both native endpoints report disconnection.

Run output, logs, timing observations, exact payloads and native outcomes are
private operator artifacts. This guide contains methods and capabilities only.

## Throughput admission

The 0.3.4 release ships self-pair benches; throughput admission is deferred.
Both keep `combined-native-step`: the native workers and protocol timers still
use wall-clock pacing, without staged quiescence.

Pair results retain `host_flow_observations` per endpoint: total offered,
host-acknowledged, rejected and known/unknown native-admission bytes, the peak
sum of observed pending components, and minimum observed free space. Flow is
sampled before and after offers and periodically during the run. These are
observations for later admission work, not an inferred storage guarantee.

Mercury records host-ring occupancy/free space, in-flight bytes and bus message
submission/retirement counters. Ring and in-flight reads hold the native session lock, but bridge writes
remain asynchronous. Their sum excludes bus/bridge bytes and carousel storage.
Bus acknowledgement remains separate from native ring admission. Native
`BUFFER` includes provisional accounting and is never free-space credit.
`native-flow-bound-unproven` remains applicable.

Mercury fidelity retains private `spectrum-level.json` evidence for every HF
mode in the reference inventory, at native 8 kHz and after the pinned 48 kHz
conversion. Measurements use full finite bursts, an unwindowed one-sided FFT
and equal-tail 99% energy bandwidth; RMS, peak, crest factor and saturation
counts use PCM full scale 1. The converted signal includes the FIR tail.
These measurements do not establish negotiated payload levels or spectrum
limits: `all-mode-spectrum-unqualified` and `fixed-level-unqualified` remain.
Measurement values and run results are not published in this guide.

FreeDATA records live command bytes, ARQ object bytes, receive/audio queues and
available whole-object slots. The command/ARQ sum may count overlapping
references; byte free space remains unknown. Its bounded host API accepts at
most one 65536-byte object while idle, not incremental stream credit. Raw
objects preserve compression OFF, but cannot implement the unchanged 256-byte,
8192/4096-watermark saturation contract. `whole-object-admission` and
`native-flow-bound-unproven` remain alongside `combined-native-step`.
Deferred P2P also has `native-compression-required`.

`characterize-hf/1` retains exactly its VARA/ARDOP selection. The opt-in
`characterize-single/1` planner accepts Mercury self-pairs only and applies the
same flow, spectrum, level and timing gates; current exclusions produce no
eligible comparison. FreeDATA comparison remains unavailable. A full eligible
setting would add four caller/direction configurations and
`4 × (2 + 42 × 381) = 64,016` sessions. Three settings would cost 192,048
sessions. Counts and audio reservations are computed; measured time/disk
estimates require actual timing receipts, and no six-hour estimate is assumed.
Full sweeps are not a release gate.
