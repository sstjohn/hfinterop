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
| `besra` | [sstjohn/hfmodem](https://github.com/sstjohn/hfmodem) | Linux AArch64, macOS ARM64 |

[pins.json](pins.json) records full commits, archive hashes, source inventories,
and licences. Besra selects the three runtime package trees together from the
pinned public hfmodem snapshot. [capabilities.json](capabilities.json) describes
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
11.0.100 / net11.0 (default `/usr/local/share/dotnet/dotnet`); Linux retains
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

The bus runs at 48 kHz and each native audio interface at 12 kHz. Shared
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
