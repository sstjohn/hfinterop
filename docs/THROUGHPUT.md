<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Throughput bench

`hfinterop throughput` builds immutable local sweep plans, runs independent
sample-clock sessions and writes local JSON, JSONL, CSV, text, SVG and PNG.
Setup and a matching `channel-validate` receipt are prerequisites. Planning never
fetches sources, builds adapters or creates missing admission evidence.

Select two explicitly named self-pairs, one per protocol, at 500 Hz:

```sh
hfinterop throughput --plan characterize-hf/1 \
  --pair vara:VARA_KIT:VARA_KIT --pair ardop1:ARDOP_KIT:ARDOP_KIT \
  --admissions /private/admissions.json --timings /private/timing.json \
  --validation /private/channel-validation.json \
  --disk-budget-bytes 70000000000 --out /private/characterization
```

Replace the uppercase kit placeholders with prepared kit IDs. `--selection`
accepts a JSON list using the existing sweep `protocol`, `stations`, `pairs`,
`bandwidths_hz`, `surface` and `station_receipts` fields. `--bandwidth protocol:Hz`
is an explicit setting filter. Station A and station B keep their identities
when the caller or transfer direction changes.

Add `--plan-only` to inspect counts, reservations, eligible groups, all blocked
reasons and the measured time estimate before execution. An absent or stale
bandwidth, rate, feeder or calibration receipt blocks characterization; the bench
never substitutes another kit. Ordered endpoint surfaces must match. Requested
settings are retained alongside the validated occupied-bandwidth ceiling class.

`--smoke --smoke-cells 4` reduces execution to a few diagnostic cells. Smoke
allows missing comparison admissions so that harness execution and timing can be
checked, but it makes no saturation-comparison or confidence claim. Adapters
without native aggregate flow observations remain N/A. The default smoke limit
is 24 cells, one realization, with clean controls and impaired conditions
selected before reverse duplicates; a smaller explicit limit reduces coverage.
The timing receipt and all run artifacts stay in the operator's output directory.

Flow support is independent of bandwidth, rate and calibration admission. A ready
flow adapter can run diagnostic smoke without those comparison receipts.

| Kits | Native flow observation |
| --- | --- |
| Xara, xara-streisand, XaraNext | Station pending queue plus native session buffer; in-flight and resend prefixes; queue-verified inline admission. |
| Kestrel | Native staged host queue, modem queue and original-payload ledger; a retained framed boundary excludes downsized retries from host credit. |
| VerityRF | Native link-machine queue and acknowledgement position; framed and retained resend prefixes excluded from host credit; queue-verified inline admission while parked. |
| SPEEDBIRD | Native station/session queues and ARQ prefix; admission counted after each TCP fragment reaches native `send`. |
| opennms | Native pending/session queues and outstanding ARQ prefix; accepted queue growth at the host parser. |
| ardopcf | Native outbound buffer and frame-in-process prefix; zero admission space during a suspended native continuation. |
| ardopb | Runtime queue capacity and outstanding frame length; accepted native queue growth. |
| M0LTE.Ardop | Native engine outbound ARQ queue; queued host input is separate, with queue-verified admission after the combined native step. |
| Besra | Session outbound queue, in-process frame, host buffer limit and native accepted-byte counter. |

The growable Xara, VerityRF, M0LTE and SPEEDBIRD queues use a fixed 64 KiB adapter admission
allowance. All flow observations include retained encoded/PCM transmission storage;
ARDOP also includes deferred host payloads and partially parsed data frames in
host-pending credit. No flow credit is inferred from receiver delivery.

All listed adapters provide the required staged flow observations. Eligibility
still requires current setup and, for ARDOP, fidelity evidence. Plans retain N/A
cells with machine-readable reason codes when a selection cannot meet those
requirements.

## Workload and execution

