<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Reading results

The [README](../README.md#reading-results) shows where each run keeps its
evidence; this guide defines what the evidence says. Counts describe the tables
or cases in that run. The ARDOP kits use a shared result format and their own
reader, described in the [ARDOP guide](../ardop/README.md#read-local-records).

## Terms

A **kit** supplies setup and test commands, and an **adapter** connects an
implementation to the harness. A **station** is one running endpoint. A
**receipt** is a record that binds inputs and evidence by hash. A
**fixture** defines test inputs. A **case** is one selected test; a matrix or
sweep **cell** adds fixed conditions, and an **attempt** is one execution of a
cell. A **replicate** uses a distinct declared random identity, and retry
attempts do not add independent replicates. The `surface` field names the
interface under test, such as `native-host-parser`. Session controls use two
stations of the same implementation, and filtered channel controls use a
noise-free signal path. Protocol control traffic is part of the PCM stream.

## Session and matrix checks

| Status | Meaning |
| --- | --- |
| `pass` | The case meets its declared expectations and checks. A positive session requires exact delivery in both directions and orderly close. A negative matrix case requires the expected rejection, no application delivery and a bounded, responsive abort. |
| `fail` | An applicable case does not meet those expectations. |
| `harness-error` | Setup, selection, worker startup or experiment evidence is invalid. It blocks a matrix pass. |
| `N/A` / `not-applicable` | The requested operation is outside the fixture's capabilities. The row retains the reason and contributes no pass. |

A row is N/A for an unavailable table selection, a missing payload-construction
level pin, built-in-only tables in a selected-table cell, or a producer outside
the default-table fixture. A timeout, crash, stale build, missing evidence or
failed applicable case can never become N/A. N/A rows remain in the case list
and are counted separately.

A matrix subset sets `subset_pass` when it has at least one pass and no failures
or harness errors. `scope_complete` means the plan covers the full matrix
inventory, and `complete_matrix_pass` requires both flags, so a restricted run
cannot set it. Requested analyzer cells must meet the success conditions too:
binding, worker and cleanup errors or table disagreements block success. An
unresolved analysis on its own neither fails this matrix command nor establishes
complete-key agreement.

### Session outcomes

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

### Host checks

Read `ok`, `host_ok` and the individual host checks alongside the outcome,
because a delivery outcome alone does not establish a host-interface pass.
Host checks cover only exposed host interfaces. They look for the expected
identity and bandwidth in `CONNECTED`, `PENDING` from the answerer, an empty
buffer at the end of each send, and one `DISCONNECTED` with no `WRONG`
response. Repeated unanswered idle polls fail the check, and so does late or
duplicate delivery. The details are in the
[session checks](../interop_sessions.py) and
[harness checks](../interop_checks.py).

### Reported fields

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

## Table agreement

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

### Coverage and pass flags

`known/total` reports how many cells have usable values out of the declared
table size. Required coverage counts the cells and adjacent pairs selected
before analysis, excluding padding, and covered entries are the shared known
entries that can be compared. Adjacent pairs stay within a row and cannot cross
an unknown cell. Observed coverage counts entries supported directly by heard
audio; a value expanded from a derived model can be known without being
observed. Mismatch counts and first differences show where comparable values
differ, with indices and values. The
[comparison API](TABLES.md#comparison-api) defines exact values, phasor
rules and tolerances.

`complete_key_pass` requires at least one required entry, agreement on every
table, coverage of all required cells and adjacent pairs, and a `key-key` or
`key-derived` relation. `observed_recovery_pass` further requires a
key-derived comparison whose required coverage was all directly observed.
Agreement counts alone establish neither flag. The defaults summary shows
`match` for a complete-key pass and `unqualified` otherwise; `unavailable`
means production or analysis failed, and the result keeps the error.

## Success conditions

The [README](../README.md#reading-results) gives the shared exit codes. Exit
code 0 requires each command's success condition:

| Command | Success condition |
| --- | --- |
| `pair` | All selected sessions pass. |
| `tables` | Every table agrees under the legacy comparison contract. |
| `receipts`, `defaults` | All applicable analyzer cells establish complete-key passes. All-N/A defaults returns 2. |
| `matrix-v02` | `complete_matrix_pass`, including requested analyzer work. |
| `roundtrip` | Sessions pass; no disagreement or producer/analyzer-worker failure. Unresolved analysis alone does not fail the command. |
| ARDOP `pair`, `matrix` | All applicable cells pass and required work completes; N/A remains separate. |
| `sweep compare`, `channel-validate` | Compatible observations; every check passes. |
| `throughput` | Every selected observation valid with verified cleanup. Blocked plans return 2, also under `--plan-only`. |
| signum `pair` | No protocol findings; findings return 1, infrastructure failures 2. |
| `weak-signal run`, `results` | No findings; findings return 1, infrastructure failures 2. |
| hf `pair` | Delivery and close reached; findings alone do not fail it. |
| Mercury, FreeDATA `pair` | The scenario passes. |
| LinuxALE `run` | Every case passes and the Golay tables agree. |
| Willt125 `matrix` | Every trial is delivered. |
| `sweep run`, `resume` | Complete observation accounting with verified cleanup; see [sweep measurements](../CHANNELS.md#measurement-definitions). |
| `modem-report run` | Every applicable section's commands finish with an exit their tool uses for a result. |

A successful `roundtrip` exit does not establish complete-key agreement.
Selftests use pytest's exit codes: 0 passed, 1 failed, 2 interrupted,
3 internal error, 4 usage error and 5 no tests collected.

## Reports

Render saved throughput, sweep or matrix-v02 evidence offline, without running a
bench or changing verdicts. Collections expand one level in name order. Partial
evidence is visibly marked; a written report returns 0, invalid input or unsafe
output returns 2. Output defaults to `./report.html`; use `--force` to replace it.

```sh
hfinterop report RUN [RUN ...] --out report.html
```

For large collections, use `hfinterop report @runs.txt --out report.html`, with
one run path per line (no shell quoting). Pass multiple paths as separate arguments,
not one quoted string. Bundle inputs select the latest numeric aggregate when
present, otherwise the latest report generation. A latest incomplete generation
remains marked; older incomplete generations do not taint its replacement or other
inputs. A direct report directory selects that snapshot.

`--summary` writes a one-page summary by purpose and condition class instead of
the full report, linking each entry to its evidence in a sibling full report.
`--full-report NAME` names that sibling file, by default `report-…` for a
`summary-…` output and `report.html` otherwise.
