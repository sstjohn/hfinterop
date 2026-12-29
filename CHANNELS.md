<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Channels and performance sweeps

The common channel carries each station's transmit stream, 48,000 sample/s mono
float64 PCM, to the opposite receiver: control traffic, acknowledgements,
silence, payload and disconnect alike. A and B stay fixed when the caller
changes. This channel fixes reference signal power and varies noise power,
while the separate [kit-specific channel](README.md#limits) fixes noise RMS and
varies signal level. Record the interface and level policy with each
comparison.

## Prerequisites and output budget

Complete the [shared installation instructions](README.md#install), keep that
environment active, and add the selftest dependencies:

```sh
python -m pip install 'hfinterop[test]'
```

Choose a local output directory outside the source and export trees. Every plan
requires `disk_budget_bytes`: before launching, the runner reserves space for
four complete audio streams and bounded metadata, so check the budget before
creating the plan. Commands run at nice 19 with single-threaded numerics, one
cell at a time. Ordinary run and resume commands need prepared implementations
and do not run setup.

## First synthetic run

This example drives synthetic tones rather than a protocol session, so
connection, delivery and retry measurements are unavailable for this fixture.
Copy the installed [smoke specification](sweep-smoke.toml) into your local
directory and check `disk_budget_bytes` in the copy:

```sh
python -c "from importlib.resources import files; from pathlib import Path; Path('/tmp/sweep-smoke.toml').write_bytes(files('hfinterop').joinpath('sweep-smoke.toml').read_bytes())"
```

Then run the simulator selftests, write a validation record (receipt) to a fresh
path, create the plan and run it in a fresh directory:

```sh
hfinterop channel-selftest -q
hfinterop channel-validate --extended --out /tmp/channel-validation.json
hfinterop sweep plan /tmp/sweep-smoke.toml --out /tmp/channel-plan.json
hfinterop sweep run /tmp/channel-plan.json --validation /tmp/channel-validation.json --out /tmp/channel-run
```

The results are in `summary-000000.json` and `rows-000000.csv` under
`/tmp/channel-run`. The run reports `not-applicable` protocol observations and
an incomplete protocol matrix, so it exits nonzero; that does not indicate a
simulator failure. It records channel receipts, directional audio and artifact
hashes for inspection.

## Create a session plan

### Eligible stations

| Protocol | Staged session sweep selectors | Other session selectors |
| --- | --- | --- |
| `vara` | `kestrel`, `opennms`, `speedbird`, `xara`, `xara-streisand`, `xaranext`, `verityrf`, with current setup evidence | Kestrel requires its verified `HFMODEM_TREE` pin |
| `ardop1` | `ardopcf`, `ardopb`, `m0lte`, `besra`, with current setup and fidelity evidence | Native host parser |
| `ardop-burst` | `ardop2-tnc`, `ardop2-tnc-alpha2`, `besra-burst`, with current setup and fidelity evidence | Native host parser |
| `pactor1` | `shrike`, `hf`, `signum`, with current setup evidence | Signum needs Linux ARM64 |
| `pactor2` | `signum` | Shrike's experimental interface is for the signum kit only |
| `pactor3` | `shrike`, `signum` | |
| `pactor4` | `shrike` | |
| Mercury | `mercury`, after its [throughput checks](mercury/README.md) | FreeDATA and Ion HF take throughput workloads only |

These are adapter-interface capabilities. The plan's `surface` field selects
the interface under test. The
[kit guides](docs/KITS.md#kits-and-pins) cover prerequisites and setup.

Pick a protocol and an eligible station ID from the table and complete setup
for each selected implementation; for ARDOP, also run the
[fidelity checks](ardop/README.md#fidelity-checks). Then write a JSON or TOML
specification. This template selects one VARA self-pair. Replace `STATION_ID`
with a prepared station ID and save it as `/tmp/session-spec.toml`:

```toml
schema = "hfinterop.sweep/1"
protocol = "vara"
stations = ["STATION_ID"]
pairs = "all-unordered-plus-self"
callers = ["A"]
bandwidths_hz = [500]
bandwidth_policy = "forced-both"
scenarios = ["smoke-bidi"]
root_seed_hex = "00000000000000000000000020261203"
replicates = 1
realization_group = "local-smoke/1"
disk_budget_bytes = 1000000000
[channel]
models = ["identity/1"]
noise_enabled = false
```

Create the plan, and inspect its cells, duration, dependencies and storage
estimate before running it:

```sh
hfinterop sweep plan /tmp/session-spec.toml --out /tmp/session-plan.json
```

Create a current validation receipt with `channel-validate`, as in the
[first synthetic run](#first-synthetic-run), then run the plan. The output path
must not exist yet:

```sh
hfinterop sweep run /tmp/session-plan.json --validation /tmp/channel-validation.json --out /tmp/session-run
```

The results are in `/tmp/session-run/summary-000000.json` and
`/tmp/session-run/rows-000000.csv`. A validation receipt can be reused only
while its bound channel sources and numerical environment still match.

The plan binds each selected source/build receipt. Missing or stale setup stops
planning with repair instructions; N/A is reserved for explicit capability
exclusions. After setup changes, create a new plan. Optional native-pipe
`station_receipts` map station IDs to relocated receipt paths, and the planner
verifies their bound inputs.

## Resume and compare

If a run stops, resume with the same plan, receipt and output directory:

```sh
hfinterop sweep resume /tmp/channel-plan.json --validation /tmp/channel-validation.json --out /tmp/channel-run
```

Compare runs by declaring each varying condition:

```sh
hfinterop sweep compare /tmp/session-run --axis channel.snr_db --out /tmp/comparison.json
```

Read `compatible`, `mismatches` and unavailable-observation reasons before the
condition groups; [Measurement definitions](#measurement-definitions) explains
each observation.

## Plan fields

`hfinterop.sweep/1` and `/2` accept JSON or TOML; `/2` adds the
[path and clock settings](docs/PROPAGATION.md). Required fields have no default unless
the table specifies one.

| Key | Type | Allowed values or default | Purpose |
| --- | --- | --- | --- |
| `schema` | string | Required: `hfinterop.sweep/1` or `hfinterop.sweep/2` | Specification contract |
| `protocol` | string | Required: `vara`, `ardop1`, `ardop-burst`, `pactor1`, `pactor2`, `pactor3`, `pactor4`, the protocol ID printed by `hfinterop --kit mercury capabilities`, or `bench-fixture` | Protocol or synthetic fixture |
| `stations` | string array | Required: unique [station selectors](#eligible-stations); `tone` for `bench-fixture` | Endpoint inventory |
| `pairs` | string or array of two-string arrays | Required: `all-unordered-plus-self` or explicit selected-station pairs | Pair axis |
| `callers` | string array | Default: `["A", "B"]`; nonempty subset of A/B | Caller axis with fixed endpoint labels |
| `bandwidths_hz` | integer array | Required: VARA/fixture/Mercury 500, 2300, 2750; ARDOP 200, 500, 1000, 2000; ARDOP Burst 500, 1000, 2000, 2400; PACTOR-1/2 500; PACTOR-3/4 2400 | Bandwidth axis |
| `bandwidth_policy` | string | Required: `forced-both`; `max-both` for `ardop-burst` | Configure both endpoints |
| `scenarios` | string array | Required: IDs listed below | Transfer sequence axis |
| `root_seed_hex` | string | Required: 32 lowercase hexadecimal digits | Root random identity |
| `replicates` | integer | Default: 1; allowed 1–10000 | Independent realization count |
| `realization_group` | nonempty string | Required; planner appends the model ID | Pair random realizations across conditions |
| `disk_budget_bytes` | positive integer | Required | Bound retained output |
| `retention` | string | Default: `all-audio`; alternatives `failures-and-controls`, `summaries` | Attempt PCM kept once each result is durable: all, only failed and self-pair cells, or none; `retention/attempt-*.json` names each attempt's deleted and kept files |
| `surface` | string | Default: `adapter-default`; adapter-specific `core-session`, `native-host-parser`, `tcp-host`, `jhost4-sample-seam` or `native-tnc-ipc` | Select an exposed interface |
| `station_receipts` | object, station ID to path string | Default: empty; relocated native-pipe receipts only | Explicit build selection with verified bound inputs |
| `sequential` | table | Default: none; see [Verdict statistics](#verdict-statistics) | Predeclared sequential delivery test |
| `realtime` | table | Default: none; `block_ms`, `paced`, `cpu_kernel`; see [Real-time behaviour](docs/REALTIME.md) | Real-time measurement and paced deadlines |
| `channel.models` | string array | Default: `["awgn/1"]`; [model IDs](#channel-definitions) | Cartesian model axis |
| `channel.snr_db` | number array | Default: `[20]`; range −100 to 200 | Cartesian SNR axis |
| `channel.offset_hz` | number array | Default: `[0]` | Cartesian frequency-offset axis |
| `channel.drift_hz_per_s` | number array | Default: `[0]` | Cartesian drift axis |
| `channel.conditions` | object array | Optional; replaces Cartesian channel fields | Explicit complete conditions; each uses scalar `ChannelSpec` fields, optional `reverse` overrides, optional [`faults`](docs/REALTIME.md#audio-faults) and an optional [`front_end`](docs/FRONT-END.md) |
| `channel.front_end` | table | Default: none; station `A` and/or `B` to a profile ID or a table of `profile`, `key_up_ms`, `turnaround_ms`; see [Rig front ends](docs/FRONT-END.md) | Rig front end applied to every Cartesian condition |
| `channel.noise_enabled` | boolean | Default: true; identity defaults to false | Noise selection; use false for noise-free controls |
| `channel.snr_reference_hz` | integer | Default: 2500; alternative 3000 | Noise reference convention |
| `channel.receive_gain` | number | Default: 1; greater than 0 and at most 1 | Gain applied equally to signal and noise |
| `channel.headroom_profile` | string | Default: `nominal/1`; `fixed-rx-quarter/1` requires gain 0.25; `float-calibration/1` for float fixtures | Explicit policy required for negative noisy SNR |
| `channel.phase0_rad` | number | Default: 0 | Initial oscillator phase |
| `channel.blackouts` | array of integer pairs | Default: empty; ordered disjoint `[start,end]` sample intervals within the horizon | Mask propagated signal |
| `channel.conditions[].close_event` | string | Default: none; only `drop-confirmation`; sweep contacts only, not `bench-fixture` or throughput | Blank the close confirmation toward the closer |
| `channel.impulsive` | object | Default: off; see [impulsive noise](#impulsive-noise-and-interferers) | Middleton Class A receiver noise |
| `channel.interferers` | object array | Default: empty; `cw/1`, `sweep/1` and `keyed-audio/1` objects; keyed audio names its file with `source` | Additive interferers |
| `channel.sir_db` | number array | Optional; requires `channel.interferers` listed without `sir_db` | Cartesian SIR axis, applied to every interferer |
| `channel.directions` | string | Only `same-parameters-independent-randomness` | Directional random independence |
| `channel.oscillator_coupling` | string | Only `opposite-signs` | Default reverse oscillator signs |
| `channel.snr_reference_band_hz` | two-number array | If supplied, must match `[250,2750]` or `[0,3000]` for the selected convention | Check reference interval |
| `deadlines` | object of positive numbers | Optional overrides: `connect_seconds`, `transfer_seconds`, `close_seconds`, `cleanup_seconds`, `wall_seconds` | Freeze sample/wall budgets |
| `native_controls` | object | Defaults: `registered=true`, `compression="OFF"`, `busy_policy="native-default"`, `host_chunk_bytes=256`; for `ardop-burst` also `call`, `ARQCALL` (default) or `BURSTCALL` | Native control configuration |

Supported scenario IDs and default sample-clock deadlines:

| Scenario ID | Payload lengths, bytes | Directions | Connect / transfer / close, seconds | Idle, seconds |
| --- | --- | --- | --- | --- |
| `smoke-bidi` | 257 | Both | 30 / 60 / 20 | 0 |
| `baseline-bidi` | 1024, 257 | Both | 120 / 300 / 60 | 5 |
| `bulk-a` | 65536 | A→B | 120 / 7200 / 60 | 0 |
| `bulk-b` | 65536 | B→A | 120 / 7200 / 60 | 0 |
| `bulk-30k-a` | 30000 | A→B | 120 / 1800 / 60 | 0 |
| `bulk-10k` | 10000 | Both | 120 / 1800 / 60 | 0 |
| `sizes-and-turns` | 1, 255, 256, 257, 1024, 4096 | Both | 120 / 300 / 60 | 0 |
| `loss-recovery` | 1024 | Both | 120 / 300 / 60 | 0 |
| `pactor-acked-close` | 2048 | Both | 60 / 300 / 180 | 0; PACTOR only |
| `p1-late-idle-close` | 257 | Both | 60 / 180 / 180 | 12.5; `pactor1` only |

Cleanup defaults to 10 seconds; the wall watchdog defaults to 3600 seconds.
Transfer deadlines apply per direction and payload length.
`native_controls.compression` permits `OFF`, `TEXT` or `FILES`.
`registered` must be boolean; `host_chunk_bytes` must be a positive integer.
`busy_policy` accepts only `native-default`.
The channel schema, rate, block size, level policy and first-path delay are fixed by [Channel definitions](#channel-definitions).
The planner derives random identity fields, signal band and horizon from the sweep.
See [Levels, noise and oscillators](#levels-noise-and-oscillators) for gain and oscillator constraints.

Arrays for models, SNR, offset, drift, stations/pairs, callers, bandwidths,
scenarios and replicates are Cartesian axes. `channel.conditions` instead
supplies a list of complete conditions, used as written rather than combined.
The planner rejects unknown fields, duplicate axes and nonfinite values, and it
expands defaults before counting conditions, so conditions that become identical
are rejected too. Integer and floating-point spellings of the same SNR identify
one condition. Use `noise_enabled=false` for noise-free conditions. All station
interfaces use the same measurement schema.

The expansion freezes source/build receipts, selected interfaces, native
controls, payload generator/hashes, filters, initialization, sample/wall
deadlines and horizon. Prepared native-pipe receipts can be explicitly selected
through `station_receipts`; relocated receipts still require matching build
inputs, source inventory, toolchain and artifact hashes. Unsupported
capabilities remain explicit rows with reasons. There is no setup, fallback or
silent substitution. The required bandwidth policy is `forced-both`, or `max-both`
for `ardop-burst`, because the ARDOP 2 TNC uses Burst only under a MAX limit. Negotiation
and forced-mode extensions require corresponding adapter capabilities.

The built-in scenario definitions cover a short bidirectional smoke exchange,
baseline bidirectional exchanges, directional bulk, sizes/turns and bounded
loss recovery. Scenario overrides may change the declared deadlines, never
extend a running attempt. Host chunk length is separate from transfer length.
The payload includes all byte values and a deterministic high-entropy suffix;
opposite directions have different contents.

Plan output reports the cell count, maximum simulated duration, estimated
storage and dependencies before workers start. Development uses one replicate
and at most 24 selected smoke cells. Full expansion and execution require
explicit `--full` flags. Identity and filtered controls sort before AWGN, fading
and oscillator conditions. No optional stopping or favorable-outcome retry
policy is provided.

## Attempts and retention

Each attempt has a new directory. The expanded plan, attempt receipts, event
journal, retained audio hashes and cell selections are immutable; the run index
is append-only. Resume selects the first valid protocol observation in attempt
order, including terminal failure or an administrative deadline. Infrastructure
interruptions may retry the original realization. Cleanup failures remain
separate and block complete-matrix status without reopening a valid outcome.
No attempt becomes an additional independent replicate. Integrity failures in
any session stage, including close and post-close, remain terminal failures and
block complete-matrix status even if earlier transfers completed.

A disk budget is mandatory. Before launch, the serial runner reserves logical
budget and checks free space for four full-length float streams plus bounded
metadata/cleanup. It stops launching when the reservation does not fit. Audio
is recorded provisionally and all failed-attempt evidence is retained. Retained
evidence is never overwritten or deleted to make space, and both retention
policies currently keep all audio streams.

Cleanup counts include every attempt. Failed or unknown cleanup blocks
completeness, even after a later valid observation. Before reading status
fields, resume, export and compare verify every finalized result and
cleanup-history digest, the result binding, and every retained artifact's
inventory, size and SHA-256. If verification fails, restore the complete
original bundle. Resume refuses a still-live recorded worker group; it never
signals a stored PID that could have been reused. SIGTERM records cancellation after
bounded worker cleanup. Linux workers also receive a parent-death signal.
Exports contain every planned cell, including interrupted and not-run cells.

## Measurement definitions

Clipping invalidates a linear-channel observation, and its evidence is kept.

| Observation | Meaning |
| --- | --- |
| Connection | Both endpoints confirm expected calls and bandwidth. Latency ends at the later confirmation. |
| Delivery | Exact nonempty bytes in order, without extras or duplicates, per direction and exchange. |
| Transfer time | Transfer time starts when the sender offers the first byte. It ends when the receiver delivers the last expected byte. The interval includes time before the implementation accepts the offered bytes. Incomplete transfers have a null latency and a reason. |
| Goodput | Unique correct bits divided by transfer sample time, completion-conditioned; also useful bits over the fixed cell budget. Aggregate rates use sums of bits and time. |
| Retries | Separate connect, data, partial-frame and gearshift counters. Unavailable counters are null with a reason. |
| Terminal event | Unexpected disconnect, protocol abort, ARQ timeout or integrity defect. These are competing events for delivery. |
| Administrative deadline | A budget failure and right-censored unfinished latency. Infrastructure interruptions are missing observations. |
| Delivery diagnosis | Each transfer's `delivery_diagnosis`, read from the delivered bytes alone: `complete`; `corrupted` with the first differing offset; `misdelivered` with the endpoint and offset where bytes reached the wrong side; or a correct prefix that is `truncated-then-closed` or, with the session still open, `incomplete-open`. A prefix carries its length, last delivery sample, `quiet_seconds_at_end` and `longest_earlier_gap_seconds`; no stall is inferred, since ARQ turns leave long healthy gaps. Null after a bench fault or clipping. Winlink calls diagnose each direction's link bytes against the peer's B2F stream. Summaries count categories, with `complete-at-other-level` for PACTOR deliveries off the requested level; verdicts never read them. |
| Infrastructure | Preflight mismatch, crash, watchdog, invalid channel, cancellation, storage or cleanup; separate from protocol outcomes. |

Summaries retain requested, started, valid, failed, censored, unsupported and
not-run counts. Connection probability uses valid attempted observations and
Wilson 95% intervals. Delivery cumulative incidence uses competing events;
terminal failures are not censored. Successful latency quantiles carry their
success denominator, and unobserved medians remain null. Direction, caller,
self-control and source identity remain available in JSON and flat CSV.
Comparison code must declare axes and match every non-axis condition, including
interfaces, levels, calibration, SNR reference, receive gain, filters, native
controls, deadlines and observation coverage. A single success never defines
a sensitivity threshold. Files stay in the chosen local output directory.
`compare` reports mismatches and unavailable calibration uniformly, produces
condition groups only when compatible, and retains paired-seed differences.
Duplicate realization/condition observations are rejected, so a diagnostic
rerun cannot increase an independent-sample denominator.

Close-stage terminal failures remain failures after completed byte transfers.
Comparisons must preserve interface compatibility, even when the interface is
listed as an axis.

## Verdict statistics

Each sweep summary has a `statistics` section beside its counts. Nothing in it
changes a count, a status or `complete_matrix`. A delivery trial is a valid
attempted observation, and it succeeds on exercised, in-order delivery at the
requested level with no integrity failure. Invalid and unrun cells count as
missing.

Cells that differ only in SNR and replicate form a ladder. For each ladder with
two or more SNRs, a logistic curve in SNR (dB) gives the SNR at 50% and 90%
delivery, each with a 95% profile-likelihood interval. `interval_shape` says
what that set is. `bounded` gives both ends in `interval_db`. Without enough
evidence that delivery rises with SNR (`slope_likelihood_ratio` at or below the
cutoff), no finite interval exists: `unbounded` means every SNR is plausible,
and `disjoint` means every SNR except those in `excluded_db`. A replicate shares
its channel realization across the ladder, so the cutoff is scaled by the
design effect, seed-cluster sandwich variance over model variance; it only
widens the interval. With few replicates the design effect is
itself imprecise. With one replicate it cannot be estimated: `design_effect` is
null, `design_effect_reason` says so, and the interval treats trials as
independent. When no finite curve fits, the result is a bound:

| Status | Meaning |
| --- | --- |
| `fitted` | Estimates and intervals; `extrapolated` marks an estimate outside the SNRs run. |
| `all-delivered`, `none-delivered` | `bracket_db` gives the lowest or highest SNR run. |
| `separated` | Delivery goes from none to all; `bracket_db` gives the SNRs that bound the step. |
| `not-increasing`, `single-level` | No threshold. |

A sweep may declare a sequential test of delivery:

```toml
replicates = 55

[sequential]
outcome = "delivery"
fails_at = 0.7
conforms_at = 0.9
alpha = 0.05
beta = 0.1
```

This is Wald's sequential probability ratio test of a delivery probability at
most `fails_at` against at least `conforms_at`; probabilities between the two
are the indifference region. `alpha` bounds a `conforms` verdict at `fails_at`
and `beta` a `does-not-conform` verdict at `conforms_at`. Planning turns the
declaration into integer success counts for each trial, truncated at
`replicates`, with the exact probability of each verdict and the expected number
of trials at both probabilities. It refuses a declaration whose exact error
rates exceed `alpha` or `beta`, or whose probability of `conforms` at
`conforms_at` falls below 1 − `beta` because truncation turns the rest into
`inconclusive`; the refusal names the replicates needed. The example needs 55,
and expects about 16 trials at `fails_at` and 22 at `conforms_at`. The declaration is
part of the plan hash, so it is fixed before any trial runs. Each stream of
cells that differ only in replicate is read in replicate order and ends
`conforms`, `does-not-conform` or `inconclusive`: no boundary was crossed, or a
replicate has no valid observation. Every planned replicate still runs, and
trials after a decision do not change it. Each verdict holds at `alpha` and
`beta` for its own stream; it is not adjusted for the other streams.

With a declared test, each stream also gets an exact one-sided binomial p-value
for a delivery probability at most `fails_at`, over all of its valid trials.
Holm (family-wise) and Benjamini-Hochberg (false discovery) adjust those
p-values across the run's streams at `alpha`.

## Bit error rate

A PHY kit's `ber` command sends a known pattern as synchronous user data, one
transmission per trial, and counts bit errors at the receiver. The patterns are
the ITU-T O.150 polynomials x⁹+x⁵+1 (`pn9`), x¹⁵+x¹⁴+1 (`pn15`, the default) and
x²³+x¹⁸+1 (`pn23`): stages n and k feed back, `b[t] = b[t−k] ⊕ b[t−n]`, and the
register starts all ones. As in O.150, the `pn15` and `pn23` outputs are
inverted and the `pn9` output is not, so O.150 test sets can generate or check
the same streams. Bits go on air in pattern order, the least significant bit of
each byte first.

In sync, each heard bit is compared with the sent bit it aligns to. Sync is
lost when 64 consecutive bits hold 16 errors, and regained where n+24 heard
bits match the pattern exactly, at the alignment nearest the old one. The bits
between are explained by one slip at the point that needs fewest bit errors.
A sent bit takes the value of its first delivery, so a replayed stretch adds
inserted bits and never errors. Slips are measured to the nearest alignment, so
one longer than half the pattern period is ambiguous; `pn9` is refused for
messages longer than 255 bits. Fill a receiver delivers in place of a dropout,
at the same alignment, is compared bit by bit and gets about 50% credit. Junk
before the pattern counts as inserted bits.

| Count | Meaning |
| --- | --- |
| `bits` | Pattern bits sent. |
| `flipped` | First delivered with the wrong value. |
| `lost` | Never delivered: skipped by a forward slip or missing at the end. |
| `unsynced` | Never delivered: sent after a loss of sync that did not recover. |
| `errors` | `flipped` + `lost` + `unsynced`; at most `bits`. |
| `inserted` | Heard bits a backward slip or leading junk added; not errors. |
| `extra` | Heard bits past the end of the pattern; not errors. |
| `sync_losses`, `slips` | Losses of sync, and those regained at a new alignment. |

A trial whose receiver never matches n+24 pattern bits anywhere, a missed
preamble included, is `not-acquired` and is counted apart from the BER. A trial whose modem process or harness fails is
a `trial-error`, a missing observation.

Each pair of stations runs every trial, self-pairs included, on the same seeds;
each trial is a fresh channel realization. Each pair reports its BER over its
acquired trials with an exact Clopper-Pearson interval (`exact`), which treats
bit errors as independent. Errors cluster in fades and decoder bursts, so
`clustered` repeats the bounds on the Korn-Graubard effective sample size: bits
divided by the design effect, the between-trial variance of the BER over its
binomial variance and never below one, then multiplied by (z/t)², the normal
over the Student t quantile on m−1 degrees of freedom for m trials, two-sided
for the interval and one-sided for the bounds. With no errors, or one trial,
the design effect is unknown and taken as one, with no variance estimate to
correct; the interleaver and fade floors below cover that case.

`--requirement` names a row of a written requirement table, which fixes the
mode, channel and SNR, and declares the test before any trial runs: the
required BER p, a confidence c (0.95 by default) and an allowed error count a
(0 by default). The test needs the fewest bits n for which a errors put the
exact one-sided upper bound at c at or below p, times a declared burst length
`--burst-bits` (1 by default): errors that arrive in bursts of L bits need L
times the bits for the same confidence.

Bits within one interleaver span or one fade are not independent, so the test
also needs `--minimum-units` (100 by default) of each independent unit the mode
and channel have: interleaver spans, trials times the whole spans in each
trial, and fade periods, the two-sigma fading bandwidth times the seconds of
data. A mode without an interleaver or a channel without fading has no such
unit. The plan records n, the units and their floor, and by default runs enough
bits for both.

A pair `meets` when its clustered upper bound is at or below p, and
`does-not-meet` when its clustered lower bound is above p. It is `inconclusive`
when the bounds straddle p, a trial is missing or not acquired, or the run has
fewer than n bits or fewer units than the floor; both verdicts need the same
bits and units. A run without a requirement, a row whose transcription is
marked uncertain, and a row without a bench channel get no verdict.

| Required BER | a = 0 | a = 1 | a = 5 |
| --- | --- | --- | --- |
| 1.0E-5 | 299,572 bits | 474,385 bits | 1,051,301 bits |
| 1.0E-3 | 2,995 bits | 4,742 bits | 10,511 bits |

These are the bits n at c = 0.95 and L = 1. The design's `meets_at` gives the
chance of `meets` when the true BER is p, 0.3p and 0.1p; at a = 0 a modem at
0.1p meets 74% of the time; allowing errors raises that chance and n.

### Serial-tone requirements

MIL-STD-188-110C w/Change 1, 5.3.2.5 Performance requirements, Table XVI
(Serial (single-tone) mode minimum performance) gives the coded BER the serial
tone mode must reach at fixed frequency and the maximum interleaving period.
`hfinterop --kit willt125 requirements` prints the rows with their bench
channels, the bits n and the bits a default run sends. With ten trials and a
100-unit floor, the long interleaver's 4.8 s spans set the run: 1,152,000 bits
at 2400 bit/s, 576,000 at 1200 and n, 299,572, at 600. The 4800 bit/s mode has
no interleaver, and its fixed-path row needs n, 2,995.

| Row | User bit/s | Channel | SNR, 3 kHz | Coded BER | Bench model |
| --- | --- | --- | --- | --- | --- |
| `4800-fixed` | 4800 | 1 fixed path | 17 dB | 1.0E-3 | `awgn/1` |
| `4800-2ms-0.5hz` | 4800 | 2 fading, 2 ms, 0.5 Hz | 27 dB | 1.0E-3 | `watterson-2ms-0.5hz/1` |
| `2400-fixed` | 2400 | 1 fixed path | 10 dB | 1.0E-5 | `awgn/1` |
| `2400-2ms-1hz` | 2400 | 2 fading, 2 ms, 1 Hz | 18 dB | 1.0E-5 | `watterson-poor-midlat/1` |
| `2400-2ms-5hz` | 2400 | 2 fading, 2 ms, 5 Hz | 30 dB | 1.0E-3 | `watterson-2ms-5hz/1` |
| `2400-5ms-1hz` | 2400 | 2 fading, 5 ms, 1 Hz | 30 dB | 1.0E-5 | `watterson-5ms-1hz/1` |
| `1200-2ms-1hz` | 1200 | 2 fading, 2 ms, 1 Hz | 11 dB | 1.0E-5 | `watterson-poor-midlat/1` |
| `600-2ms-1hz` | 600 | 2 fading, 2 ms, 1 Hz | 7 dB | 1.0E-5 | `watterson-poor-midlat/1` |
| `300-5ms-5hz` | 300 | 2 fading, 5 ms, 5 Hz | 7 dB | 1.0E-5 | `watterson-5ms-5hz/1` |
| `150-5ms-5hz` | 150 | 2 fading, 5 ms, 5 Hz | 5 dB | 1.0E-5 | `watterson-5ms-5hz/1` |
| `75-5ms-5hz` | 75 | 2 fading, 5 ms, 5 Hz | 2 dB | 1.0E-5 | `watterson-5ms-5hz/1` |

The standard's fading paths are two independent, equal average power Rayleigh
paths with Gaussian Doppler spectra of standard deviation half the two-sigma
fading bandwidth (Appendix E), as in the bench's Watterson presets. Where they
differ:

- Runs use SNR3000 for the table's 3 kHz measurement. The signal reference is
  the fixed transmit RMS, which each kit sets over the whole transmission,
  preamble included; Appendix E references the average input power.
- A fixed path is `awgn/1`, which keeps the bench's analytic conversion filter
  (60–3,150 Hz validated band); Appendix E disables radio filters.
- The allowances of 1 dB for a modem embedded in a radio and 2 dB for frequency
  hopping do not apply: kits connect at audio on a fixed frequency.
- The table marks fading bandwidth with a note 1 whose text the change notice
  does not carry; the two-sigma definition is that of 5.3.2.5 and Appendix E.

## Channel definitions

All IDs are immutable within `hfinterop.channel/1`:

| Model | Excess delays | Mean tap powers | Doppler spread, 2σ | Source |
| --- | --- | --- | --- | --- |
| `identity/1` | 0 | 1 | none | |
| `awgn/1` | 0 | 1 | none | |
| `watterson-good/1` | 0, 0.5 ms | 0.5, 0.5 | 0.1 Hz | F.1487 Annex 3 §3.1, mid-latitude quiet |
| `watterson-moderate/1` | 0, 1 ms | 0.5, 0.5 | 0.5 Hz | F.1487 Annex 3 §3.2, mid-latitude moderate; also §4.1, high-latitude quiet |
| `watterson-poor-midlat/1` | 0, 2 ms | 0.5, 0.5 | 1 Hz | F.1487 Annex 3 §3.3, mid-latitude disturbed |
| `watterson-poor-f520/1` | 0, 2 ms | 0.5, 0.5 | 1.5 Hz | F.1487 Annex 3 §2.2, low-latitude moderate |
| `watterson-flutter/1` | 0, 0.5 ms | 0.5, 0.5 | 10 Hz | PathSim reference guide §4.1.11 |
| `watterson-lowlat-quiet/1` | 0, 0.5 ms | 0.5, 0.5 | 0.5 Hz | F.1487 Annex 3 §2.1, low-latitude quiet |
| `watterson-lowlat-disturbed/1` | 0, 6 ms | 0.5, 0.5 | 10 Hz | F.1487 Annex 3 §2.3, low-latitude disturbed |
| `watterson-midlat-nvis/1` | 0, 7 ms | 0.5, 0.5 | 1 Hz | F.1487 Annex 3 §3.4, mid-latitude disturbed near vertical incidence |
| `watterson-highlat-moderate/1` | 0, 3 ms | 0.5, 0.5 | 10 Hz | F.1487 Annex 3 §4.2, high-latitude moderate |
| `watterson-highlat-disturbed/1` | 0, 7 ms | 0.5, 0.5 | 30 Hz | F.1487 Annex 3 §4.3, high-latitude disturbed |
| `watterson-2ms-0.5hz/1` | 0, 2 ms | 0.5, 0.5 | 0.5 Hz | MIL-STD-188-110C w/Change 1 5.3.2.5, Table XVI |
| `watterson-2ms-5hz/1` | 0, 2 ms | 0.5, 0.5 | 5 Hz | MIL-STD-188-110C w/Change 1 5.3.2.5, Table XVI |
| `watterson-5ms-1hz/1` | 0, 5 ms | 0.5, 0.5 | 1 Hz | MIL-STD-188-110C w/Change 1 5.3.2.5, Table XVI |
| `watterson-5ms-5hz/1` | 0, 5 ms | 0.5, 0.5 | 5 Hz | MIL-STD-188-110C w/Change 1 5.3.2.5, Table XVI |

The Watterson model family is `watterson/1`; select one of the named presets
above. Custom tap definitions, correlated directions, magneto-ionic
splitting and specular components are outside this contract. There is no bare
`poor` alias. The Gaussian spectra and 2σ convention follow
[ITU-R F.1487 Annex 1](https://www.itu.int/dms_pubrec/itu-r/rec/f/R-REC-F.1487-0-200005-I!!PDF-E.pdf),
and Annex 3 gives each latitude's quiet, moderate and disturbed tuples. The
near-vertical-incidence preset has no ground wave. Flutter uses the tuple in the
[PathSim reference guide §4.1.11](https://www.moetronix.com/ae4jy/files/pathsimtech100.pdf).
Table XVI's fading rows are two equal paths with the stated multipath and
two-sigma fading bandwidth; see [Serial-tone requirements](#serial-tone-requirements).
The [original model paper](https://doi.org/10.1109/TCOM.1970.1090438) and
[cocoaPath technical description](https://www.w7ay.net/site/Applications/cocoaPath/Contents/technical.html)
provide additional model and implementation context. Reference documents are
linked, not bundled.

For analytic input z(t), the propagated signal is
`Re{exp(jφ(t)) Σ sqrt(p_i) g_i(t) z(t−τ_i)}`. Each independent circular complex
Gaussian tap has zero mean and ensemble power one. Its Doppler PSD is Gaussian
with σ = spread/2 and normalized autocorrelation
`exp(−2π²σ²Δt²)`. Tap powers sum to one in the ensemble; neither a finite trace
nor an instantaneous fade is normalized. These stationary profiles do not
predict geographic or seasonal propagation occurrence.

Identity retains the literal 2,400-sample cable. For the separate filtered
control select `awgn/1` with `noise_enabled=false`. Impaired paths use a complex
3,585-tap linear-phase Kaiser FIR, positive-frequency analytic conversion,
path delays/gains, oscillator translation, real reconstruction and additive
receiver noise. The validated signal band is 60–3,150 Hz; transitions extend
to −60 Hz and 3,510 Hz. Passband ripple must be ≤0.1 dB and image/stop rejection
≥60 dB. Receipts record the coefficient-generation formula, coefficient hash,
response integrals, equivalent noise bandwidth and latency. Group delay is
1,792 samples, canonical partition latency 120, and padding 488. The legacy fixed-block duplex schedule consumes 480 of those padding samples.
The staged sweep processes event-split intervals with the full padding; both
schedules preserve the same first-path delay. Multipath excess delay is additional. Native adapter delays are separate.

## Levels, noise and oscillators

`fixed-tx-rms-012/1` uses nominal active RMS 0.12, or −18.42 dBFS for full-scale
one. Existing adapter level behavior remains separately identified; measured
TX levels are required for level-matched comparisons. There is no normalization
after fading or per processing block. Noise continues through silence.

SNR2500 references noise over positive frequencies 250–2,750 Hz, independent of
selected modem bandwidth. The reference signal power is `0.12²`, not a finite
fade or a time average including silence. With reference-band filter integral
I, prefilter real-noise variance is `0.12² × 10^(−SNR/10) × Fs/(2I)`.
SNR3000 uses 0–3,000 Hz and its own measured filter integral. Conversion is
`−10 log10(I3000/I2500)`; in a flat band this is −0.7918 dB. Changing the
reference convention and converting the SNR does not change the physical noise.
Occupied-band SNR and Eb/N0 require additional definitions.

The nominal grid is 0–30 dB in 5 dB steps. Negative SNR needs an explicit
headroom profile. `fixed-rx-quarter/1` requires receive gain 0.25 for the whole
comparison set, including controls; `float-calibration/1` is for float
simulator fixtures. The receive gain applies equally to signal and noise and
must be selected before the channel realization is generated. Actual clipping
invalidates a linear-channel observation and retains its evidence. Recordings contain unclipped f64le PCM;
TX, signal, noise, output and RX bus statistics remain separate.

Offset/drift phase is `φ0 + 2π(f0 t + 0.5 d t²)` at absolute receive sample
time. Defaults pair `(f0,d)` on A→B with `(−f0,−d)` on B→A. No resampling,
packet-boundary restart, clamp or oscillator phase reset is used. The declared
signal band plus the entire drift horizon must stay in the validated band.
An explicit `reverse` condition selects a separate directional profile.
`blackouts=[[start_sample,end_sample], ...]` masks propagated signal before
noise; fading, oscillator and receiver noise continue. Recovery coverage needs
nonzero propagated traffic during the mask while bytes are outstanding, followed
by exact delivery. A mask with no such overlap is `unexercised`; it cannot count as delivery or
recovery success and blocks complete-matrix status.

Each blackout records signal overlap, bytes pending at restoration and completion
after restoration. Delivery before restoration leaves recovery unexercised.

A mask over the close goes to `lost_close`. A close keying is masked when a
blackout covers its whole main path (TX span plus the channel delay: 2400
samples, the path delay and, between station clocks, the TX resampler's 66) and
heard when none touches it; partly masked leaves the close `unidentified`.

`close_event = "drop-confirmation"` aims the mask. Once the closer's first
keying after the close command goes PTT off, the bench zeroes the peer's next
keying, PTT on to PTT off, where it enters the channel toward the closer, so no
path or echo of it arrives. Keyings are the stations' nonzero TX samples, seen
as they leave, so every staged sweep protocol supports it in either call
direction; the stations' TX recordings stay unchanged. The cell records
`close_event` (armed sample, blanked span on the TX and bus timelines) and the
channel receipt toward the closer `source_blank`. It
counts as exercised only when `lost_close` finds that keying a lost
confirmation; a peer that keys again unprompted after the blank leaves the close
`unidentified`.
PACTOR peers reply to every packet, so there the result is `reply-after-close-lost`:
the bench cannot tell a routine acknowledgement from the close confirmation.
Clipping invalidates the observation; see [Measurement definitions](#measurement-definitions).

## Impulsive noise and interferers

Both are off by default. Off, they are absent from plans, receipts and
checkpoints, and the channel emits the same samples as without them.

`impulsive = {model = "middleton-class-a/1", A, gamma, emission_ms}` replaces
the receiver noise with
[Middleton Class A](https://doi.org/10.1109/TEMC.1977.303527) noise. Emissions
arrive as a Poisson process at A/T per second and each lasts T =
`emission_ms`, so the number m overlapping a sample is Poisson(A). Given m, a
sample is Gaussian with variance `σ² (m/A + Γ)/(1 + Γ)`, where σ² is the AWGN
variance at `snr_db` and Γ = `gamma` is the Gaussian-to-impulsive power ratio.
Mean noise power therefore equals the AWGN power at the same `snr_db`; Γ splits
it between the steady and impulsive parts. Emissions gate a second band-limited
field after the receiver filter, which keeps the Class A law exact per sample.
Their hard edges spread impulsive power beyond the receiver filter: about 5% of
it lies above the 3,510 Hz stopband edge at T = 1 ms, 0.5% at 10 ms and 0.05%
at 100 ms, where ungated noise has none, and SNR2500 measured on the output
reads up to about 0.2 dB high. Modems read the whole 48 kHz
stream, so a receiver without its own band filter sees that out-of-band power.
Bounds: A 0.001–10, Γ 0.0001–100, T 1–1,000 ms; `noise_enabled` must be true.
With small A, emissions run at 1/√A times the noise RMS and clip readily;
receipts count clipping.

`interferers` is a list of additive sources, each passed through the receiver
filter, unfaded, with its own random starting phase:

| Kind | Fields | Signal |
| --- | --- | --- |
| `cw/1` | `sir_db`, `offset_hz` | Carrier `offset_hz` from the signal-band centre |
| `sweep/1` | `sir_db`, `offset_hz`, `span_hz`, `period_s` | Carrier from `offset_hz` to `offset_hz + span_hz` and back each period |
| `keyed-audio/1` | `sir_db`, `offset_hz`, `period_s`, `duty`, `source_sha256` | Caller PCM translated by `offset_hz`, keyed on for `duty` of each period |

SIR is separate from SNR. It compares an interferer's total power after the
receiver filter and before receive gain, while keyed, with the nominal signal
power `0.12²`. Interferers are unfaded while the signal fades, so SIR refers to
the mean signal power. Interference-to-noise in
the 2,500 Hz reference band is SNR − SIR for an interferer inside that band.
Carriers are scaled before the filter and stay within 60–3,150 Hz, so its
0.1 dB passband ripple is the only difference. Keyed audio's power is taken
over the source's active samples: the source is cut into 480-sample frames
from its first sample, a final partial frame included, and a frame is active
when its mean power is within 20 dB of the strongest frame's. The translated
loop is filtered and scaled so its mean power over active samples meets the
SIR, so a source's silences stay silent and its transmissions sit at `sir_db`.
A source under 1% active, or keeping under 1% of its power in the passband at
its offset, is refused. Receipts record the kept fraction, the active fraction,
the 20 dB threshold and the frame length. Playback starts at a seeded active
sample of the loop, loops, and resumes where the previous keying stopped.
Negative SIR needs an explicit headroom profile.
`Channel(spec, sources)` or `Duplex(..., sources=...)` takes 48 kHz mono
PCM arrays and matches each by `source_sha256(pcm)`, the SHA-256 of its
little-endian float64 bytes. Receipts record each interferer's power, phase,
key and keyed-audio start sample, and an `interference` level record.

A sweep names keyed audio by file: `source` is a path to 48 kHz mono
little-endian float64 PCM, the format of a run's `tx-a.f64le` and `tx-b.f64le`
captures, so the file's SHA-256 is its `source_sha256`. A relative path
resolves against the specification file's directory, and `~` expands to the
home directory. An optional `source_sha256` pins the file. The plan replaces
`source` with the hash in the channel and lists each file's absolute path,
hash, active fraction, threshold and frame length under `resolved.sources`.
Each cell reads the file again when it runs; if the file has changed or gone,
that cell records `preflight-mismatch`.

## Multi-station channels

`Network(stations, paths)` puts stations A, B, C... on one channel. `paths`
maps each ordered pair `(i, j)` to a channel/1 spec for i's signal at j, or to
None where j cannot hear i. Each path is keyed by its direction `i->j`, so its
fading, oscillator and noise fields are independent of every other path's, and
a path keeps its samples whatever the other stations send. A station hears the
sum of its paths plus one receiver noise. That noise, with any impulsive noise
and interferers, belongs to its noise path: the one `noise={j: i}` names, else
its strongest path (highest `snr_db`, the earliest transmitter on a tie). Its
other paths are signal only, scaled by their `snr_db` less the noise path's.
Each path's SNR is then its `snr_db` in the reference band above; with the
strongest path carrying the noise, no path arrives above the reference level. Every
path into a station must declare the same noise convention, receive gain,
headroom, impulsive noise and interferers. A station that hears nobody is
refused. Two stations on a network give the samples of a staged `Duplex` with
the same two specs. Sweeps and pairs use `Duplex`.

A path's transmissions count as heard at its receiver where its signal is
within 30 dB of a 0.12 RMS transmitter's level through it, under the `Keyed`
rule. Receipts carry the path matrix (`topology`, transmitter then receiver,
`"none"` where the pair cannot hear each other), each path's gain, which path
carries the receiver noise, heard spans and channel receipt, and clipping
counted on what each station hears.

`hfinterop multi-station` runs live stations on a network:

```sh
hfinterop multi-station plan four.toml --out /tmp/four
hfinterop multi-station run /tmp/four
```

```toml
seconds = 120
[channel]
snr_db = 20
[stations]
A = "ardop1:ardopcf"
B = "ardop1:ardopcf"
C = "ardop1:ardopcf"
D = "ardop1:ardopcf"
[[sessions]]
caller = "A"
called = "B"
at_s = 2
bytes = 512
[[sessions]]
caller = "C"
called = "D"
at_s = 3
bytes = 512
[paths]
"C->A" = "none"
"A->C" = "none"
"C->B" = {snr_db = 10}
```

Stations are A to J, each `PROTOCOL:KIT` on the staged sample clock with an
adapter that takes station calls; station k is `NkCALL`. Each station calls or
answers in one session, and both ends share protocol and bandwidth. A session's
caller is told to connect at `at_s`, sends `bytes` once both ends report the
link, and disconnects once they arrive. `[channel]` sets every path (default
`awgn/1`, 20 dB, receive gain 0.25, `fixed-rx-quarter/1`); a path from a later
station to an earlier one negates its offset, drift and phase, as a `Duplex`
reverse direction does. `[paths]` changes or removes single paths.
`front_end` takes a profile per station as in sweeps. `seed` or `--seed`
fixes the root seed, else one is drawn and recorded. The plan
(`hfinterop.multi-station-plan/1`) records every station's descriptor and
call, the sessions, the path matrix, the topology and the SHA-256 of
`multi_station.py`; `run` refuses a plan edited or written by different code.
The run ends at `seconds`, or 2 s after every session has closed.

`RUN/result.json` (`hfinterop.multi-station/1`) holds, per station, its
keyings under the `Keyed` rule, bytes received and link times; per session,
its outcome (`delivered`, `corrupt`, `partial`, `link-lost`, `no-link`,
`not-called`) and times; per receiver, each transmitter's heard spans and the
seconds every pair of transmitters overlapped there (`collisions_s`); the
path receipts; and SHA-256 of every station's TX and RX audio. `summary.txt`
prints the path matrix by SNR. The run's `outcome` is `ok`, `station-fault`,
`adapter-error`, `ipc-watchdog` (an endpoint stopped answering),
`host-suspended` (a watchdog fired across a host suspension) or
`wall-limit` (`wall_s` ran out). Exit 0 means `ok`, 1 any other outcome, 2 a
usage or plan error, including a malformed declaration or a run directory left
by a run that did not finish.

## Monitor conformance

`hfinterop monitor` plays finished sweep contacts to a receive-only third
station M and scores what each monitor reads there:

```sh
hfinterop monitor plan monitor.toml --out /tmp/mon
hfinterop monitor run /tmp/mon
```

```toml
attempts = ["sweep/attempts/0001"]
monitors = ["stub"]
models = ["awgn/1", "watterson-moderate/1"]
snr_db = [-5, 0, 5, 10, 15, 20, 25, 30, [20, 5]]
replicates = 3
joins = ["whole", "data"]
```

An attempt needs its retained `tx-a.f64le` and `tx-b.f64le`; one without them,
or on an `hfinterop.channel/2` channel, is not applicable. A network carries A
and B to M over paths `A->M` and `B->M` (realization group `monitor/1`, the
attempt's root seed, receive gain 0.25); an SNR is both paths' or
`[A->M, B->M]`. M's recording is written as 48 kHz 16-bit WAV from the start
(`whole`) or from the first keying after the link opened (`data`), and every
monitor gets the same file.

Truth is the bench's own record: keyings from the TX audio under the `Keyed`
rule, delayed by each path; frame types only where a bench-owned ARDOP bridge
reports each frame (ardopcf, ardopb, m0lte); each direction's offered payload;
the link opening, the bench's DISCONNECT and the calls; and, for ARDOP 1, the
session ID computed from both calls, FF on ConReq, Ping, PingAck and IDFrame,
scored only on frames of known type. A monitor reports JSON rows `{t_s, end_s,
kind, frame_type, sender, session, integrity, payload}`, all but `t_s`
optional; a malformed row, or one more than 1 s past the end of the recording,
makes the monitor's run a `monitor-error`. A row matches a keying when `t_s` lies in `[start-0.25 s, end)`;
extra rows on a keying are duplicates, rows on none are false frames. Scores
per monitor, condition, replicate and join: frames found and found intact, by
sender and by type; sender, frame type and session correct, wrong or not
given; duplicates and false frames per hour; time error; the share of each
direction's payload located (rows of 4 bytes or more that passed their check,
searched in the transfers offered before the keying; bytes that fit more than
one transfer not yet located are counted as `ambiguous`); opening and close
recognized; and turns with both keyings found, and with both senders named. Keyings ending before a join leave the denominator; keyings a join
cuts are counted apart.

`RUN/result.json` (`hfinterop.monitor/1`) records each attempt's SHA-256 and
truth summary, every cell's network receipt and WAV SHA-256, and per monitor
its program SHA-256, raw output SHA-256, status (`ok`, `monitor-error`,
`not-applicable`, `invalid-channel`) and scores. `summary.txt` gives the share
of frames recovered by SNR for each monitor, model and join.

## Seeds and realizations

A plan requires a lowercase 128-bit `root_seed_hex`, realization group and
replicate. SHA-256 of sorted compact ASCII JSON derives component keys from
schema, root seed, group, replicate, fixed direction, component and I/Q/noise
identity. Peer, pair, caller and SNR amplitude do not enter those keys. The
planner appends the immutable model ID to the realization group.

The generator is Philox4x32-10. Digest words are little-endian; words 0/1 form
the key and words 2/3 occupy the upper counter words. The lower words hold the
signed 64-bit Box–Muller pair index as two's complement. Output words 0/1 become
uniforms `(word+0.5)/2^32`; even/odd normal indices use cosine/sine. Negative
indices provide stationary prehistory. Discrete draws
(Class A arrivals, interferer phases) use one uniform per counter from output
word 0. Class A arrivals are indexed in 4,096-sample tiles; each tile's count
sums Poisson draws of mean at most one, inverted with a fixed binary64
recurrence of additions, multiplications and divisions only, so counts are
identical on every platform (`philox-uniform/poisson-inversion/1`). Published integer
known-answer vectors are tested. Coefficients and transforms use float64.

Tap shaping uses `exp(−π²(n/32)²)`, n=−96…96, normalized by filter energy,
at 32×spread samples/s. Independent I/Q streams have variance one-half.
Linear interpolation to the bus is checked against an independent windowed
sinc reconstruction. Fixed 4,096-sample indexed noise/tap tiles use full FIR
overlap; they do not repeat or restart at tile boundaries. Analytic filtering
uses fixed 120-sample partitions. Checkpoints include signal history and pending
samples; indexed component fields are reconstructed from versioned keys.
Longer horizons and different processing chunks preserve existing prefixes.

## Simulator validation

Checks use impulses, tones and independent spectral estimators. AWGN
calibration compares emitted PCM with paired noise-free tone output, integrates
the noise periodogram over the specified 2,500 or 3,000 Hz band, and reports
signal power, noise power and SNR. A two-tone sounding fixture measures both
flutter gains from emitted PCM to check Doppler spread and tap independence.
Isolated impulses verify each tap delay against fixed reference tuples. AWGN power
must agree within 0.1 dB; Gaussian innovation skew and excess kurtosis limits
are 0.1 and 0.2. Fading checks include mean power within 0.2 dB, envelope-CDF
error ≤0.02, fitted 2σ within 5%, ACF error ≤0.03, centroid and independence
limits, uniform phase and integrated spectral bins. The extended fixture uses
ten fixed seeds and at least `max(6000/spread,600)` seconds per seed, thinning
at 2/spread seconds for at least 30,000 effectively independent draws. Declared
99% simultaneous bands accompany the engineering tolerances. Extended validation
also sounds every preset outside `channel-sound` and the flutter fixture from
emitted PCM: four tones on a 750 Hz grid, each 64-sample frame giving both path
gains by least squares over the tones, for 1200/spread seconds. Each gain's
fitted 2σ must lie within 5% of the written spread, its centroid within 3% of
it, and the two gains' correlation under 0.1. Each gain's mean power must be
0.5 within the simultaneous 99% interval for its record, Var P̂/P² =
1/(2√π·σT), widened by the 0.1 dB passband ripple: about ±0.5 dB. These tolerances are bench
choices. Statistical analysis is separate from session measurements.

Class A checks run two parameter sets for 40 s each. The arrival count must sit
in its Poisson interval and occupancy sampled one emission apart, which is
independent, in its binomial intervals for m = 0–3. Power given the realized
occupancy and power while m = 0 must fall in simultaneous 99% intervals derived
from the effective independent sample count, using the filter's autocorrelation.
The empirical distribution of |n| must stay within 0.01 of the Class A mixture,
an engineering tolerance. SNR2500 measured on the Class A output is reported
without a limit. Interferer
checks measure emitted PCM with noise off: carrier power within 0.1 dB and
frequency within 0.01 Hz, sweep frequency within 0.5 Hz of the triangle law
away from turning points, and keyed audio's on-power within 0.1 dB, off-power
below −60 dB, duty within 1% and translated tones within 4 Hz. The
[rig front-end](docs/FRONT-END.md#validation) check measures each named
profile's filter, ALC, AGC and lead timing, and the station clocks' realised
ratio, against their declared parameters.

An independent coherent BPSK control checks the Gaussian-noise BER equation
with binomial bounds and the actual matched-filter noise covariance. Exact
random integers and sample counts are portable; DSP comparisons across
platforms use tolerances. Locked builds can replay sample streams exactly.
Session determinism additionally requires adapter scheduling evidence and is
reported separately, never inferred from channel hashes.

Run `HFINTEROP_EXTENDED_CHANNEL=1 hfinterop channel-selftest -q` for extended
statistical tests. The runner requires a passing validation receipt that
matches the channel source hashes and numerical environment, and fading
requires extended validation. After channel changes, generate a new validation
receipt.

## Sounding cross-validation

`hfinterop channel-sound --out FILE` sounds two independent Watterson
simulators on the ITU-R F.1487 presets each offers: this channel on good,
moderate, poor and the former F.520 poor, and Ion HF's IONOS port on good,
moderate and poor (MPG, MPM, MPP). Each is checked against the standard's
values, then the two are compared. The port takes part once
`hfinterop winlink setup-ionos` has built it; otherwise the receipt records why
it was skipped. It is sounded at its own output, ahead of the Winlink screen's
band-pass.

The probe is 49 tones, 400–2,800 Hz in 50 Hz steps, Schroeder phases, 0.12 RMS,
repeating every 960 samples. After ten settling frames, each 20 ms frame's
spectrum at the tones, divided by the probe and by the same simulator's
noise-free `awgn/1` response, is that frame's transfer. The two path delays
maximize the energy of the frames' mean covariance inside the span of two delay
steering vectors, on a one-sample grid and then in 1/16 sample steps. Least
squares then gives each frame's two path gains g. A record lasts 60/spread
seconds, 600 s for good, so every record holds the same number of independent
fades: duration times σ is 30 for every preset.

| Quantity | Estimate | Expected | Limit at one record |
| --- | --- | --- | --- |
| Excess delay | difference of the fitted delays | 0.5, 1, 2 ms | one sample, 20.8 µs |
| Two-path residual | covariance energy outside the fit | 0 | 0.01 |
| Path power ratio | 10 log10(P1/P0) | 0 dB | ±2.6 dB |
| Path correlation | \|mean g0·g1\*\| / √(P0·P1) | 0 | 0.33 |
| Rayleigh envelope | mean\|g\|/√P and ln(mean\|g\|⁴/P²) | √π/2 and ln 2 | ±0.046 and ±0.36 |
| Doppler shape | autocorrelation at the lags where the Gaussian gives 0.75 and 0.25 | exp(−2π²σ²τ²) | ±0.09 and ±0.25 |
| Two-sided spread | 2σ from the autocorrelation at its 0.5 lag | 0.1, 0.5, 1, 1.5 Hz | ±25% |
| Doppler centroid | phase of that autocorrelation | 0 Hz | ±0.22 × spread |
| Gain | 10 log10(P0+P1), against the unfaded response | each simulator's own constants | ±1.3 dB |

The expected values come from ITU-R F.1487 Annex 3: two independently fading
paths of equal mean attenuation, no frequency shift, the stated differential
delay, and frequency spread "the 2σ value as used in equation (2) of Annex 1".
The bench transcribes §3.1–3.3 for the mid-latitude quiet, moderate and
disturbed presets and §2.2, low-latitude moderate, whose note equates it with
the former F.520 poor channel, for `watterson-poor-f520/1`. F.1487 sets no gain.
This channel's tap powers sum to one, so it expects 0 dB. The port's constants
give +1.13 dB: polar Box–Muller that rejects s < 0.1 leaves
(0.9 + 0.1 ln 0.1)/0.9 = 0.744 std² in each gain component, with std = 4; its
Gaussian FIR passes Σh² = 0.01941; its Q15 Hilbert taps have a mean-square gain
of 1.028 over the probe tones; and the output is divided by 0.5 × 0.8498 against
a WGN path of gain 0.8498. That gives 2 × 0.2311 × (1 + 1.028)/0.8498², or
+1.07 dB with an ideal Hilbert filter.

Under each preset's model the gains are circular complex Gaussian with
normalized autocorrelation r(k) = exp(−2π²σ²(kΔ)²), Δ = 20 ms and σ = spread/2.
For a record of N frames, with w(k) = (1−|k|/N)/N summed over all lags,
Bartlett's formula gives v = Var P̂/P² = Σw·r². Moments of complex Gaussian pairs
give the others: 4Σw·r⁴ for the fourth-moment ratio; (π/4)Σw(₂F₁(−½,−½;1;r²)−1)
for the mean amplitude, with covariance (√π/4)Σw·r² against power;
½Σw(r(k)²+r(k+L)r(k−L)) for the autocorrelation at lag L, Σw·r(k+L)r(k)
against lag 0, and ½Σw(r(k)²−r(k+L)r(k−L)) for its imaginary part. The delta
method carries these to each ratio, logarithm and spread. The squared path
correlation is exponential with mean v and is mapped to the normal deviate of
the same tail probability. Records are averaged and the variances divided by
their number. A selftest checks every derived deviation against 400 records
drawn from the model at the frame rate.

Every standardized deviation must stay within Z = 4.4. With about 30 independent
fades a record, the largest of a record's deviations is heavier-tailed than a
normal. Z was therefore set from 65,000 records drawn from the model across the
four presets: it is exceeded in 0.07–0.15% of them. A seven-preset run at one
record raises a false alarm with probability 0.7%. A selftest checks
the exceedance rate on 3,000 further null records. More records lighten the tail
and shrink every limit by √N. At one record the table's limits are the smallest
effects a check detects. A centroid shift of 0.3 Hz on the moderate preset is
detected at one record. A Jakes spectrum of the same RMS width moves the 0.25-lag
autocorrelation to about 0.03; a flat one moves it to 0.09. Both effects lie
inside the one-record limit, and eight records detect the Jakes shape.

Delay and residual are not sampled quantities, and their limits are bench
choices. The residual is mostly fading within each 20 ms frame, about
2π²σ²T²/6 for T = 20 ms (7×10⁻⁴ for 1.5 Hz), plus the port's I/Q imbalance from
its Hilbert ripple.

Agreement lists both simulators' values for every estimate. Two estimates agree
within Z·√(sd₁²+sd₂²), delays within one sample. The gain difference is pooled
over the presets both simulators offer and compared with the −1.13 dB that their
constants give. The first-path delay against each simulator's unfaded response
is listed without a limit.

[channel-sounding.json](channel-sounding.json) is the published receipt: one
record a preset for each simulator, from root seed
`00000000000000000000000020261222` and group `channel-sounding/1:MODEL`, with its
moments, fitted delays and the SHA-256 of its path-gain series.
`channel-sound` regenerates the same replicates and reports whether each
replays: integers exactly and statistics within 10⁻⁶ relative. Equal gain
hashes mark an exact replay on a locked build. `--records N` adds replicates;
`--model` sounds one preset. The command exits 0 when this channel conforms and
its published records replay. The port is reported as within or outside the
limits at the record count used, with every value.

## Adapter interface

`ChannelSpec` and `Channel.process(float64_samples)` have no protocol dependency.
The legacy `Duplex.receive()` / `transmit()` interface retains its fixed 480-sample
schedule. Deterministic sweeps use `Duplex(staged=True).advance(tx_a,tx_b)`;
intervals contain 1–480 samples and end at the earliest native event, queued
host input, blackout edge or observation deadline. Both TX vectors are frozen
before either path advances. The returned RX interval is admitted at its ending
boundary, before new TX can enter a later interval.

The sweep resolver is `resolve(protocol,station,surface,receipt)`. The built-in resolver
supports `vara`, `ardop1`, `ardop-burst`, `pactor1` to `pactor4`, the Mercury, FreeDATA and Ion HF
protocols, and `bench-fixture`. New protocols require explicit planner bandwidth, control
and scenario support and end-to-end staged-clock tests before registration.

The staged pipe uses ASCII request lines and bounded replies: a u32le event-text
length followed by UTF-8 events, plus f64le PCM only for TX replies. At sample N,
the runner calls both endpoints through each stage before starting the next:

1. `STAGE N COMPLETE 0` finishes consumption of the preceding interval.
2. `STAGE N TX-COMPLETE 0` dispatches due TX completion.
3. `STAGE N RX count` delivers the preceding RX samples (f64le follows the line).
4. `HOST N sequence command` admits sample-stamped host inputs in per-endpoint
   sequence order; sequences begin at zero. Workers declaring `host_stage=true`
   then receive `STAGE N HOST 0` to drain previously admitted host work whose
   native TX continuation completed at this boundary.
5. `STAGE N TIMERS 0` dispatches due timers in stable native timer-ID order.
6. `BARRIER N` confirms all work due at N is drained at each endpoint.

Each stage drains its continuations before replying `STAGE-ACK N stage`; host
admission and its continuations reply `HOST-ACK N sequence`. A socket write
alone cannot supply this acknowledgement. The shared event layer preserves
status order, concatenates delivered bytes into one DATA event per completed
request, and records host acknowledgements last. The runner checks every stage
and barrier acknowledgement but leaves them out of `events.jsonl`, whose
reservation covers host input, delivered data and native status lines. TCP read
boundaries never define delivery events; separate stages retain separate
deliveries even at the same sample. Barrier replies are exactly
`BARRIER-ACK N next`, where `next` is the earliest pending native event sample
(including TX completion and timer expiry), or `none`. A due event left at N,
missing acknowledgement, or stalled pipe is an infrastructure error:
`ipc-watchdog`, or `host-suspended` when an IPC wait's deadline passed more than
10 s before the runner ran again, or the wall clock moved more than 10 s apart
from the monotonic clock during the wait (for a wall-time watchdog, during its
last step), as when a sleeping host freezes the VM. A `host-suspended` cell is a
rerun candidate; it is recorded, never retried. After both barriers the runner
requests `TX N count`; this consumes only the frozen next interval and cannot
dispatch future completions or timers. It returns count f64le samples after its
event reply. No adapter stage may dispatch a later stage or advance protocol
time using wall-clock scheduling.

A native wait that combines sample arrival and a **sample-time** timeout is one
continuation in the RX stage, including its timeout outcome. Its capability
records `native_wait.kind = sample-arrival-or-timeout/1`, `stage = RX`,
`clock = sample`, `quiescence = parked`, and
`next_event_sample = min(requested-sample,timeout-sample)`. This rule applies to
any kit with that native wait. A parked continuation is paused: no work can
run until samples or a stamped host input are admitted. Its parked deadline
participates in the earliest-event barrier alongside TX completion and other
timers. Host interruption drains the resulting native continuation before its
acknowledgement. The adapter must not pretend the combined wait has independent
sample and timeout stages; the TIMERS stage handles only independent timers.
TX pulls never resume the parked continuation. Repeated PCM and event traces,
serial/parallel runs, scheduling changes and fragmented IPC must agree before
this capability is accepted. Wall-clock timeouts do not qualify.

A native step may also handle all due work for an admitted sample interval as
one atomic stage (`native_wait.kind = combined-sample-step/1`, `stage = TIMERS`,
`clock = sample`, `quiescence = parked`). Earlier stage replies acknowledge
buffered inputs only. Host offers retain their sequence and submission sample;
parser admissions are emitted only after the combined step completes. Its fixed
internal order must be declared and deterministic in sample time. No native work
runs between steps or during TX pulls. `next_event_sample` reports the earliest
TX completion, sample delay, or native polling boundary, so the runner splits
intervals before any due work. This is an alternative to separate native stages,
not permission to acknowledge unfinished native work. The same repeat,
scheduling, fragmented-IPC and serial/parallel trace checks apply.

The built-in ARDOP backend uses the same stages with a bounded JSON envelope
and f64le PCM on its isolated private pipes. Its descriptor records four bus
samples per native clock step. The common clock rounds host admission boundaries
to that native resolution; channel masks still apply at their exact bus samples.
Native synchronous waits may defer a host offer. JSON offer acknowledgements
confirm queueing, while separate `HOST-ADMISSION` journal entries retain the
actual parser timestamp and sequence. Such offers drain before timers once the
native entry becomes ready. A combined managed barrier cannot advertise separate
stages and remains an explicit not-applicable capability.

Each endpoint gets a fresh process, configuration home, cache and scratch path.
The runner owns process cleanup, channel state and measurements. The legacy
channel command and its finite-SNR level policy remain distinct and are not
applied inside the common stage.
