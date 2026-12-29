<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Throughput bench

`hfinterop throughput` builds immutable local sweep plans, runs independent
sample-clock sessions and writes local JSON, JSONL, CSV, text, SVG and PNG.
Setup and a matching `channel-validate` record are prerequisites. These records,
called receipts, bind evidence to source and runtime hashes. Planning never
fetches sources, builds adapters or creates missing evidence for the required
checks.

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
`bandwidths_hz`, `surface` and `station_receipts` fields. `--bandwidth
protocol:Hz` is an explicit setting filter. Here `surface` names the interface
under test, and `station_receipts` selects its build records. Station A and
station B keep their identities when the caller or transfer direction changes.

Add `--plan-only` to inspect counts, reservations, eligible comparison groups,
all blocked reasons and the measured time estimate before execution. An absent
or stale bandwidth, rate, feeder or calibration receipt blocks characterization;
the bench never substitutes another kit. The selected interfaces at A and B must
match those in the comparison. Requested settings are retained alongside
measured occupied bandwidth and a descriptive bandwidth group. Measured
bandwidth determines grouping: a setting is never excluded because its measured
width exceeds its nominal class.

`--smoke --smoke-cells 4` reduces execution to a few diagnostic cells. Smoke
allows missing comparison admissions so that harness execution and timing can be
checked, but it makes no saturation-comparison or confidence claim. Adapters
without native aggregate flow observations remain N/A. The default smoke limit
is 24 cells, one realization, with clean controls and impaired conditions
selected before reverse duplicates; a smaller explicit limit reduces coverage.
The timing receipt and all run artifacts stay in the operator's output directory.

