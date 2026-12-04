<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# hfinterop

hfinterop is an offline testbench for checking that independent VARA and
ARDOP 1 implementations work together. Each implementation is wrapped in a kit,
and the kits exchange generated pulse-code modulation (PCM) audio, so no radio
is involved. A pass shows agreement for the versions, settings and cases
recorded in the result.

## Install

hfinterop needs Python 3.13. Create a virtual environment, activate it and
install:

```sh
python3.13 -m venv /tmp/hfinterop-venv
. /tmp/hfinterop-venv/bin/activate
python -m pip install hfinterop
hfinterop --help
```

The commands below assume this environment is active. Installing hfinterop
does not prepare any external implementation; each kit's setup does that, and
setup needs network access. Every kit takes the same arguments through
`hfinterop --kit KIT` and through its `check.sh` script. For checkout wrappers
and runtime selection, see [Source use](#source-use).

## Choose a task and kit

| Task | Command or guide |
| --- | --- |
| VARA sessions | `hfinterop pair`; [VARA kits and pins](#implementations-and-pins) |
| ARDOP 1 sessions | [ARDOP kits](ardop/README.md); `hfinterop --kit ardop pair --kits KIT [KIT]` |
| Compare tables derived from audio | [tables](#tables), [receipts](#generated-table-checks), [defaults](#defaults) |
| Check the channel simulator | `hfinterop channel-selftest -q` |
| Run channel sweeps | [Channels and sweeps](CHANNELS.md) |

`--kit ardop` selects the ARDOP kit family, and its own `--kits` option picks
ardopcf, ardopb, M0LTE.Ardop or Besra, each built from pinned sources. These
kits exchange PCM and host commands on a sample clock. Sweeps simulate both
audio directions under chosen conditions and record local measurements.

## Run a first pair

The shortest end-to-end check pairs Kestrel with opennmsmodem. Complete the
[Kestrel prerequisites](kestrel/README.md#prerequisites), point `HFMODEM_TREE`
at that pinned checkout by absolute path, and complete the
[opennmsmodem prerequisites](opennms/README.md#prerequisites). Then prepare
both kits and run one pair case:

```sh
export HFMODEM_TREE=/absolute/path/to/pinned-hfmodem
hfinterop --kit kestrel setup
hfinterop --kit opennms setup
hfinterop pair --a kestrel --b opennms --bw 500 --caller kestrel \
  --out /tmp/hfinterop-first-pair
```

Kestrel calls at BW500, and each station sends 256 bytes before disconnecting.
If the output directory already exists, choose a fresh path.

`/tmp/hfinterop-first-pair/summary.txt` gives the outcome of each selected
case, and `result.json` holds the checks and settings behind it. If an adapter
exposes a host interface, the [host checks](#session-and-matrix-checks) apply
as well. Exit code 0 means every selected pair case passed. Keep the complete
output directory. [Reading results](#reading-results) covers the fields in
detail and the success conditions of the other commands. Add `--help` to any
command to see its options without starting an implementation.

## Reading results

A result is only meaningful together with its recorded versions, settings,
case inventory and coverage. The same checks and labels apply to every kit,
and counts describe the tables or cases in that run.

### Locate the evidence

`summary.txt` or `summary.md` has the summary, and `result.json` the structured
results and provenance. Per-case results, traces, events and logs explain
individual checks and failures. Answer JSON and NPZ files keep the selected
tables and required coverage; derived tables and analyzer diagnostics keep the
analyzer output, assumptions and differences. When a command records audio,
it goes in directional WAV files. Receipts bind selections, inputs and evidence
by hash, but a receipt does not certify a verdict on its own. Keep the whole
output directory together with any input pins you supplied;
[Receipts and inputs](#receipts-and-inputs) and [Integrity](#integrity) give
the binding rules.

### Session and matrix checks

| Status | Meaning |
| --- | --- |
| `pass` | The case meets its declared expectations and checks. A positive session requires exact delivery in both directions and orderly close. A negative matrix case requires the expected rejection, no application delivery and a bounded, responsive abort. |
| `fail` | An applicable case does not meet those expectations. |
| `harness-error` | Setup, selection, worker startup or experiment evidence is invalid. It blocks a matrix pass. |
| `N/A` / `not-applicable` | The requested operation is outside the fixture's capabilities. The row retains the reason and contributes no pass. |

A row is N/A for an unavailable table selection, a missing payload-construction
level pin, a non-session endpoint in a session fixture, or a producer outside
the default-table fixture. A timeout, crash, stale build, missing evidence or
failed applicable case can never become N/A. N/A rows stay in the inventory
and are counted separately.

A matrix subset sets `subset_pass` when it has at least one pass and no
failures or harness errors. `scope_complete` means the plan covers the full
matrix inventory, and `complete_matrix_pass` requires both flags, so a
restricted run cannot set it. Requested analyzer cells count toward the gate
too: binding, worker and cleanup errors or table disagreements block success.
An unresolved analysis on its own neither fails this matrix command nor
establishes complete-key agreement.

Session outcomes give the failure point:

| Outcome | Meaning |
| --- | --- |
| `no-connect` | The link did not connect before its deadline. |
| `transfer-timeout` | A connected link did not complete a required phase before its deadline. |
| `early-disconnect` | The link disconnected before the required exchange finished. |
| `missing-orderly-close` | The required disconnect sequence did not finish. |
| `corruption` | Received bytes differ from the expected payload, including extra or duplicate bytes. |
| `invalid` | An exception occurred outside the normal delivery checks. |
| `idle-unanswered` | Idle polls repeatedly received no reply. |

An analyzer outcome of `error` records a binding or worker failure and blocks
roundtrip success.

Read `ok`, `host_ok` and the individual host checks alongside the outcome,
because a delivery outcome alone does not establish a host-interface pass.
Host checks cover only exposed host interfaces. They look for the expected
identity and bandwidth in `CONNECTED`, `PENDING` from the answerer, an empty
buffer at the end of each send, and one `DISCONNECTED` with no `WRONG`
response. Repeated unanswered idle polls fail the check, and so does late or
duplicate delivery. The details are in the [session checks](interop_sessions.py)
and [harness checks](interop_checks.py).

Bandwidth (`bw`) is in Hz, and the caller and A/B labels name fixed station
roles. Connection, transfer and close times run on the simulated audio clock;
elapsed time is wall-clock runtime. Goodput is delivered application bits
divided by transfer time, in bits per second. Expected and received lengths and
SHA-256s check payload identity. Reported receive levels are the highest and
final levels heard in each direction. Requested matrix levels are checked
against the levels of transmitted payloads: fallback cannot satisfy a
requested-level check, and a component mismatch must exercise the changed
entries. Level numbers identify protocol modes, not measured goodput or signal
strength. Worker return codes and cleanup records describe how processes
finished, and `live_processes` counts surviving workers. Any surviving worker
invalidates the run.

### Table agreement

| Status | Meaning |
| --- | --- |
| `agree` | Comparable entries match under the recorded comparison rules and tolerances. Agreement covers the reported coverage. |
| `disagree` | Comparable entries differ, or a table has a shape, dtype or value defect under those rules. |
| `unresolved` | The evidence does not support a verdict for the table. Reasons include missing or ambiguous analyzer output, no comparable entries, an unsupported search, invalid binding or a failed worker. |

Search assumptions appear beside the verdict, as in
`agree (assumption: name space 2^32)`. Under comparison semantics 0.2, a
key-derived comparison can agree only on an assumption the answer key declared
before analysis; an undeclared assumption leaves the affected tables
unresolved. In a derived-derived comparison, assumptions on either side leave
them unresolved, and the `tables` command likewise leaves assumption-dependent
corpus comparisons unresolved. An unresolved table can still contain comparable
differences, so read its reason and then its diagnostics.

`known/total` reports how many cells have usable values out of the declared
table size. Required coverage counts the cells and adjacent pairs selected
before analysis, excluding padding, and covered entries are the shared known
entries that can be compared. Adjacent pairs stay within a row and cannot cross
an unknown cell. Observed coverage counts entries supported directly by heard
audio; a value expanded from a derived model can be known without being
observed. Mismatch counts and first differences show where comparable values
differ, with indices and values. The [comparison API](#comparison-api) defines
exact values, phasor rules and tolerances.

`complete_key_pass` requires at least one required entry, agreement on every
table, coverage of all required cells and adjacent pairs, and a `key-key` or
`key-derived` relation. `observed_recovery_pass` further requires a
key-derived comparison whose required coverage was all directly observed.
Agreement counts alone establish neither flag. The defaults summary shows
`match` for a complete-key pass and `unqualified` otherwise; `unavailable`
means production or analysis failed, and the result keeps the error.

### Exit codes

Exit code 0 means the command's required checks succeeded, and 1 means the run
did not meet its success conditions. Where a command handles them, invalid
arguments, missing prerequisites and input or setup errors exit with 2. Any
other nonzero code comes from an interrupted or failed process, so check the
logs.

| Command | Success condition |
| --- | --- |
| `pair` | All selected sessions pass. |
| `tables` | Every table agrees under the legacy comparison contract. |
| `receipts`, `defaults` | All applicable analyzer cells establish complete-key passes. All-N/A defaults returns 2. |
| `matrix-v02` | `complete_matrix_pass`, including requested analyzer work. |
| `roundtrip` | Sessions pass; no disagreement or producer/analyzer-worker failure. Unresolved analysis alone does not fail the command. |
| ARDOP `pair`, `matrix` | All applicable cells pass and required work completes; N/A remains separate. |
| `sweep run`, `resume` | Complete observation accounting with verified cleanup; see [sweep measurements](CHANNELS.md#measurement-definitions). |

A successful `roundtrip` exit does not establish complete-key agreement.
Selftests use pytest's exit codes: 0 passed, 1 failed, 2 interrupted,
3 internal error, 4 usage error and 5 no tests collected.

## Run another task

### pair

`hfinterop pair --a X --b Y` checks any two of the seven station
implementations in [Implementations and pins](#implementations-and-pins), in
either order. Within a kit, `pair --with Y` makes that kit A and Y B. Pair runs
use implementations already prepared by each kit's own setup command and never
fetch or build them. For two stations of the same implementation, use that
kit's `control` command.

Repeat `--bw` to select bandwidths, and use `--caller` to choose the calling
station. [Execution settings](#execution-settings) and
[Pair settings](#pair-settings) give the defaults, and
[Session and matrix checks](#session-and-matrix-checks) the delivery and
host-interface requirements.

`summary.txt` lists each outcome. The output directory also holds
`result.json`, per-case JSON, traces and implementation logs, and
`--record-audio` adds directional PCM16 WAV files. Provenance records the
implementation, adapter, harness and runtime versions, hashes and source
identity. `--keep-going` finishes the remaining cases after a failure and
still exits with the failing status. When reporting a failure, include the
whole output directory.

### tables

`hfinterop tables --corpus PATH --out DIR` runs vara-by-ear over a corpus of
audio and compares its tables with those of hfmodem's built-in on-air
generator. No corpus ships with hfinterop. Prepare vara-by-ear with
`hfinterop --kit vara-by-ear setup`; the selected hfmodem source supplies the
reference. `--hf-reference corpus` has hfmodem derive its tables from the same
corpus instead, and `--hf-full-scan` selects hfmodem's full search. The
[vara-by-ear kit](vara-by-ear/README.md) describes inputs, coverage and
comparison rules.

Lengths, indices and bits must match exactly. PSK comparisons use adjacent-pair
products within rows, OFDM comparisons use raw phasors, and float comparisons
apply configurable tolerances to shared known cells. Every shared known PSK cell
must also have unit magnitude within those tolerances; a non-unit cell produces
DISAGREE with its location and side.

The output keeps results, tables, logs and input hashes, without copying the
audio. It reports known/total coverage and first differences, including
comparable cells in unresolved tables. [Reading results](#reading-results)
explains the verdicts and exit codes. The opt-in
[comparison semantics 0.2 API](#comparison-api) defines separate comparison
semantics.

### roundtrip

Prepare Kestrel, XaraNext and vara-by-ear with their setup commands. Then, with
the same `HFMODEM_TREE` and Python environment, run:

```sh
hfinterop roundtrip --seeds 5 --out /tmp/hfinterop-roundtrip
```

Each keying name is `rt-` followed by eight lowercase hex digits of a random
32-bit seed, so the declared space holds exactly 2^32 (4,294,967,296) names.
For each name the command runs the pinned `xara-keygen`, loads the generated
files, exports the selected answer tables with hashes and verifies both station
selections. Sessions require exact transfers and orderly close for both callers
at BW500, BW2300 and BW2750. Both transmit directions of every session form the
generated corpus, which separate processes supply to hfmodem derivation and to
vara-by-ear.

The answer key declares the set of possible names before analysis. Each
analyzer receives that declaration but never the selected name. It checks
candidate names against heard frames and requires CRC-clean decoding, and the
result labels the declared search assumption `assumption: name space 2^32`.

`summary.txt` and `result.json` keep the results for each seed. Each seed
directory contains `answer.json`, `answer.npz`, a binding receipt, directional
WAV files, session events and worker logs, along with strict comparison
semantics 0.2 table scores and `recovery-differences.json` for asymmetric
analyzer results. To reproduce a seed set, repeat `--seed INTEGER` at least five
times. A session exercises only its recorded data levels; tables for other
levels follow from the name the analyzer found and are not heard directly.

### defaults

`hfinterop defaults --producer all --out RUN` derives the default tables from
audio produced by each implementation. To run a single producer, select
`kestrel`, `xaranext`, `xara-streisand`, `xara`, `speedbird` or `opennms`,
after preparing its kit. The audio is generated in process and excluded from
the distribution.

hfmodem derivation and vara-by-ear both analyze each corpus. `summary.md`
reports the producer/analyzer table, and `result.json` keeps the scores against
each producer's exported defaults. Repeated frames cover every supported
bandwidth and level, and `--frames-per-level` increases the repetition count.
A producer outside the default-table fixture reports not applicable. `match`
requires agreement and complete required coverage; `unqualified` keeps the
table scores without a complete-key match.

### Generated-table checks

`hfinterop receipts --producer kestrel --name hfinterop-A --out RUN` generates
scheduled audio and an answer key, then runs both table analyzers in fresh
processes. `--producer` also accepts the prepared Xara, xara-streisand,
XaraNext and vara-by-ear frame producers. An unavailable producer gives an
unresolved result.

`hfinterop matrix-v02 --out RUN` checks the nonstandard station table matrix:
self-controls, both callers, three bandwidths, component variants, isolated
data and control mismatches, and bounded combined mismatches. `--pair A,B`,
`--bw` and `--kind` restrict a diagnostic run, which then cannot establish a
complete matrix pass. `--analyzers` adds producer/analyzer cells. Nonstandard
table cells use `compare_v02`, built-in baseline rows check payload delivery at
recorded levels, and selections outside a fixture report N/A.

Each command requires a fresh output directory. The 0.1.1 `tables` command,
schema and verdicts are unchanged. [Receipts and inputs](#receipts-and-inputs)
covers binding and external input requirements.

## Implementations and pins

The VARA kits are listed here; the [ARDOP kit table](ardop/README.md) lists the
ARDOP selectors.

| Kit | Default selection |
| --- | --- |
| [Kestrel](kestrel/README.md) | hfmodem commit `2fb31726d0fd7543a71782dd752c16bd746fa144`, selected through `HFMODEM_TREE` |
| [opennmsmodem](opennms/README.md) | `adeb0243d5459d22137795856cc5e57c40d18fd0` |
| [Xara](xara/README.md) | v0.1.3, `09a9201381b00499ada9d9c816bd05bb8f175705` |
| [XaraNext](xaranext/README.md) | File-pinned 1.3 source; built-in HF and generated named keyings |
| [xara-streisand](xara-streisand/README.md) | `b0b8a65e8528226b647735f3b453c16ce17c2c17` |
| [SPEEDBIRD](speedbird/README.md) | `0.1.18+20261129.150400`; archive SHA-256 `9c0a86f1405c5af2bb0ff1e6d8cf192dbf43eb93f9a066cb383a05b59d39a979` |
| [VerityRF](verityrf/README.md) | 0.1.28; archive SHA-256 `e8390d010ef9812feb0e29fcb36bb212b73aad8d3fbd53cd2dcbacd14fd812f1`; complete file inventory |
| [vara-by-ear](vara-by-ear/README.md) | `39a44cf6b509f615146f44797affc557debb9d03`; table agreement |

## Execution settings

Commands request nice 19 and limit these numerical thread pools to 1:
`OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`,
`VECLIB_MAXIMUM_THREADS`, `NUMEXPR_NUM_THREADS` and `BLIS_NUM_THREADS`.
Heavy work runs serially. For raw Python checks, also set `NUMBA_NUM_THREADS=1`
and `RAYON_NUM_THREADS=1`; the
[release checks](RELEASING.md#verification-environment) show the full
environment.

## Pair settings

Shared VARA pairs run over clean 48 kHz PCM with a 50 ms delay in each
direction. By default a pair covers BW500, BW2300 and BW2750, with each station
taking a turn as caller. A and B stay fixed when the caller changes. Numbered
data levels identify protocol modes; RMS and dBFS describe signal level.

## Source use

From a source checkout, install the harness with
`python -m pip install -e '.[ardop,test]'`. The `check.sh` wrappers also work
from the hfinterop root or from the older hfmodem `tools/interop` layout.

To run against a complete hfmodem runtime checkout, set:

```sh
export HFMODEM_INTEROP_PYTHON=/tmp/hfinterop-venv/bin/python
export HFMODEM_TREE=/absolute/path/to/hfmodem
```

`HFMODEM_TREE` selects all three runtime `packages/` trees from that checkout.
`HFMODEM_INTEROP_ROOT` is still accepted as an alias, but `HFMODEM_TREE` takes
precedence. The three runtime packages supply NumPy, SciPy and the other
dependencies, and only the selftests need pytest. Install dependencies before
selecting a checkout. Editable installations work too:

```sh
"$HFMODEM_INTEROP_PYTHON" -m pip install -e /path/to/hfmodem/packages/hfhost \
  -e /path/to/hfmodem/packages/creance -e /path/to/hfmodem/packages/hfmodem
```

The shell scripts use `HFMODEM_INTEROP_PYTHON` when it is set. Otherwise,
inside hfmodem they use the checkout's `.venv/bin/python` or the shared
worktree environment, and standalone they use `python3` from PATH.

Use absolute paths for overrides. Missing packages, incomplete trees and modules
loaded from another tree are errors. The checkout's location alone does not
select Kestrel; the Kestrel kit verifies its own pinned commit.

## Selftests

Install the optional test dependencies, then run the selftests that need no
prepared implementations:

```sh
python -m pip install 'hfinterop[ardop,test]'
for kit in shared ardop kestrel opennms xara xara-streisand xaranext speedbird verityrf vara-by-ear; do
  hfinterop --kit "$kit" selftest -q -k peer_free || exit
done
hfinterop channel-selftest -q
```

Pair and table runs do not need the `test` extra.

## Receipts and inputs

`receipts` exports the selected arrays before modulation and binds the hashes of
the answer JSON, NPZ and directional WAV files in `receipt.json`.
`receipt_profile.json` fixes the 163-table profile, shapes and required cells.
Discrete arrays are little-endian int64 and phasors are complex128; whitening
covers the first 31,376 selected bits. Each analyzer runs in a fresh process
with copied audio and public geometry, and the scoring process reads the answer
separately. The receipt identifies generated recordings with
`provenance="generated"`.

To use external inputs, select them with `--answer-json`, `--answer-npz` and a
repeatable `--audio`, and pin every one: exactly one `--answer-json-sha256 HEX`,
exactly one `--answer-npz-sha256 HEX`, and one `--audio-sha256 PATH=HEX` per
audio file. Missing, duplicate, malformed or mismatched pins prevent any worker
from starting, and a sidecar digest cannot replace an explicit pin. The run
receipt keeps the supplied pins, and the runner checks the copied inputs again.
Frame and phrase inputs stay inline in the bound JSON and as hashed generation
evidence.

## Comparison API

`interop_tables.compare_v02` is opt-in and implements comparison semantics
`0.2`, a version independent of the hfinterop package release. The 0.1.1
command, `compare` function and results are unchanged.

Pass `left`, `right` and `required` table mappings and an explicit `relation`.
Fix canonical shapes and required cells with boolean `required` masks before
analysis, and leave padding out of the required cells. `known` and `observed`
map `left` and `right` to table masks. Known cells default to the finite cells,
and observed cells default to false. Explicit masks must be boolean and match
the declared shapes; known cells must be finite, and observed cells must be
known. Discrete tables keep integer dtypes when partially known.

| Relation | Comparison |
| --- | --- |
| `key-key` | Compare actual selected keys with exact discrete values and absolute PSK/OFDM phasors. |
| `key-derived` | Compare an independent producer key on the left with analyzer output on the right. |
| `derived-derived` | Compare analyzer outputs on both sides. |

`key-derived` requires exact discrete values, adjacent PSK products within rows
and absolute OFDM phasors. Right-side search assumptions stay labelled. When
`declared` is supplied, only assumptions the answer key recorded before analysis
can support agreement, and any others keep the affected tables unresolved.
`derived-derived` uses the same differential PSK comparison, but assumptions on
either side keep affected tables unresolved, and it cannot establish a
complete-key pass.

Phasors match when `abs(a-b) <= atol + rtol*max(abs(a),abs(b))`, with defaults
`atol=1e-7` and `rtol=1e-6`. Each shared required PSK cell must have unit
magnitude, in `key-key` comparisons as well. Empty arrays, missing tables,
invalid masks, no required cells and no comparable entries produce UNRESOLVED;
shape or dtype defects, unexpected tables and comparable differences produce
DISAGREE. Explicit `unresolved` reasons take precedence, including over
non-unit PSK. First differences keep their indices and values. The caller must
propagate binding and worker failures, and ambiguous or unsupported analysis,
to each affected table.

AGREE covers only the shared required cells and pairs it reports. Coverage
reports known/total and required/covered counts, including observed cells and
adjacent pairs, and pairs cannot cross unknown cells or row boundaries.
[Table agreement](#table-agreement) defines the pass flags and the difference
between known and observed coverage. The report contains `tables`, both pass
flags, `relation` and `semantics="0.2"`. The API does not validate file binding
or run workers.

## Integrity

Receipts detect accidental changes, stale selections and mixed files. They do
not protect against changes made to both the evidence and the receipts. Keep
each receipt with its complete output directory;
[Receipts and inputs](#receipts-and-inputs) gives the hash requirements for
external files.

## Adding an implementation

Each implementation lives in a kit directory beside the shared harness. Build
on the shared session and table checks, so its results carry the same fields,
verdicts and evidence as every other kit. First decide which adapter roles the
kit fills:

| Role | Contract and registration |
| --- | --- |
| VARA session | [VARA station contract](#adapter-contract), `interop_pair.py` |
| ARDOP session | [ARDOP adapter and timing](ardop/README.md#timing-and-levels), `ardop/worker.py` |
| Table producer | Selected arrays and audio in `receipt_producers.py` |
| Table analyzer | Audio analysis in `interop_receipts.py`; [comparison API](#comparison-api) |
| Staged sweep | [Adapter interface](CHANNELS.md#adapter-interface), built-in `sweep_backends.py` and planner capabilities |

A session adapter exchanges payloads between stations. A table producer supplies
generated audio and an answer key, and a table analyzer derives tables from
audio. A sweep adapter also implements the staged clock contract.

### Add a VARA session kit

1. Add `KIT/README.md`, `check.sh`, `cli.py`, `paths.py`, `prepare.py` and
   `checks.py`, with adapter sources and build inputs in the kit directory and
   a `run.py` for kit-specific cases if needed. The README records
   prerequisites, source selection and setup commands. `check.sh` selects
   Python, and `cli.py` uses `interop_kit.command_line` for setup, selftests
   and case commands.
2. In `paths.py`, record a source URL with an immutable commit, or an archive
   SHA-256 with a complete file inventory. Pin the toolchains and dependencies,
   keep the lockfiles, and record hashes for the adapter and build inputs. Use
   `interop_kit.cache(KIT)` for separate external sources and build products.
   Expose `validate()` and `provenance()` to check the prepared selection and
   record its identity. Validation rejects absent, changed or stale inputs
   without fetching or building anything.
3. `prepare.py` performs explicit setup, using only the Python standard library
   until dependencies are installed. It fetches the pinned sources, verifies
   their hashes, builds the adapter and writes a receipt with source,
   toolchain, runtime and adapter hashes. Ordinary imports, help, installation,
   builds and peer-free selftests must all work without setup and without
   launching a modem.
4. Register the kit in [console.py](console.py) and the shared command choices
   in [interop_kit.py](interop_kit.py). For sessions, add its station factory
   and label in [interop_pair.py](interop_pair.py); a factory returns the kit
   identity and an `interop_sessions.Station` with its launcher. For table
   production or analysis, connect the adapter to
   [receipt_producers.py](receipt_producers.py) or
   [interop_receipts.py](interop_receipts.py). Add supported matrix cases in
   [interop_matrix.py](interop_matrix.py); unsupported selections keep an N/A
   reason.
5. Add the kit files to [pyproject.toml](pyproject.toml) and each public file
   to [publish/manifest.toml](publish/manifest.toml), updating
   [MANIFEST.in](MANIFEST.in) if source-distribution entries are missing. Add
   the kit to the distribution checks and the workflow selftest lists. Keep
   downloaded sources, build products and generated audio out of the
   distribution.
6. Run the shared selftests that need no prepared implementations, the kit's
   own selftests, and the repository and distribution checks. Verify the
   installed wheel outside the checkout, then follow
   [RELEASING.md](RELEASING.md).

### Adapter contract

A station exposes connection state, disconnection state, delivered bytes and
protocol events through the shared `Endpoint` interface. Its launcher receives
the run arguments, bandwidth, callsigns, a trace callback, a log path and
resource cleanup. Register cleanup for every process and resource. Expose host
checks only when commands and responses cross the implementation's host
interface.

The shared `Pipe` transport sends one newline-terminated request at a time.
`STEP N` is followed by N little-endian float64 PCM samples at 48 kHz. A reply
starts with the event-byte count as an unsigned 32-bit little-endian integer,
followed by the UTF-8 event lines and, for `STEP`, exactly N output samples in
the request's PCM format. Keep diagnostic output on stderr, since stdout is the
transport. The adapter translates connect, send, disconnect and polling
requests into the implementation's API. Deliveries are `DATA:` followed by hex
bytes; host-port adapters use `CMD:` for host response lines. Report each
delivered byte once, preserve event order and keep implementation logs.
[interop_sessions.py](interop_sessions.py) supplies the transport, deadlines,
channel clock, delivery and host checks.

Table producers export the actual selected arrays before modulation, with
canonical shapes, dtypes, required masks and hashes. Analyzers receive copied
audio and public geometry in fresh processes, and the scoring parent reads the
answer separately. Keep answer files and selected names out of analyzer inputs,
apart from assumptions declared before analysis. Use the shared receipt binding
and comparison API, and record known values separately from directly observed
ones. Missing or unsupported analysis keeps an unresolved reason for every
affected table.

### Isolation and levels

Keep each kit's source, build and runtime selections separate, and verify each
selection before a case starts. Run commands through the shared dispatcher,
which applies nice 19 and sets all six numerical thread caps to 1. Give every
worker a time limit, and stop each process group when work ends, including
after timeouts and errors. Write run output to a fresh directory with
provenance and evidence from both directions.

Record the bandwidth, the requested level and the levels actually transmitted
and received. A pinned-level matrix case must hold payload construction and
retry geometry at the requested level in the required directions; handshake
level reports alone do not establish payload coverage. A component-mismatch
case must show that transmitted payloads used the changed entries. Fallback
invalidates that check, and a fixture without level control declares N/A
before running it. Built-in sessions establish only the levels evidenced in
that run.

## Project terms

A **kit** supplies setup and test commands, and an **adapter** connects an
implementation to the harness. A **station** is one running endpoint. A
**fixture** defines test inputs. A **case** is one selected test; a matrix or
sweep **cell** adds fixed conditions, and an **attempt** is one execution of a
cell. A **replicate** uses a distinct declared random identity, and retry
attempts do not add independent replicates. A **test surface** names the
interface under test, such as `native-host-parser`. Session controls use two
stations of the same implementation, and filtered channel controls use a
noise-free signal path. Protocol control traffic is part of the PCM stream.

## Limits

Agreement applies to the versions, settings and cases in each result, so repeat
cases after an implementation changes. Shared pairs need no radio hardware, and
they do not test RF, audio devices, CAT, real-time CPU deadlines, FM, KISS or
encryption. [Shared sweeps](CHANNELS.md) cover the common channel models.

The two channels set levels differently. The
[Xara kit channel](xara/README.md#existing-kit-channel) fixes noise RMS and
varies signal level for finite SNR, while the common channel fixes reference
signal power and varies noise power. Record the channel interface and level
policy. [Receipt integrity](#integrity) describes the evidence trust boundary.

## Releasing

Follow [RELEASING.md](RELEASING.md) to prepare and verify a public snapshot.

## Origin

hfinterop grew out of the compatibility tests in hfmodem's own test framework.
[hfmodem](https://hfmodem.ssj.lol) is a software HF data modem supporting
PACTOR 1 to 4, VARA and ARDOP, among other modes.
