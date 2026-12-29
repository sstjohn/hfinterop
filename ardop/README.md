<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# ARDOP kits

These kits exchange generated PCM through a clean 50 ms cable. Each station
runs its selected native PHY, ARQ logic, and host parser in a fresh process.
The tested interface is the native host parser, recorded as
`native-host-parser`; requests for `core-session` or
`tcp-host` produce explicit not-applicable rows. The command/data deframer is
independent of each native parser, and TCP transport behavior is a separate test
interface.

| Kit selector | Source | Build targets |
| --- | --- | --- |
| `ardopcf` | [pflarue/ardop](https://github.com/pflarue/ardop) | Linux AArch64, macOS ARM64 |
| `ardopb` | [rfb/ardopb](https://github.com/rfb/ardopb) | Linux AArch64, macOS ARM64 |
| `m0lte` | [M0LTE/M0LTE.Ardop](https://github.com/M0LTE/M0LTE.Ardop) | Linux AArch64, macOS ARM64 |
| `besra` | [sstjohn/hfmodem](https://github.com/sstjohn/hfmodem) tag `v0.10.3`, Burst off | Linux AArch64, macOS ARM64 |
| `besra-burst` | [sstjohn/hfmodem](https://github.com/sstjohn/hfmodem) tag `v0.10.3` ([Besra with Burst](../besra-burst/README.md)) | Linux AArch64, Linux x86-64, macOS ARM64 |
| `ardop2-tnc` | ARDOP 2 TNC 2.0.0 field test 623, closed source ([ARDOP Burst](#ardop-burst)) | Linux x86-64 and AArch64 |
| `ardop2-tnc-alpha2` | ARDOP 2 TNC 2.0.0-alpha.2, closed source ([ARDOP Burst](#ardop-burst)) | Linux x86-64 and AArch64 |

[pins.json](pins.json) records full commits, archive hashes, source inventories,
and licences; a tag pin leaves them to setup, which records what the tag resolved
to. Besra selects the three runtime package trees together from the pinned public
hfmodem snapshot. [capabilities.json](capabilities.json) describes
entry points, interfaces for input while busy, and forced-family controls. A
build target runs only with matching local fidelity and isolation evidence.

## Prerequisites

Complete the [shared installation instructions](../README.md#install), keep
that environment active, and add the ARDOP selftest dependencies:

```sh
python -m pip install 'hfinterop[ardop,test]'
```

The C kits need a C compiler. M0LTE uses the exact .NET SDK in
[sdk.json](sdk.json), with roll-forward disabled, and the packages in
[m0lte-packages.json](m0lte-packages.json); install that SDK separately and set
`HFINTEROP_DOTNET` to its absolute path. macOS pins Microsoft cask SDK
11.0.101 / net11.0 (default `/usr/local/share/dotnet/dotnet`); Linux retains
10.0.107 / net10.0. The reference uses the same recorded SDK and framework. Tests, fidelity checks and pair runs
never download anything.

## Setup

```sh
export HFINTEROP_ARDOP_CACHE=/absolute/path/to/ardop-cache
hfinterop --kit ardop setup ardopcf
hfinterop --kit ardop setup besra
```

Setup fetches hash-verified sources and locked packages into the external
cache, and every build starts from a fresh verified copy of the source.

`setup besra` and `setup besra-burst` need the pinned hfmodem tag to be
published. Setup of a tag pin refuses until then, and afterwards records the
commit and hashes the tag resolved to. To test a local commit instead, set
`HFMODEM_TREE` to a clean checkout and `HFMODEM_COMMIT` to its commit; a kit
pinned to an hfmodem tag, or with no commit pinned, then takes that commit.

A kit in its own directory beside `ardop/` with an `ardop-kit.json` joins the
kit tables.

## Fidelity checks

Fidelity checks compare each adapter with its native reference. Give each one
a fresh output directory:

```sh
hfinterop --kit ardop fidelity ardopcf --out /absolute/private/ardopcf-fidelity
hfinterop --kit ardop fidelity besra --out /absolute/private/besra-fidelity
```

The comparison covers native-rate control/data PCM, host transitions, timer
expiry, turnaround and playback completion, preserving transition order even at
equal timestamps. The ARDOPB reference executes the pinned native
`ardop_loop_step`, and its adapter holds RX and timer dispatch while native
playback is active. Fidelity then checks scheduling perturbations, isolation and
level calibration, and retains the reference inputs, outputs and timing
mappings in the supplied directory. The runner rejects missing or outdated
fidelity evidence, and runtime receipts refer to its files by hash, so keep the
evidence directory.

All commands run at nice 19 with six numeric thread limits set to one. The
workers have private pipes, empty homes/configuration/cache directories,
closed inherited descriptors, and kernel restrictions on device and socket
access. macOS requires `sandbox-exec`; Linux requires seccomp and Landlock.
The runner stops workers and their process groups after each cell.

## Plan and run

```sh
hfinterop --kit ardop selftest -q -k peer_free
hfinterop --kit ardop matrix --list --out /absolute/private/ardop-plan.json
hfinterop --kit ardop pair --kits ardopcf besra --bandwidths 200 500 1000 2000 \
  --callers A B --out /absolute/private/ardop-pair
hfinterop --kit ardop results /absolute/private/ardop-pair/result.json
```

The default matrix has ten unordered pairs including four self-pairs, four
bandwidths, and two callers: 80 cells per scenario. `--profile max-both` uses
matching MAX policies. `--profile negotiation` expands every ordered pair of
bandwidth limits, both policies per endpoint, and both callers: 1,280 cells per
scenario. An independent check records whether bandwidth negotiation should
accept or reject each pair. `--list` expands the complete plan without starting
stations.

The ARDOP 1 matrix never includes the ARDOP 2 kits. Select them with
`--protocol ardop-burst`, described under [ARDOP Burst](#ardop-burst).

`--scenarios` selects `baseline-bidi`, `bulk-a`, `bulk-b`, `sizes-and-turns`,
`idle-close-reconnect`, `mode-coverage`, `forced-4fsk`, `forced-4psk`,
`forced-8psk`, `forced-16qam`, `negative-paths`, or `host-contract`.
Baseline sends distinct binary payloads in both directions, idles, reverses
direction again, and closes. Bulk transfers contain 64 KiB. Size cases use
1, 255, 256, 257, 1,024 and 4,096 bytes with planned host fragmentation.
Reconnect cases use both close initiators, idle intervals, fresh payload
generations, and abort while pending and connected. Native frame observations
remain separate from requested mode policies. Unsupported forced controls,
TCP-specific checks, and `loss-recovery` have explicit not-applicable reasons.

The baseline matrix retains its clean cable. Shared [channel sweeps](../CHANNELS.md)
select `protocol = "ardop1"` and these same kit IDs. Eligible workers use the
common duplex channel, sample clock, payloads, metrics and attempt storage.
ARDOPCF, ARDOPB and Besra expose separate completion, RX, host and timer stages
at four-bus-sample native resolution. Native waits retain host offers in sequence;
parser admissions are recorded separately. M0LTE uses the generic combined
sample-step rule: completion, RX, host inputs, sample delays and native polling
run in that fixed order inside one TIMERS step. Earlier replies acknowledge
queueing; parser admissions follow the combined step. Its next-event report
includes the 480-sample polling grid, playback completion and sample delays.
Native ARQ flow uses `Engine.OutboundCount`, with a 64 KiB admission allowance.

The Besra kit feeds the receiver continuously and is deterministic under the
staged clock.

A verified build and passing native-reference checks remain mandatory. Hardware
harnesses and over-air operation are outside this release.

## ARDOP Burst

Burst is the waveform and stream protocol that ARDOP 2 adds to ARDOP. Two
stations agree on it inside an ARDOP call (`ARQCALL`) or from the first
transmission (`BURSTCALL`), and then carry all traffic in one named stream.
`--protocol ardop-burst` runs the Burst kits, `ardop2-tnc`, `ardop2-tnc-alpha2`
and `besra-burst`, and a cell passes only when the traffic travelled in Burst.

### The closed program

Every other kit builds from public source. The ARDOP 2 TNC is closed
source, and hfinterop never redistributes it:

- No file of it belongs in the repository, a package, a CI artifact or a
  published result. A distribution test rejects compiled programs and the
  pinned hashes.
- Each user fetches their own copy from the publisher into the external cache.

Each pinned release is its own kit: `ardop2-tnc` is 2.0.0 field test 623 and
`ardop2-tnc-alpha2` is 2.0.0-alpha.2. [ardop2-pins.json](ardop2-pins.json) holds
each kit's version and the file names and SHA-256 of its builds. Each kit has its
own cache directory and fidelity receipt, so both can be prepared side by side.
Setup makes one plain request and checks the result against the pin. If the site
refuses, or answers with a web page, setup stops and says so. Download the file
in a browser instead, and give it to setup, which applies the same hashes. The
publisher keeps only its newest build online, so an older kit such as
`ardop2-tnc-alpha2` needs a copy saved earlier:

```sh
hfinterop --kit ardop setup ardop2-tnc
hfinterop --kit ardop setup ardop2-tnc-alpha2 --from ~/Downloads/FILE
```

`--from` takes an archive, a folder, or the program and its library as two
files. Names and layout do not matter; the contents must be the pinned ones.

The program runs on Linux only. The macOS build is signed with the hardened
runtime, which ignores the library that puts the program on the sample clock. On
a Mac, use a Linux container.

Another build: run `hfinterop --kit ardop record ardop2-tnc FILE` on the
downloaded archive, find the installed pins with `python -c 'import pathlib,
hfinterop; print(pathlib.Path(hfinterop.__file__).parent / "ardop" /
"ardop2-pins.json")'`, and replace the platform's entry under `platforms` of the
kit with the printed one. Set that kit's `version`, then run `setup KIT --from
FILE` and `fidelity KIT`. A kit prepares one build per platform at a time, and
its results record that build's hashes.

### Run

```sh
hfinterop --kit ardop fidelity ardop2-tnc --out /absolute/private/ardop2-fidelity
hfinterop --kit ardop matrix --protocol ardop-burst --out /absolute/private/burst-matrix
hfinterop --kit ardop pair --protocol ardop-burst --kits ardop2-tnc \
  --bandwidths 1000 --calls BURSTCALL --callers B --out /absolute/private/burst-pair
```

Each kit pair has limits of 500, 1,000, 2,000 and 2,400 Hz, both calls and both
callers: 16 cells. The default matrix runs every pair of Burst kits, self-pairs
included, for 96 cells per scenario; `--kits` narrows it. `--scenarios` takes
`baseline-bidi`, `bulk-a`, `bulk-b`, `sizes-and-turns`, `idle-close-reconnect`
and `negative-paths`. All run on the clean cable.

A pass requires all of these:

- Both stations report the same stream name.
- Both report a Burst width after the call, and it is the narrower of the two
  limits. A station that reports no width, or only one from before the call,
  fails.
- Every payload byte arrives in order, in both directions.
- Both stations report a close whose sent and received counts equal the bytes
  that the bench delivered.

A contact that stays in ARDOP 1, or reports another width, fails with
`burst-not-agreed`, and a missing or wrong close report fails with `burst-close`.

Some checks need a profile or scenario. `--profile negotiation --calls ARQCALL`
crosses all limits and expects the narrower width. `negative-paths` calls a
wrong target, calls a listener with `LISTEN FALSE`, then turns Burst off at the
listener: a `BURSTCALL` must be refused, and an `ARQCALL` must fall back to
ARDOP 1 without a Burst stream. `idle-close-reconnect` opens a new stream for
every session and checks that each has its own name and width.

Channel sweeps select `protocol = "ardop-burst"` with `bandwidth_policy =
"max-both"`; see [Channels](../CHANNELS.md#eligible-stations). A sweep session
counts as connected when its Burst stream opens, and fails when the reported
width differs from the cell's. The throughput comparison excludes Burst. It
refills a sender's queue from the count of bytes that the modem has not yet put
on the air, and the ARDOP 2 TNC reports only the bytes that are not yet
confirmed. Use the `goodput_bps` of the `bulk-a` and `bulk-b` cells instead.

### Scenario plans

```sh
plans=$(python -c 'import pathlib, hfinterop; print(pathlib.Path(hfinterop.__file__).parent / "ardop")')
hfinterop --kit ardop scenarios "$plans/burst-scenarios.toml" --out /absolute/private/scenarios
```

The shipped plan, [burst-scenarios.toml](burst-scenarios.toml), is also inside
the installed package. A plan (`schema = "hfinterop.ardop-burst-scenarios/2"`)
names a seed, a default channel, two Burst kits and its cases. A case runs each
kit with itself and the two kits together, or each kit against its `peers`, and
leaves out a pair where a station's kit lacks the case's `off` switch. Every
pair of a case meets the same channel and station seeds, as does a case that
names another in `seeds_from`. Each pair runs twice over the simulated channel,
once with each station calling. Stations are half duplex unless a case sets
`duplex = "full"`. Kinds:

- `burst`: a Burst contact as in the matrix.
- `classic`: an `ARQCALL` contact that must stay classic ARDOP; `off` turns
  Burst off at either end by `forced`, `host` or `start`, as the kit allows.
- `refused-call`: `suffix` adds a callsign suffix; at each station, every
  command naming one must be answered at once by a `FAULT` line naming that
  command, and the station must not key.
- `robust-word-loss`: once `fade_after_bytes` have arrived, the sender's signal
  fades by `fade_db` and its keying number `lose` after that is silenced; every
  byte must still arrive and both close reports must match.
- `identify`: a one-way transfer of `seconds`; each station must identify at
  least every `id_interval_s` plus `slack_s`.
- `receive-only-id`: after a one-way transfer and close, each station must have
  identified and its peer's host must have been given its call.
- `early-close`: once the link is up the callee sends `command`, `ABORT` or
  `DISCONNECT`, and both stations are watched for `seconds`. The result records
  each station's host lines and keyings from the close and when its host
  reported the link down; a station that never did fails the session.
- `recall`: once `outage_after_bytes` have arrived, nothing of the caller
  reaches the callee until the caller reports the link down, at most `seconds`.
  The caller then calls again at once and sends `bytes`. The result records when
  each station ended the old session, the caller's last reported queue, whether
  the callee still held the session at the call, each station's keyings, host
  lines and new link after it, and what reached the callee: the new stream, and
  apart from it any bytes of the old session. The new bytes must arrive and the
  callee must report the new link; bytes that reach it without one are counted.
  The outage fades the caller by 200 dB, so the case needs a channel with noise
  and `snr_db` below 180.

Every check is scored at both stations. `cwid = true` starts Burst kits with
`CWID TRUE`.

The table lists each session's pair, caller, outcome and the seconds from
connection to the first delivered byte. `table.json` adds the seeds. A session
that does not pass keeps both directions' audio, sent and heard, beside its
`result.json`. A `FAULT BURST DIGEST MISMATCH` line fails the session and is
listed as a finding. The contact matrix plan beside it,
[burst-contacts.toml](burst-contacts.toml), is described with
[Besra with Burst](../besra-burst/README.md#contacts).

### The ARDOP 2 program on the sample clock

The program is not modified. It uses its own direct-PCM port, a shared file in
place of a sound card. Setup compiles [ardop2/clock.c](ardop2/clock.c), a library
loaded beside the program that supplies its clock, waits, random numbers and two
host descriptors. One thread runs at a time and time advances only when the
worker grants it, so a cell repeats exactly and runs faster than real time. The
worker keeps its restrictions on sockets and devices.

The fidelity reference is the same program with its own clock and threads, in
real time. Whole contacts must match sample for sample. Two kinds of frame carry
a value that the sender measured, a delay in `ConAck` and a receive quality in
`DataACK`, and are compared by kind and length. Starts are compared as gaps from
the previous transmission, within 0.25 s. The comparison takes several minutes
and needs a computer that keeps up with real time; a run that falls behind is
repeated.

The bench waits 3 s after start before it calls. The program accepts calls only
after its audio opens, 2 s after start.

Burst frames are limited by peak, so `fixed-tx-peak-019/1` gives each station one
gain for all its frames, from the largest peak of its fixtures. Peak 0.19 puts a
4FSK control frame at active RMS 0.12, the reference of the other kits. Burst data
frames then have a lower RMS, as they do on a transmitter with limited peak power.

## Read local records

Every kit uses the same result schema and reader. Read the status first:
`pass`, `fail`, `harness-error`, `not-applicable` or `not-run`.

| Evidence | Fields |
| --- | --- |
| Identity | Source, build, runtime and capability declarations |
| Delivery | Payloads, exact received bytes and host events |
| Timing | Sample times, frame observations and calibration |
| Process completion | Worker return codes and cleanup |

Disconnected ARQ monitor output is retained separately from connected-session
application deliveries, in native event order. Only pass/fail rows enter the
protocol-observation denominator. A barrier or process failure is a harness
error. Protocol termination, byte-integrity errors, and administrative deadlines
remain distinct; deadlines leave delivery time incomplete (censored).
Unavailable retry observations are null with a reason.

Use a fresh operator directory for each run. Results, waveforms, diagnostics
and validation evidence stay outside the package and public export. A selected
cell records its outcome even when setup, admission or execution fails.

## Timing and levels

The bus runs at 48 kHz and each native audio interface at 12 kHz. The
ARDOP 2 program takes 48 kHz audio, so its samples pass unconverted, with the
converters' delay. Shared
stateful FIR conversion uses the frozen coefficients in
[conversion.json](conversion.json), normalized
PCM16 with divisor 32,768, ties-to-even inverse rounding, and saturation counts.
The two 128-sample conversion delays and 2,144 samples of padding total the
2,400-sample first-path budget. `fixed-tx-rms-012/1` freezes gains from clean
native fixtures by bandwidth/frame family at nominal active RMS 0.12.
Within-frame amplitude ratios remain native; blocks are never normalized.

At each absolute sample boundary, completion precedes received samples, host
inputs in endpoint sequence order, and timers. Continuations drain before the
next stage. Both stations acknowledge a barrier before time advances; steps
split at native transmit/delay and host-input boundaries. Wall time only bounds
stalls. A rendered frame completes after consumption. Adapter-specific native
waits, passive receive capture latency, asynchronous continuation ordering and
PTT meanings are retained in the fidelity receipt.
Host offers and native parser admission have separate timestamps. A native
synchronous wait defers admission in sequence until its sample deadline; a
completed pipe write is not reported as parser admission.

## Round-demand components

`hfinterop throughput demand --protocol ardop1 --kit KIT --bandwidth HZ
[--bandwidth HZ ...] --out FRESH` measures native round demand for `ardopcf`,
`besra`, `m0lte` or `ardopb` against prepared, admitted sources. It never
fetches kits. The bench marks `ardopb` demand incomplete when its pinned TX
queue bound equals HIGH. Besra demand runs only on an hfmodem commit with a
demand review in `besra_demand_reviews.json`; select another reviewed commit
with `HFMODEM_TREE` and `HFMODEM_COMMIT`.

Each kit runs its unchanged ARQ code through the worker's own stage order. Peer
frames arrive as native PCM, every usable HOST refills the queue to the case
bound, and every native read is checked against original-offset payloads. A
setting's demand is the largest sum of newly framed original bytes between two
usable HOST opportunities. Coverage is `all-enabled-native-rounds/1` only when
the source audit of queue references passes and every declared entry, mode,
parity, window and pattern runs. HIGH must also equal the reference queue,
recording must not change PCM or native state, a perturbed block size must give
the same reads, and two captures must be byte-identical. Each setting keeps both
captures and `round-demand.json`.

Completed evidence belongs under the waveform manifest's
`feeder.native_round_demand`; preserve its other feeder fields. Admission and
`observe()` recheck the capture's descriptor, source audit, worker, setting,
probe files, replay and the enabled data/control inventory. Mode IDs are native
type bytes. Waveform, rate, level and storage admission remain separate.

Opt-in native targets: `HFINTEROP_TEST_NATIVE_DEMAND=1 pytest
tests/test_ardop_demand_native.py`; self-pairs also need
`HFINTEROP_TEST_CHANNEL_VALIDATION`.

## Admission fixtures

`ardop_admit` produces waveform fixtures, worker gain checks, storage budgets
and feeder witnesses for `hfinterop throughput admit`. Run its modules from the
installed harness directory, with prepared sources and current fidelity and
round-demand evidence. Each kit has a fixture renderer and a storage module:

| Kit | Fixtures | Storage |
|---|---|---|
| `ardopcf` | `python -m ardop_admit.ardopcf render OUT DEMAND` | `ardop_admit.storage` |
| `m0lte` | `python -m ardop_admit.m0lte render OUT DEMAND` | `ardop_admit.m0lte_storage` |
| `besra` | `python -m ardop_admit.besra render OUT DEMAND` | `ardop_admit.besra_storage` |

Each renderer retains complete native bursts and frozen gains. The
`worker_gain`, `witnesses` and `manifest` modules assemble the remaining
evidence; every module accepts `--help` for its inputs. Pass the assembled
manifest to `hfinterop throughput admit --protocol ardop1 --kit KIT --bandwidth HZ
--manifest MANIFEST --out RECEIPT`. Use a fresh output directory for each producer.
Besra admission runs only on an hfmodem commit with a demand review.
