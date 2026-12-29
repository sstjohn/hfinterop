<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Single-implementation PCM benches

Mercury, FreeDATA, Ion HF, Data2G and Aether HF have different on-air
protocols. These benches operate on generated audio only. A kit's protocol
identity is the protocol and the version it declares:

| Identity | Protocol | Kits |
| --- | --- | --- |
| `mercury/1.9.28-rev0` | Mercury 1.9.28, link revision 0 | Mercury, [osprey](../osprey/README.md) |
| `data2g/1.0` | Data2G 1.0 on-air format | Data2G, [hobby](../hobby/README.md) |
| `aether/link-13` | Aether HF link protocol 13 | Aether HF, [hfmodem-aether](../hfmodem-aether/README.md) |
| `ion/hf/f063c1b64881f3649b461c533176a9c30ed0794e` | Ion HF | Ion HF, [hfmodem-ion](../hfmodem-ion/README.md) |
| `freedata/raw-arq/1` | FreeDATA raw ARQ/1 | FreeDATA |

Two kits with the same identity pair. A pair of two kits records
`pair_kind=mixed` and `interop=exercised`. A self-pair records
`pair_kind=self`, `interop=not-applicable`, reason `no-second-implementation`,
and an interop denominator of zero. Connection, delivery, integrity and cleanup
still have ordinary outcomes. A pair of different protocols is refused before
execution with `protocol-differs`, and a pair of one protocol's different
versions with `version-differs`. `capabilities` and the setup receipt name the
source a kit runs. Missing builds or native-reference checks are
preflight errors; they cannot be reported as unsupported operations.

<a id="required-surfaces-and-pins"></a>

## Interfaces and pinned sources

| Kit | Source commit | Native interface | Settings (Hz) | Platform |
| --- | --- | --- | --- | --- |
| Mercury | v1.9.28 `c336566a9d367fb87ff051dea560c0def6ec5dbe` | CR TNC parser and binary data over private IPC; native ARQ/carousel and bundled PHY | 500, 2300, 2750 | Linux ARM64; macOS not yet |
| FreeDATA | `2b3f037db7aefa5c693acbbf51548fd43cd0e1c3` | Raw ARQ command/event objects over private IPC; native Python ARQ and codec2 | 250, 500, 1700, 2438 | Linux ARM64; macOS not yet |
| Ion HF | v0.1.0-beta.1 `f063c1b64881f3649b461c533176a9c30ed0794e` | Native Node over staged sample IPC; native ARQ, HARQ and streams | 2450 | Linux ARM64; macOS not yet |
| Data2G | v1.0.0-beta4 `ed910284f53592f286f74bbf2b9516fc6ce95e19` | Native C++ core and device-free Host API over staged sample IPC | 500, 1200, 2300 | Linux ARM64; macOS not yet |
| Aether HF | v0.3.0-beta.24 `f1ab937bb2ac8e2d41f19d13f979dbaf892494c9` | Native granted engine and HF air over staged sample IPC | 500, 2300 | Linux ARM64; macOS not yet |

FreeDATA's codec2 source is pinned to
`310777b1c6f1af0bc7c72f5b32f80f6fd9136962`. Mercury retains its bundled
FreeDV modifications, MFSK and PSK implementations. The two PHY dependencies
are not interchangeable. Source archive and complete inventory hashes and
licence declarations are in [pins.json](../single_impl/pins.json) for Mercury
and FreeDATA, and in each kit's own pin.json for [Ion HF](../ion/pin.json),
[Data2G](../data2g/pin.json) and [Aether HF](../aether/pin.json).

Mercury's additional TCP frontend, FreeDATA P2P and network frontends,
Coppa, OpenPulseHF and non-Linux platforms are deferred. A host API
name does not imply waveform compatibility.

## Setup and evidence

The self-pair kits are supported on Linux ARM64; macOS is not yet qualified.
Mercury and FreeDATA setup requires Linux ARM64, Python 3.13 or later, GCC, Make
and CMake. Ion uses the pinned Rust compiler in its [pin.json](../ion/pin.json);
see [Ion setup](../ion/README.md). Use a native Linux filesystem for the
installation, cache and run directories: a filesystem that cannot enforce
Landlock rules is rejected. `HFMODEM_INTEROP_CACHE` selects an external cache
parent; the kits and all pristine archives have separate namespaces below
`single-impl`.

```sh
hfinterop --kit mercury setup
hfinterop --kit mercury fidelity --out /absolute/private/mercury-fidelity
hfinterop --kit mercury preflight
hfinterop --kit freedata setup
hfinterop --kit freedata fidelity --out /absolute/private/freedata-fidelity
hfinterop --kit freedata preflight
```