Queue observation support is independent of the bandwidth, rate and calibration
checks. A ready adapter with queue observations can run diagnostic smoke without
those comparison receipts.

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
| Signum | Native JHOST4 accepted-byte counter and transmit queues; original-byte accounting across escapes, held runs and smaller retries. Linux ARM64 only. |
| Besra | Session outbound queue, in-process frame, host buffer limit and native accepted-byte counter. |
| Shrike | Native payload ledger and wire frontier; original bytes reserved, accepted, framed and confirmed. |
| hf | Ledger kept by the adapter from echoed and confirmed bytes, since hfkernel reports no queue depths. |
| Mercury, FreeDATA, Ion HF, Data2G, Aether HF | Native queues of the sample-clock runtime, after their [required checks](SINGLE-IMPLEMENTATION.md#required-throughput-checks). |

The growable Xara, VerityRF, M0LTE and SPEEDBIRD queues use a fixed 64 KiB adapter admission
allowance. All flow observations include retained encoded/PCM transmission storage;
ARDOP also includes deferred host payloads and partially parsed data frames in
host-pending credit. No flow credit is inferred from receiver delivery.

All listed adapters provide the required staged flow observations. Eligibility
still requires current setup and, for ARDOP, fidelity evidence. Plans retain N/A
cells with machine-readable reason codes when a selection cannot meet those
requirements.

## CPU accounting

Each cell records user plus system CPU from worker launch to its final `wait4`,
including every descendant the worker reaped. Endpoints A and B are reaped the
same way: `cpu_a_seconds` and `cpu_b_seconds` cover each endpoint's process
tree, adapters and converters included, and `bench_cpu_seconds` is the
remainder. A scope that cannot be measured whole is null with a reason, never
zero: Signum's converter runs in the cell worker, and hf and M0LTE reap nested
children themselves.

Reports add `cpu_seconds`, `useful_bits_per_cpu_second`, `endpoint_cpu_seconds`
and `useful_bits_per_endpoint_cpu_second`. Each rate sums bits and CPU over the
observations whose scope is complete, and reports that count.

[Real-time behaviour](REALTIME.md) adds per-block CPU, peak memory and paced
deadlines with `--realtime-block-ms`, and declared audio faults with `--faults`.
`--front-end` declares [rig front ends](FRONT-END.md) for every cell.

## Workload and execution

Short profiles offer the same directional 1 MiB `hfinterop.payload/1` stream over
120 simulated seconds, starting at sample zero and including initialization and
connection. The connect limit is 30 seconds. Full sessions use 16 MiB over 1,800
seconds with a 120-second connect limit. Compression is off. Payload generation
and verification are incremental. The receive checking buffer is bounded at
64 KiB. Per-session journal reservation is 256 MiB short or 2 GiB full; queued
journal data is bounded at 1 MiB. Exceeding a bound is an infrastructure failure.

`saturation-feeder/2` tops host-pending up to the shared 16,384-byte limit at
every HOST stage, using chunks of at most 256 bytes. The 8,192-byte historical
low value is reported only as a reference; it never gates refill. Each stage
admits at most 16,384 bytes (64 full chunks); positive partial admissions retry
only their suffix within that byte budget. A final short chunk fills unaligned
credit exactly. Zero progress, native backpressure, payload exhaustion or the
observation deadline stops offers. Host-pending credit includes reserved input
and queued, unframed data. Unacknowledged native ARQ bytes consume a separate
fixed native-storage allowance. Native aggregate queue/free-space observations
determine refill; remote delivery never returns credit. Shared flow accounting
keeps track of every previously framed byte through smaller retries for every
adapter. Only a native aggregate queue reduction (ACK or explicit release),
after accounting for new admissions, retires those bytes; changing frame size
cannot return them to host-pending. Host offers, host acknowledgements and
actual native admissions have separate journal entries. Combined native steps
reserve the same bounded HOST batch and settle all its offers after TIMERS at
the same sample; offer acknowledgements do not count as admissions. Queued
reservations reduce native free space immediately. Missing, partial or late
batch admission fails the cell without retrying already owned bytes. Partial
offers retain their reservation and retry only their suffix. Native
encoded-frame storage has an independent fixed bound.

The same host limits apply to every kit to keep the offered workload constant
and test a link with data always waiting to be sent. Each endpoint's throughput
check record supplies `feeder.native_round_demand`: a measured `maximum_bytes`,
`coverage=all-enabled-native-rounds/1`, and a `capture` containing its path and
SHA-256. The enclosing record binds this evidence to the source build and
enabled modes. Count all synchronous application reads before the next HOST
opportunity, including rounds that open multiple blocks. A single frame's
payload size is insufficient evidence. Reports retain both endpoints' measured
demands beside goodput; missing evidence stays unknown and cannot qualify a
cell. Demand above the shared host limit fails the cell as `harness-defect` with
generic reason code `host-queue-demand-exceeded`, before starting endpoint
processes. Missing or stale demand evidence fails as
`native-round-demand-unverified`.

Admission re-derives the maximum and the coverage from the capture, never from
the receipt. The capture header names the kit, the implementation its setup
recorded and the inventory the kit's own source enables; the rows must cover
that inventory at both bounds, match a byte-identical replay, and include a
round for every data mode the enclosing record enables. ARDOP, the hfmodem
staged kits, Shrike, Mercury, FreeDATA, Ion, Data2G and Aether have such
validators. The endpoint names the kit; evidence from any other endpoint stays
`native-round-demand-unverified`. That verdict belongs to throughput cells: a
qualification records TX, level and flow admission with its demand evidence
beside them, and each throughput cell checks the demand itself. Mercury, Data2G,
Aether and Ion contact cells run on the staged endpoint their build describes, held
to the TX shapes their qualification admits and carrying payload through the
same host-queue offers as throughput cells. Without a qualification their
contact cells are planned `not-applicable` (`native-qualification-required`); a
stale one stops the run; a TX shape outside the admitted ones ends the cell as
`uncovered-tx-shape`, naming the shape. FreeDATA serves throughput cells only.

Every HOST stage replenishes available host credit. The high limit must cover
the measured maximum native demand before the next HOST opportunity. Fastest-
mode saturation still requires native fixtures: capacity alone cannot prove
inline admission or the absence of an adapter-induced idle gap.

The budget rate is verified unique correct application bits divided by the full
observation budget. Connection failures, terminal failures and deadlines retain
that denominator. Completion-conditioned rates retain the existing metric and
remain null for incomplete transfers. At the observation deadline, the runner
drains native events, then freezes throughput before teardown. Early payload
exhaustion is explicitly workload-limited. Teardown has separate 20+5-second
short or 60+5-second full sample bounds and a 10-second cleanup allowance.

Throughput censoring and graceful teardown have separate outcomes. After an
administrative observation cutoff, `close_status=draining-at-cutoff` means native
host-pending plus retained ARQ bytes decreased during the close wait, some remain,
and neither endpoint has reported disconnection or terminal failure. It records
an unfinished graceful drain, without claiming eventual close success. An empty
or unchanged queue, one-sided disconnection, or terminal failure does not qualify.
The same rule applies to both transfer directions and all endpoint types.

`close_deadline_status` preserves the original bounded close-wait outcome. The
`close` record gives sample times for stopping new input, requesting disconnect,
the deadline and the end of the wait. It also records native queues at cutoff
and wait end, and each host disconnection sample observed through the retained
tail. `completion_sample` is the later of the two host disconnections;
`late_completion` marks completion after the deadline without replacing the
deadline outcome. Capture-end queues remain separate from process cleanup. A
terminal failure observed during the tail remains a close failure; the original
close-wait outcome is still retained. Post-cutoff delivery never contributes to
throughput metrics.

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

`characterize-campaign/1` predeclares arbitrary self-pair settings and exact
stochastic `/1` channel × SNR2500 cells. Name every caller and bulk direction;
each direction uses a separate session with fixed station roles. `--seeds`
sets independent replicate indices shared across contenders. Two noise-free
controls run once per setting/caller/direction. Offset, drift and blackouts
stay disabled. The workload is the 120-second, 1 MiB characterization
profile, with its pointwise statistics and admission requirements.
Neither `--smoke`, `--full` nor propagation extensions can change this plan.

`--headroom-profile fixed-rx-quarter/1` (alias `--headroom`) freezes receive
gain 0.25 across every setting, both channel directions and both controls.
Signal and noise scale together; TX RMS 0.12, SNR2500 and random fields are
the same. The identity control is attenuated too. `nominal/1` (gain 1)
is the default. Headroom is part of the plan and cell hashes and is shown in report
tables, summaries and plots; resume rejects either headroom flag, so a
comparison set uses one campaign. Overrange and nonfinite samples
invalidate observations.

For three narrow settings, one representative noise condition and 30 seeds:

```sh
hfinterop throughput --plan characterize-campaign/1 \
  --setting ardop1:ardopcf:500 --setting ardop1:m0lte:500 \
  --setting pactor1:shrike:500 \
  --condition awgn/1:10 --caller A \
  --direction 'A->B' --direction 'B->A' --seeds 30 --batch-cells 32 \
  --admissions /private/admissions.json --timings /private/timing.json \
  --validation /private/channel-validation.json \
  --disk-budget-bytes 161061273600 --workers 6 --wall-budget-seconds 36000 \
  --out /private/characterization-campaign
```

This declares 192 sessions. Repeat `--condition model:SNR` for exact additional
cells, and `--setting protocol:kit:Hz` for additional settings. `--selection`
JSON also takes surface, station build receipts and `native_controls`. Schedules,
batch boundaries, retention choice, source identities and admission receipts
are hashed before execution. `--plan-only` writes that immutable declaration;
resume it with an explicit additional wall budget and the original disk budget.
Resume cannot change settings, conditions, replication, batching or retention.
Each completed batch writes a `report-NNNNNN` containing only that batch's
observations, tables and plots, with its own `timing-NNNNNN.json`. The runner
merges verified rows in memory and writes one `aggregate-NNNNNN` at invocation
end (including a resource stop). This aggregate contains every planned cell,
with unrun cells marked as missing evidence, and a cumulative `timing.json`.
Per-run CSV and summary exports are also written once at invocation end.
A `complete.json` distinguishes a finished publication from a partial export.
No outcome triggers early stopping. The shared preflight and report allowance
is 1,800 seconds.

To finish a failed report without rerunning cells:

```sh
hfinterop throughput report-only --out /private/characterization-campaign \
  --batch-index 3 --wall-budget-seconds 1800
```

`--batch-index` is zero-based in the original frozen schedule. This command
verifies the original manifest, plans, finalized attempts and retained-report
hashes, writes a new batch report and aggregate, and applies the original
PCM retention policy to the latest attempt in each target cell. Earlier
attempts are kept. It refuses unfinished target cells and concurrent
runners. It never starts workers, retries failed cells or changes their outcomes.
The return status is zero for a completed report even if observations failed;
the report records those failures. Its allowance is capped at 1,800
seconds including loading and verification.

Report-only recovery accepts a run's recorded harness identity because it
executes no cells. `--resume` checks the harness identity and can retry failed
cells.

Add `--prune-attempt-pcm` at initial campaign declaration to remove only that
batch's newly created `tx-a`, `tx-b`, `rx-a` and `rx-b` `.f64le` files after
report publication and attempt-hash verification. Default retention keeps all
files. Qualification captures, earlier attempts, receipts, logs, observations,
summaries and provenance are kept. Unknown or failed cleanup keeps its PCM.
Each run's `retention/report-*.json` records original names, byte sizes and
SHA-256 values, pinned by the durable run journal and bound to a completed
report. Attempt results and hashes are not modified. Report reading and
resume verify the retained artifacts and authorized missing PCM. Interrupted
deletion can leave part of the authorized PCM retained; earlier batches are
never swept for deletion on resume.

The pruning budget reserves all journals and metadata plus one batch's PCM,
with a 10% margin. Retained logs can exceed available capacity in a large
campaign. Every throughput launch requires output-volume free space minus the
candidate reservation and all active workers' worst-case remaining writes to
be at least 110 GiB. A failed check stops admission for the invocation and
drains active workers. The declared disk budget also includes previous report
generations. A resume needs sufficient current headroom; pruning does not
bypass the floor or permit deletion of earlier evidence.

`characterize-hf/1` uses caller A and A→B: identity and filtered clean once each,
plus AWGN and moderate Watterson at SNR2500 10 dB with 30 common realization indices.
Its 124 sessions reserve 70 GB, including audio, journals, metadata and margin.
The broad pointwise 95% precision targets are 0.17 for probabilities, 0.25R for
mean goodput and 0.50R for paired differences. R is the largest proved enabled-mode
application-rate ceiling in a comparison set, fixed before execution and at most
32,768 bit/s. These are exploratory bounds, not high-reliability claims.

Only `--plan throughput-hf/1 --full` selects exhaustive execution. It inventories
registered VARA and ARDOP unordered pairs and self-pairs, bandwidths, both callers
and both directions; name PACTOR and single-implementation pairs with `--pair`.
Unsupported cells remain N/A; missing setup is an error. There are two clean
controls and 42 stochastic conditions: AWGN and five Watterson presets at 0 through
30 dB in steps of 5. Replication is derived from fixed targets, not adapted to
outcomes. Full precision requires 381 realizations per stochastic cell. One
pair/setting therefore has 64,016 sessions. Planning prints the current resolved
count and storage requirement. Cross-protocol waveform pairs are forbidden.

For z=1.959964, probability replication is ceil(z²/(4h²)−z²). Goodput replication
is ceil(ln(40)/(2g²)); paired replication is ceil(2ln(40)/d²). The maximum sets n.
Probability intervals use Wilson except exact two-sided binomial bounds at all-zero
and all-success outcomes. Hoeffding goodput intervals remain nonzero for identical
samples. Missing observations, unproved R or unmet precision mean **insufficient
evidence**. Deterministic controls describe repeatability. Optional deterministic
seed-cluster bootstrap summaries cannot replace these conservative bounds.

SNR defaults to SNR2500. `--snr-reference 3000` selects the channel's SNR3000
convention for every stochastic condition of a plan; labels, plots and the
Shannon reference follow it. The default leaves plan bytes and hashes unchanged.
`characterize-campaign/1` conditions are SNR2500, and the campaign refuses
`--snr-reference 3000`.

<a id="admission-receipts"></a>

## Prepare the required evidence

`hfinterop throughput admit --protocol PROTOCOL --kit KIT --bandwidth 500
--manifest /private/fixtures.json --out /private/admission.json` measures
existing complete, noise-free adapter output captures whose burst boundaries are
marked by native events. It never generates missing captures or normalizes
levels. Assemble the resulting receipts into the `--admissions` JSON object
keyed by `protocol:kit:setting`.

An admission is a native measurement bound to the host that made it, and
throughput plans embed it. On another host such a plan is refused with
"stale admission binding"; run admission again there.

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
toward lower frequency. Retain the maximum enabled-mode width and a separate
2 Hz integration margin. Zero padding defines the integration grid, not physical
resolution. Both endpoint widths and their maximum are reported from the complete
fixture inventory; these are setting-level measurements, not an FFT of the noisy
receive stream or a claim that every burst used the widest mode.

PACTOR-1 and PACTOR-2 request 500 Hz settings; PACTOR-3 and PACTOR-4 request 2,400 Hz
and start in the 3,000 Hz comparison group. These are nominal settings.
Their occupied widths still come from complete native transmit captures.

Classes are ≤200 Hz for ARDOP 200; ≤500 Hz for VARA/ARDOP 500; ≤1,000 Hz for
ARDOP 1000; and ≤3,000 Hz for ARDOP 2000 and VARA 2300/2750. These existing
groups stay when the measured maximum plus margin fits. Otherwise use the next
fitting group, or the measured maximum plus margin above the largest group.
Unmapped settings use the same measured-width grouping. Adaptive ladders include
every enabled mode and are grouped by their measured maximum; no rung is removed
to fit a group. Grouping does not assert equal occupied widths. Raw signal-band
guards expand to include the measured edges plus 1 Hz on each side; the
channel's validated passband and oscillator-excursion checks still apply. Each
complete burst must have active RMS within 0.10 dB of 0.12, strictly sub-full-
scale peak and no clipping. Fixed gains, source/build, adapter, platform,
interface, setting, enabled inventory, fixtures and estimator identity bind the
receipt. A channel's nominal signal power alone is not calibration evidence.

The `feeder` receipt records host capacity, separate native/encoded storage and
physical-copy bounds, maximum native burst, rate ceiling, aggregate host-pending
semantics and passing fastest-mode, delayed-admission, partial-I/O and stopped-
retirement fixtures. The shared high limit must cover the largest burst and
maximum whole-round demand before the next HOST opportunity. Missing evidence is
never inferred from a successful session. An uncovered native mode prevents
eligibility.

For an hfmodem kit, `hfinterop throughput demand --kit KIT --out /private/demand`
measures round demand over the staged-sample/2 pipe. `--out` must not exist yet;
`--selection` takes the throughput selection JSON, so probes see the native
controls the cells run with. It asks for `MODES` at every setting: each data mode
with its window, the most new host bytes one round takes with compression off,
and whether the program compresses. It then holds each data mode (`--hold-mode`)
through a clean self-pair with compression `OFF`, host pending topped up in
whole 4,080-byte SENDs to 16,320 bytes, the most whole SENDs that fit the
16,384-byte limit, and again to 65,280 of 65,536. A probe stops when the calling
station takes its window; when it takes everything pending while the queue is
within one SEND of the bound; at its first keying with new data when the window
exceeds what whole SENDs queue, leaving the 65,536 probe to decide; at any round
in another data mode; after 64 keyings that take new data (`declared window not
reached`); when it runs out of payload (`payload-exhausted`); or after four
simulated hours. A take above the window is an error, as are host pending above
the bound, a partial SEND, and host bytes taken by the answering station in the
held mode. When a setting's throughput cells turn compression on and the program
compresses, each mode is held again at the cells' setting, fed 256-byte SENDs
like a cell, for 64 new-data keyings; its takes count toward the largest round,
and it stays `native-round-demand-unverified` (`compressed round demand is
undeclared`) unless a take exceeds 16,384 bytes. A probe that has not connected
within 600 simulated seconds fails. The capture header records each setting's
compression; a cell accepts only evidence measured at its own setting. FLOW follows every
request; each keying's `ROUND` must equal the drop in host pending since the
previous keying. The capture runs twice and both copies must match.
`evidence.json` holds each setting's `native_round_demand`: the largest round at
either bound, coverage, capture and replay. A round above 16,384 bytes is
`host-queue-demand-exceeded`; a 16,384-byte round shorter than a reference round
that fits is `host-queue-round-shortened`, unless the window exceeds 16,320 bytes,
when the 65,536 probe alone decides. Admission re-derives all of it from the
capture, the setup receipt and its own data modes. A width that refuses `MODES` is
refused alone; a program that reports no round identity at any width stays
`native-round-demand-unverified`.

## Reading local results

`throughput.csv` and `throughput.json` contain the same plotted values: budget
and completion-conditioned goodput, intervals, n, missing observations, full
denominators, failure categories, exhaustion flags and reasons for
ineligibility. Plots separate channel/oscillator condition, bandwidth class,
interfaces at A and B, caller, direction and self/cross-pair series. Labels
retain exact pair and requested setting. Clean controls are separate points;
missing cells are never smoothed or interpolated. Every cell and report row
records `occupied_bandwidth_hz`, the separate margin, endpoint maxima and their
fixture basis, beside `shannon_capacity_bps`. For measured width B and the
bench's SNR value s in reference band W (2,500 or 3,000 Hz), the ideal AWGN
reference is `C = B log2(1 + (W/B) 10^(s/10))` bit/s. The calculation uses
measured width, without the 2 Hz grouping margin. It is an AWGN reference even
for fading cells, not a
fading-channel capacity estimate or a throughput eligibility ceiling. For
directional extensions it uses the bulk direction's SNR. Noise-free controls
have null capacity with `noise-free-unbounded`; missing bandwidth evidence has
null capacity with `missing-bandwidth-evidence`. The proved native rate ceiling R
used for statistical intervals remains separate. `observations.jsonl` retains
the selected raw receipts. Independent seeds, not retries or extra correlated
caller/direction rows, determine inferential n.

Each observation also records what the [Winlink acceptance screen](WINLINK.md)
measures, flagged and never gating:

- `received_snr` per direction: received noise-free signal energy over the
  transmitter's active samples, against the realized receiver noise scaled to
  300-3,300 Hz. It gives the set point on that band, the measured value, their
  difference, `within_tolerance` (1 dB), transmit PAPR and the peak-referenced
  equivalent (measured + PAPR − 3.01 dB).
- `transmit_bandwidth` per sender: the screen's 99% bandwidth, 0.5% of power
  outside each edge of every keyed burst, with `within_ceiling` against
  2,400 Hz. The runner measures it after the cell worker exits, so CPU receipts
  exclude it.

An `invalid-channel` observation is retained with its infrastructure category and
blocked reasons, excluded from goodput and probability denominators, and counted
as missing evidence. It is not a protocol failure or a zero-throughput sample.
The common CLI finishes reporting and returns 1 for incomplete observations;
an explicit resume may retry them under the original immutable plan.

All real observations, timing receipts, plots and narratives are operator-owned
private artifacts. Public releases contain only the bench, methods, schemas and
regression tests. Kestrel supports staged diagnostic smoke; comparative
throughput still requires bandwidth, rate, feeder and calibration checks.

## Path and clock extensions

[Path timing and station clocks](PROPAGATION.md#optional-throughput-axes)
describes the optional lists of complete `/2` conditions and their explicit
revised resource budgets. Base presets and workload/precision rules remain
unchanged.

## Initial single-implementation measurements

`initial-single/1` selects explicit native self-pairs with current records of
passed throughput checks. It uses the common 120-second characterization
workload, caller A and bulk direction A to B, with one seed per identity
control, filtered-clean control and each standard channel/SNR condition (0
through 30 dB in 5 dB steps). The wall watchdog is 900 seconds per cell; it does
not advance simulated time. This initial coverage plan does not claim the
precision of a full campaign. A repeated identical realization is a determinism
check and contributes no additional independent sample to the report.

Mercury, FreeDATA and Ion campaigns continue through documented channel-validity
exclusions when observations and cleanup are otherwise intact. Adapter errors,
worker failures, cleanup failures and missing observations remain fatal after
reporting. Both passes must agree on excluded cells, reasons, channel receipts
and retained PCM/transcripts. `repeatability.json` records each cell's exclusion
reasons; identical exclusions establish repeatability, not complete evidence.

A candidate becomes eligible only after the required checks bind native timing
tests, complete transmit waveforms, measured round demand and bounded storage
ownership to its exact source/build and platform. Missing evidence leaves it
excluded; changed retained evidence fails preflight. A complete native
transmission may receive one level adjustment before playback. Fixture
measurements must include conversion tails and every enabled control/data
transition and pattern. A transmitted waveform outside that inventory is an
infrastructure error.

A message-oriented endpoint may reserve bounded stream chunks before native
whole-message admission. Such reservations count against the same host limit;
acknowledging a reservation grants no native admission credit. The common feeder
retains its byte offsets until the endpoint reports the actual native admission
sample. Message boundaries do not reset the payload or prefix checker. Session
failures remain protocol outcomes, and reserved or late-delivered bytes never
become measured goodput after the observation deadline.

The [Ion HF staged endpoint](../ion/README.md) follows the same required checks
and reporting path. Its native 2,450 Hz setting is a protocol setting, not a
measured bandwidth substitute. Complete-keydown fixtures cover the enabled
adaptive ARQ, HARQ, stream and control waveforms. Native queue observations
distinguish pending application input from retained ARQ/stream data, including
native stream fallback; only actual native admission advances the feeder.
Passing the required checks enables its self-pair through the common
`initial-single/1` selection.

The [Data2G](../data2g/README.md) and [Aether HF](../aether/README.md) staged
endpoints follow the same path. Data2G's 8 kHz core runs synchronous 80-sample
blocks on the 48 kHz sample clock, with compression off; native Host admission
and session queue counts control credit. Aether HF keeps unframed bytes and
retained ARQ records apart, and only native acceptance advances the feeder. An
uncovered live TX shape invalidates the observation for either kit.

## Shrike PACTOR-4 self-pair

Select `--pair pactor4:shrike:shrike` at 2,400 Hz. The setting identity is
`p4-staged-v1`; actual delivery must reach PACTOR-4. P1/P3 fallback bytes do
not qualify a P4 comparison. The shared feeder, admission evidence and
`no-second-implementation` self-pair labeling apply unchanged.

The source is hfmodem `v0.10.3` ([Shrike setup](../shrike/README.md#setup));
sources without staged P4 plan as `p4-staged-unavailable`. Speed levels are read from the implementation's
connected transmit tables. Native waveform, queue-reader, flow and both-caller
replay fixtures require P4 admission.
Setup prewarms the native C2 permutation cache (`HFMODEM_C2_CACHE`) before
recording recipe identities, hashes and available levels. This is a prerequisite
for SL6–10; a cold native ladder stops at SL5. Workers record availability,
cache changes invalidate evidence, and P4 reports separate differing cache
states. Runtime never prewarms or changes modem behavior.

After setup and extended channel validation, inspect a one-cell smoke plan:

```sh
hfinterop throughput --plan throughput-hf/1 --full --smoke --smoke-cells 1 \
  --pair pactor4:shrike:shrike --workers 1 --wall-budget-seconds 3600 \
  --validation /private/channel-validation.json --disk-budget-bytes 2000000000 \
  --plan-only --out /fresh/shrike-p4-plan
```

For the run, omit `--plan-only`, add `--admissions` from qualification, and
use a separate fresh output directory.

## Signum PACTOR settings

Signum uses the common PACTOR runner with its existing sample-clock audio and
JHOST4 binary host interface. Select `pactor1:signum:signum`,
`pactor2:signum:signum` or `pactor3:signum:signum`. Each has a distinct recorded
setting identity, including its requested protocol and decoder build. The
common command uses the four-worker decoder build. Setup and cached-build
validation require Linux ARM64.

For a small diagnostic check after setup and channel validation:

```sh
hfinterop --kit signum throughput-fixtures --out /fresh/signum-fixtures
hfinterop throughput --plan throughput-hf/1 --full --smoke --smoke-cells 3 \
  --pair pactor1:signum:signum --pair pactor2:signum:signum \
  --pair pactor3:signum:signum --workers 1 --wall-budget-seconds 57600 \
  --admissions /fresh/signum-fixtures/admissions.json \
  --validation /private/channel-validation.json \
  --disk-budget-bytes 2000000000 --out /fresh/signum-smoke
```

Here `--smoke` limits the named full plan to three cells: one noise-free
identity-channel self-pair per setting. This is a bench check, not a campaign.
Signum short cells have a recorded five-hour wall watchdog because their native
FIFO advances one sample per bridge call. The explicit 16-hour invocation
budget above allows the parent to reserve all three cell watchdogs and reporting.
These are ceilings, not runtime estimates. Other kits keep their existing limits;
full campaigns still require matching measured timing evidence. Simulated
connection, observation and close deadlines are unchanged.

The throughput worker calls Signum's existing Python sample owner locally;
the native bridge remains a separate owned process with a bounded IPC wait.
Every stage acknowledgement is still checked. The journal omits raw
flow-query replies, retains host and native events and every changed flow
observation, and counts consecutive
unchanged flow observations in `FLOW-UNCHANGED` records. This keeps the common
journal bound without changing the native tick or feeder cadence.

All settings begin with native PACTOR-1 connection signaling. The requested
level and the levels that actually deliver bytes remain separate in the result.

`throughput-fixtures` measures native queue readers across the enabled P1, P2
and P3 speeds, short and long packets, changes of direction and P3 greeting
entry. It compares the shared host limit with a larger reference queue using
binary, escaped and repeated input. Its speed levels come from the fixture,
not the native source, so the generated receipt leaves smoke cells
`native-round-demand-unverified`. A measured demand above the shared limit
remains a harness defect; neither the limit nor the native mode is changed.
Missing waveform, calibration, rate, flow-test and replay evidence still blocks
comparison admission. Use `throughput admit --protocol pactor2` (or `pactor1`
or `pactor3`) with a complete measured fixture manifest for comparison checks.
The native amplitude is preserved, so level matching is never assumed.

The pair planner also accepts Signum with hf or Shrike at P1, and
with Shrike at P3. P2 has only a Signum self-pair in the common bench; Shrike's
experimental P2 pair interface is not a throughput interface. Cross-pair
reports retain each endpoint's host interface and setting identity.

Signum uses the same `saturation-feeder/2`, 16,384-byte host limit and 256-byte
chunks as other kits. Input waiting for the next native host boundary occupies
credit until the parser accepts it. Original bytes already framed for
retransmission stay outside pending host credit through smaller retries; only
native queue removal retires them. Native greetings, identification, unexpected
bytes, failed connections and unconfirmed closes remain observable outcomes.
No received text is stripped and no command is retried to improve a result.

## Whole campaigns on one machine

Use [`throughput campaign`](CAMPAIGN-RUNNER.md) to freeze and run a declared
settings × conditions matrix, reserve disk across concurrent cells, recover
interrupted reports and publish one final summary.