Short profiles offer the same directional 1 MiB `hfinterop.payload/1` stream over
120 simulated seconds, starting at sample zero and including initialization and
connection. The connect limit is 30 seconds. Full sessions use 16 MiB over 1,800
seconds with a 120-second connect limit. Compression is off. Payload generation
and verification are incremental. The receive checking buffer is bounded at
64 KiB. Per-session journal reservation is 256 MiB short or 2 GiB full; queued
journal data is bounded at 1 MiB. Exceeding a bound is an infrastructure failure.

`saturation-feeder/1` offers 256-byte chunks with 8,192/4,096-byte high/low host
watermarks, at most 32 offers per 480-sample stage. Host-pending credit includes
reserved input and queued, unframed data. Unacknowledged native ARQ bytes consume
a separate fixed native-storage allowance. Native aggregate queue/free-space
observations determine refill; remote delivery never returns credit. Shared flow
accounting retains the framed frontier across smaller retries for every adapter.
Only a native aggregate queue reduction (ACK or explicit release), after accounting
for new admissions, retires those bytes; changing frame size cannot return them
to host-pending. Host offers,
host acknowledgements and actual native admissions have separate journal entries.
Combined native steps settle queued offers after TIMERS at the same sample;
offer acknowledgements do not count as admissions. Partial offers retain their
reservation and retry only their suffix. Native encoded-frame storage has an independent fixed bound.

The budget rate is verified unique correct application bits divided by the full
observation budget. Connection failures, terminal failures and deadlines retain
that denominator. Completion-conditioned rates retain the existing metric and
remain null for incomplete transfers. The sample-T boundary drains native events,
then freezes throughput before teardown. Early payload exhaustion is explicitly
workload-limited. Teardown has separate 20+5-second short or 60+5-second full
sample bounds and a 10-second cleanup allowance.

Sample clocks never wait for wall time. Cells run as fast as compute permits.
The default worker count is half the logical cores, bounded to at least one;
`--workers 1` selects serial execution. Each worker uses nice 19 and single-threaded
numerics. One parent owns reservations, immutable attempt publication and
first-valid-attempt selection. Results preserve plan order regardless of finish
order; wall durations, process IDs and attempt IDs are operational metadata.

Characterization has a seven-hour wall cap, a 180-second per-session watchdog
including startup and cleanup, and a combined 30-minute preflight/report allowance.
Plan estimates use maximum observed per-kit wall/simulated factors, bounded worker
scheduling and overhead. They are estimates, not guarantees. No timing receipt
means an unavailable estimate, never an assumed six-hour run. Full watchdogs
require matching measured timing evidence. `--resume --wall-budget-seconds N`
requires an explicit additional budget and reuses the original immutable plans.
There are no automatic retries within an invocation.

## Plans and precision

`characterize-hf/1` uses caller A and A→B: identity and filtered clean once each,
plus AWGN and moderate Watterson at SNR2500 10 dB with 30 common realization indices.
Its 124 sessions reserve 70 GB, including audio, journals, metadata and margin.
The broad pointwise 95% precision targets are 0.17 for probabilities, 0.25R for
mean goodput and 0.50R for paired differences. R is the largest proved enabled-mode
application-rate ceiling in a comparison set, fixed before execution and at most
32,768 bit/s. These are exploratory bounds, not high-reliability claims.

Only `--plan throughput-hf/1 --full` selects exhaustive execution. It inventories
registered within-protocol unordered pairs and self-pairs, bandwidths, both callers
and both directions. Unsupported cells remain N/A; missing setup is an error.
There are two clean controls and 42 stochastic conditions: AWGN and five Watterson
presets at 0 through 30 dB in steps of 5. Replication is derived from fixed targets,
not adapted to outcomes. Full precision requires 381 realizations per stochastic
cell. One pair/setting therefore has 64,016 sessions. Planning prints the current
resolved count and storage requirement. Cross-protocol waveform pairs are forbidden.