Setup alone writes a build record for the candidate. Fidelity checks compare the
adapter with native behavior and enable the paced adapter only when every
required check passes and retained evidence matches the build binding. Setup
records exact platform, compiler, Python, dependencies, source copies, adapter
inputs and artifact hashes. FreeDATA dependencies use a hash-locked wheel
inventory; codec2 is built from source. Mercury also builds a separate pristine
native reference archive. Its receipt also hashes installed NumPy/SciPy code,
extension libraries, bundled numerical libraries and metadata; a dependency
change requires fresh setup and fidelity. No moving installer or prebuilt codec
is used. `setup --offline` rebuilds from the verified archive/source and wheel
caches, without fetching. Failed setup preserves any valid enabled receipt.
Ordinary imports, help, preflight, scenarios and selftests never fetch or
compile. Runs fail closed on stale or missing receipts.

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
barrier order. Both ordinary paced interfaces therefore declare
`combined-native-step` and run as `paced-diagnostic/1`, excluded from
deterministic throughput. Native protocol timers and random backoff are
retained, with seeded native PRNGs for FreeDATA; pacing lateness is recorded. No
synthetic barrier or frozen decoder clock is claimed. Ppm/delay/echo extensions
are not enabled here.

The worker installs kernel socket/device restrictions before loading native
code. Mercury omits socket reactors, hardware, UI and persistence startup;
FreeDATA does not start its server/context services, and every PortAudio entry
point is refused. Native modulation, RX DSP, dispatch, raw ARQ and timers remain
in use; upstream decoded-frame TESTMODE is never enabled. Logical PTT is
retained. There are no leased TCP ports on these process interfaces. Every
worker has bounded IPC and owned process-group cleanup. Each endpoint gets a
30-second EOF grace before forced retirement, allowing Mercury's native
25-second active-session disconnect deadline. Cleanup is additional to the
pair's traffic budget; nonzero exits or surviving processes fail the run.
Commands request nice 19 and single-threaded numerical libraries.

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

<a id="throughput-admission"></a>

## Required throughput checks

The ordinary paced self-pair benches keep `combined-native-step`: their native
workers and protocol timers use wall-clock pacing, without pausing at each
sample boundary. The separate sample-clock runtime can enter the common runner
only after passing the current required checks. Its native timing regressions,
bounded storage, native round demand, full-tail replay and complete calibrated
TX fixtures are checked before the endpoint becomes eligible. See the [candidate
workflow](../mercury/README.md).

Pair results retain `host_flow_observations` per endpoint: total offered,
host-acknowledged, rejected and known/unknown native-admission bytes, the peak
sum of observed pending components, and minimum observed free space. Flow is
sampled before and after offers and periodically during the run. These are
observations for later storage-limit checks, not an inferred storage guarantee.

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

The ordinary FreeDATA pair API records live command bytes, ARQ object bytes,
receive/audio queues and whole-object slots. Those diagnostic observations do
not grant byte-stream credit. Its separate sample-clock runtime uses bounded
reservations, then records native admission when the raw session registers and
retirement when the native state manager removes it. Native random backoff,
decoder waits, ARQ waits and periodic session cleanup use the sample clock.
Randomness is seeded before native initialization. The shared feeder still
offers at most 256 bytes at a time and tops host-pending up to 16,384 at every
HOST boundary.

Raw messages preserve compression OFF. Successive messages use the same stream
payload and prefix checker; no synthetic connect event is generated. Observation
cutoff stops new reservations, and teardown drains already reserved native
messages. The required throughput checks bind timing, native queue use and
demand, repeated complete session tails, native renderer comparisons, and
calibrated level and occupied-bandwidth receipts before the paced exclusions are
removed. Missing or stale evidence cannot promote a candidate. Deferred P2P
retains `native-compression-required`. See the [raw-session
workflow](../freedata/README.md).

`characterize-hf/1` retains exactly its VARA/ARDOP selection. The opt-in
`characterize-single/1` and `initial-single/1` planners require native self-pairs
and apply the same flow, spectrum, level and timing gates. The initial plan uses
one independent realization of each standard condition. A full eligible
setting would add four caller/direction configurations and
`4 × (2 + 42 × 381) = 64,016` sessions. Three settings would cost 192,048
sessions. Counts and audio reservations are computed; measured time/disk
estimates require actual timing receipts, and no six-hour estimate is assumed.
Full sweeps are not a release gate.

## Ion HF evidence

[Ion HF](../ion/README.md) uses separately compiled ordinary and staged Rust
cores at a fixed offline pin. Its Node owns native carrier sense, streaming RX,
adaptation and sample-timed completion. Records of explicit demand, native
queue, complete TX/RX vector and repeated session checks are required for
throughput runs. The common byte feeder, observation deadlines, prefix metric
and report apply unchanged. Without the required checks, the backend remains
excluded; stale retained evidence fails preflight. Ion HF has no paced self-pair
interface.

## Data2G evidence

[Data2G](../data2g/README.md) builds the pinned C++20 HF core and its
device-free Host API, with native adaptive modes enabled at 500, 1200 and
2300 Hz. Setup verifies a reproducible git archive and the file inventory. A
separately linked native driver replays retained two-engine audio and host
inputs and compares PCM, decoded bytes and native journals. The README records
the fixed native and adapter timing. Data2G has no paced self-pair interface.

## Aether HF evidence

[Aether HF](../aether/README.md) runs a small Rust bridge over the native
granted engine and HF air on staged sample timestamps, at 500 and 2,300 Hz.
Configurable rig leads are zero; fixed decode, keying and slot budgets are
recorded. The daemon's network host and KISS surfaces are deferred. Setup reads
a locally supplied git archive and verifies its archive and inventory hashes.
Native-reference, round-demand, flow, replay, occupied-bandwidth and level
records are required before throughput runs. Aether HF has no paced self-pair
interface.
