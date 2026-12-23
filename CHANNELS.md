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
| `retention` | string | Default: `all-audio`; alternative `failures-and-controls` | Retention selection; both currently keep all audio |
| `surface` | string | Default: `adapter-default`; adapter-specific `core-session`, `native-host-parser`, `tcp-host`, `jhost4-sample-seam` or `native-tnc-ipc` | Select an exposed interface |
| `station_receipts` | object, station ID to path string | Default: empty; relocated native-pipe receipts only | Explicit build selection with verified bound inputs |
| `channel.models` | string array | Default: `["awgn/1"]`; [model IDs](#channel-definitions) | Cartesian model axis |
| `channel.snr_db` | number array | Default: `[20]`; range −100 to 200 | Cartesian SNR axis |
| `channel.offset_hz` | number array | Default: `[0]` | Cartesian frequency-offset axis |
| `channel.drift_hz_per_s` | number array | Default: `[0]` | Cartesian drift axis |
| `channel.conditions` | object array | Optional; replaces Cartesian channel fields | Explicit complete conditions; each uses scalar `ChannelSpec` fields and optional `reverse` overrides |
| `channel.noise_enabled` | boolean | Default: true; identity defaults to false | Noise selection; use false for noise-free controls |
| `channel.snr_reference_hz` | integer | Default: 2500; alternative 3000 | Noise reference convention |
| `channel.receive_gain` | number | Default: 1; greater than 0 and at most 1 | Gain applied equally to signal and noise |
| `channel.headroom_profile` | string | Default: `nominal/1`; `fixed-rx-quarter/1` requires gain 0.25; `float-calibration/1` for float fixtures | Explicit policy required for negative noisy SNR |
| `channel.phase0_rad` | number | Default: 0 | Initial oscillator phase |
| `channel.blackouts` | array of integer pairs | Default: empty; ordered disjoint `[start,end]` sample intervals within the horizon | Mask propagated signal |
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

## Channel definitions

All IDs are immutable within `hfinterop.channel/1`:

| Model | Excess delays | Mean tap powers | Doppler spread, 2σ |
| --- | --- | --- | --- |
| `identity/1` | 0 | 1 | none |
| `awgn/1` | 0 | 1 | none |
| `watterson-good/1` | 0, 0.5 ms | 0.5, 0.5 | 0.1 Hz |
| `watterson-moderate/1` | 0, 1 ms | 0.5, 0.5 | 0.5 Hz |
| `watterson-poor-midlat/1` | 0, 2 ms | 0.5, 0.5 | 1 Hz |
| `watterson-poor-f520/1` | 0, 2 ms | 0.5, 0.5 | 1.5 Hz |
| `watterson-flutter/1` | 0, 0.5 ms | 0.5, 0.5 | 10 Hz |

The Watterson model family is `watterson/1`; select one of the five named
presets above. Custom tap definitions, correlated directions, magneto-ionic
splitting and specular components are outside this contract. There is no bare
`poor` alias. The Gaussian spectra and 2σ convention follow
[ITU-R F.1487 Annex 1](https://www.itu.int/dms_pubrec/itu-r/rec/f/R-REC-F.1487-0-200005-I!!PDF-E.pdf).
Annex 3 §§3.1–3.3 define the midlatitude tuples; §2.2 defines the former F.520
poor tuple. Flutter uses the tuple in the
[PathSim reference guide §4.1.11](https://www.moetronix.com/ae4jy/files/pathsimtech100.pdf).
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
Clipping invalidates the observation; see [Measurement definitions](#measurement-definitions).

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
indices provide stationary prehistory. Published integer known-answer vectors
are tested. Coefficients and transforms use float64.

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
99% simultaneous bands accompany the engineering tolerances. These tolerances
are bench choices. Statistical analysis is separate from session measurements.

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

Each stage drains its continuations before replying `STAGE-ACK N stage`;
host admission and its continuations reply `HOST-ACK N sequence`. A socket write
alone cannot supply this acknowledgement. The shared event layer preserves
status order, concatenates delivered bytes into one DATA event per completed
request, and records acknowledgements last. TCP read boundaries never define
delivery events; separate stages retain separate deliveries even at the same
sample. Barrier replies are exactly
`BARRIER-ACK N next`, where `next` is the earliest pending native event sample
(including TX completion and timer expiry), or `none`. A due event left at N,
missing acknowledgement, or stalled pipe is an infrastructure error. After both
barriers the runner requests `TX N count`; this consumes only the frozen next
interval and cannot dispatch future completions or timers. It returns count
f64le samples after its event reply. No adapter stage may dispatch a later stage
or advance protocol time using wall-clock scheduling.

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