For z=1.959964, probability replication is ceil(z²/(4h²)−z²). Goodput replication
is ceil(ln(40)/(2g²)); paired replication is ceil(2ln(40)/d²). The maximum sets n.
Probability intervals use Wilson except exact two-sided binomial bounds at all-zero
and all-success outcomes. Hoeffding goodput intervals remain nonzero for identical
samples. Missing observations, unproved R or unmet precision mean **insufficient
evidence**. Deterministic controls describe repeatability. Optional deterministic
seed-cluster bootstrap summaries cannot replace these conservative bounds.

## Admission receipts

`hfinterop throughput admit --protocol PROTOCOL --kit KIT --bandwidth 500
--manifest /private/fixtures.json --out /private/admission.json` measures existing
complete native-marked noise-free adapter-output captures. It never generates
missing captures or normalizes levels. Assemble the resulting receipts into the
`--admissions` JSON object keyed by `protocol:kit:setting`.

The fixture manifest contains `modes` (complete enabled mode inventory, kind,
maximum payload, conservative rate ceiling and native event identifiers),
`fixtures` (float64 little-endian PCM paths, mode, fixed fixture seed 0–3 for data,
seed 0 for controls, maximum payload bytes and `native_complete_burst: true`),
`feeder`, `controls_mapping` and optional source evidence. Document any reuse of
identical modes. Incomplete coverage remains blocked. Effective protocol-specific
controls require an explicit semantic mapping; they are never blanket-ignored.

Each burst includes preamble, training, ramps and tail, plus 10 ms zero guards.
The estimator uses a rectangular one-sided periodogram without detrending, with
FFT length the next power of two at least 65,536 and at least the guarded length.
It finds the minimum contiguous whole-bin band containing 99% power, breaking ties
toward lower frequency. The maximum enabled-mode width plus 2 Hz must fit the
class. Zero padding defines the integration grid, not physical resolution.

Classes are ≤200 Hz for ARDOP 200; ≤500 Hz for VARA/ARDOP 500; ≤1,000 Hz for ARDOP
1000; and ≤3,000 Hz for ARDOP 2000 and VARA 2300/2750. The wide class compares
throughput within a common ceiling, without asserting equal occupied widths.
Each complete burst must have active RMS within 0.10 dB of 0.12, strictly sub-full-
scale peak and no clipping. Fixed gains, source/build, adapter, platform, surface,
setting, enabled inventory, fixtures and estimator identity bind the receipt.
A channel's nominal signal power alone is not calibration evidence.

The `feeder` receipt records host capacity, separate native/encoded storage and
physical-copy bounds, maximum native burst, rate ceiling, aggregate host-pending
semantics and passing fastest-mode, delayed-admission, partial-I/O and stopped-
retirement fixtures. The low watermark must cover the largest burst plus 10 ms
at the rate ceiling plus one chunk. Missing evidence is never inferred from a
successful session. An uncovered native mode invalidates admission.

## Reading local results

`throughput.csv` and `throughput.json` contain the same plotted values: budget and
completion-conditioned goodput, intervals, n, missingness, full denominators,
failure categories, exhaustion flags and admission refusals. Plots separate
channel/oscillator condition, bandwidth class, ordered surfaces, caller, direction
and self/cross-pair series. Labels retain exact pair and requested setting. Clean
controls are separate points; missing cells are never smoothed or interpolated.
`observations.jsonl` retains the selected raw receipts. Independent seeds, not
retries or extra correlated caller/direction rows, determine inferential n.

All real observations, timing receipts, plots and narratives are operator-owned
private artifacts. Public releases contain only the bench, methods, schemas and
regression tests. Kestrel supports staged diagnostic smoke; comparative throughput
still requires bandwidth, rate, feeder and calibration admission evidence.

## Path and clock extensions

[Path timing and station clocks](PROPAGATION.md#optional-throughput-axes) describes
the opt-in zipped `/2` conditions and their explicit revised resource budgets.
Base presets and workload/precision rules remain unchanged.

