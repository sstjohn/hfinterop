<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Table checks

The [README](../README.md#table-checks-and-round-trips) explains what the VARA
tables are and why hfinterop checks them. This guide covers each table command,
its inputs and its outputs. Each command requires a fresh output directory, and
[Table agreement](RESULTS.md#table-agreement) defines the verdicts and coverage
it reports.

## tables

`hfinterop tables --corpus PATH --out DIR` runs vara-by-ear over a corpus of
audio and compares its tables with those of hfmodem's built-in on-air
generator. No corpus ships with hfinterop. Prepare vara-by-ear with
`hfinterop --kit vara-by-ear setup`; the selected hfmodem source supplies the
generator. `--hf-reference corpus` has hfmodem derive its tables from the same
corpus instead, and `--hf-full-scan` selects hfmodem's full search. The
[vara-by-ear kit](../vara-by-ear/README.md) describes inputs, coverage and
comparison rules.

Lengths, indices and bits must match exactly. PSK comparisons use adjacent-pair
products within rows, OFDM comparisons use raw phasors, and float comparisons
apply configurable tolerances to shared known cells. Every shared known PSK cell
must also have unit magnitude within those tolerances; a non-unit cell produces
DISAGREE with its location and side.

The output keeps results, tables, logs and input hashes, without copying the
audio. It reports known/total coverage and first differences, including
comparable cells in unresolved tables. The 0.1.1 `tables` command, schema and
verdicts are unchanged; the opt-in [comparison API](#comparison-api) defines
separate comparison semantics.

## receipts

`hfinterop receipts --producer kestrel --out RUN` generates scheduled audio and
an answer key for the built-in tables, then runs both table analyzers in fresh
processes. `--name NAME` selects a named keying instead; its tables stay
unresolved and the command exits 1, because only `roundtrip` declares a name
space. `--producer` also accepts the prepared Xara, xara-streisand,
XaraNext and vara-by-ear frame producers. An unavailable producer
stops the command with exit code 2 and no result.

`receipts` exports the selected arrays before modulation and records the hashes
of the answer JSON, NPZ and directional WAV files in `receipt.json`.
`receipt_profile.json` fixes the 163-table profile, shapes and required cells.
Discrete arrays are little-endian int64 and phasors are complex128; whitening
covers the first 31,376 selected bits. Each analyzer runs in a fresh process
with copied audio and public geometry, and the scoring process reads the answer
separately. The record labels generated recordings with
`provenance="generated"`.

### External inputs

To use external inputs, select them with `--answer-json`, `--answer-npz` and a
repeatable `--audio`, and pin every one: exactly one `--answer-json-sha256 HEX`,
exactly one `--answer-npz-sha256 HEX`, and one `--audio-sha256 PATH=HEX` per
audio file. Missing, duplicate, malformed or mismatched pins prevent any worker
from starting, and a sidecar digest cannot replace an explicit pin. The run
receipt keeps the supplied pins, and the runner checks the copied inputs again.
Frame and phrase inputs remain in the JSON covered by the hashes, with hashed
records of how they were generated.

### Integrity

Receipts detect accidental changes, stale selections and mixed files. They do
not protect against changes made to both the evidence and the receipts. Keep
each receipt with its complete output directory.

## defaults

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

## roundtrip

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
report file-binding and worker failures, and ambiguous or unsupported analysis,
to each affected table.

AGREE covers only the shared required cells and pairs it reports. Coverage
reports known/total and required/covered counts, including observed cells and
adjacent pairs, and pairs cannot cross unknown cells or row boundaries.
[Coverage and pass flags](RESULTS.md#coverage-and-pass-flags) defines the pass
flags and the difference between known and observed coverage. The report
contains `tables`, both pass flags, `relation` and `semantics="0.2"`. The API
does not validate file binding or run workers.
