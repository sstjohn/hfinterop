<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# vara-by-ear table agreement

This kit compares vara-by-ear tables from recordings with hfmodem's built-in on-air table generator.
It tests table agreement independently of session delivery.
No recordings ship with hfinterop or this kit.

## Prerequisites

1. Prepare the [shared Python environment](../README.md#install).
2. Allow network access for setup.
3. Supply received audio as a WAV/FLAC file or a directory containing those files.

The pinned hfmodem source supplies the required APIs.
`HFMODEM_TREE` optionally selects a checkout.
`HFMODEM_INTEROP_PYTHON` selects the harness Python.
The prepared implementation uses a separate environment.

## Setup

```sh
hfinterop --kit vara-by-ear setup
```

Setup downloads only decoder source and licence files.
It verifies their SHA-256 hashes and installs pinned numerical dependencies in an external cache.
Table runs do not fetch or install files.

## Run

1. Use WAV or FLAC audio with the signal to analyze in the first channel.
2. Center the signal on 1500 Hz.
3. Include repeated BW500 frames at data level 1.
4. Include repeated frames at data level 2 or 3.
5. Select a fresh output directory.
6. Run the comparison:

   ```sh
   nice -n 19 hfinterop tables --corpus /path/to/recordings --bw 500 \
     --out /tmp/table-agreement
   ```

`--corpus` searches directories recursively.
It reads inputs in place.
The run records each audio file's path and SHA-256.
Too little usable audio leaves tables unresolved and causes failure.

The default `--hf-tables generator` builds hfmodem's own on-air parameters.
It does not read audio or take states from vara-by-ear.
`--hf-tables corpus` derives hfmodem's tables from the same sorted recordings.
This mode requires hfmodem-compatible receiver sidecars or station session metadata beside the original recordings.
Each requested bandwidth needs supporting recordings in corpus mode.

`--bw` selects the bandwidth and its set of data levels:

| Bandwidth | Levels |
| --- | --- |
| 500 Hz | 1–13 |
| 2300 Hz | 1–16 |
| 2750 Hz | 1–17 |

Repeat `--bw` to select multiple bandwidths.
The default selects all three.
Each worker has a `--timeout` in seconds, with a default of 1800.
Runs request nice 19 and one numerical/Numba thread.

Selftests require the `test` extra without setup or recordings:

```sh
python -m pip install 'hfinterop[test]'
nice -n 19 hfinterop --kit vara-by-ear selftest -q -k peer_free
```

## Read the result

The comparison covers channel and turbo interleavers, hop bases, pilot indices and values, marker positions, and 31,376 whitening bits.
It also covers complete PSK and OFDM phasor grids.
It excludes control codebooks, CQ and text dictionaries.
Agreement applies to reported tables.
It does not establish that every cell or high-level frame occurs in the recordings.

Unknown cells contain nonfinite values. The comparison excludes these cells from shared coverage.
Neither worker fills them from the other worker.

### Comparison rules

Shapes, lengths, indices and bits must match exactly.
PSK comparisons use adjacent-pair products within each row.
The products are `conj(x[c]) * x[c+1]`.
A product's index identifies its left cell.
Each shared known PSK cell on both sides must first have unit magnitude within the configured tolerances.
A non-unit cell produces DISAGREE with its original location and side.
OFDM comparisons use raw phasors.
OFDM also supports absolute QAM detection.

Complex comparisons use `abs(a-b) <= atol + rtol * max(abs(a), abs(b))`.
The defaults are `--atol 1e-7` and `--rtol 1e-6`.
A phasor table agrees when all comparable entries agree.
Known/total coverage limits that agreement to known entries.
Missing tables, absent comparable entries and ambiguous results remain unresolved.
Empty outputs cannot agree.

Recovery evidence, table results and the summary record search assumptions.
A restricted search can miss the true state but cannot invent a matching one,
so a table that matches under a search assumption is a conditional AGREE,
labelled with the assumption and counted separately, and a table that differs
under one is UNRESOLVED. Corpus derivations that hfmodem itself leaves conditional remain
UNRESOLVED.
`--hf-full-scan` skips the restricted prepass in corpus mode.
Increase `--timeout` for longer searches.
A full scan does not override unresolved evidence.

### Evidence and exit status

The output contains `inputs.json`, both workers' `tables.npz`, recovery evidence and logs.
It also contains `result.json`, `summary.txt` and `first-differences.json`.
First differences include up to five entries per table with both values.
They include comparable cells from unresolved tables without changing those verdicts.
The terminal and summary separate agree (with conditional agree), disagree and unresolved counts.
They list reasons for each table and worker-failure details.
The run does not copy input audio.
Disagreements and unresolved results return nonzero.
These include missing tables, ambiguous recovery, changed inputs and worker errors.
Keep the whole output directory when reporting a result.

## Source and licence

[vara-by-ear](https://github.com/whatthebaud/vara-by-ear) is an MIT-licensed Python implementation.
The pin is `39a44cf6b509f615146f44797affc557debb9d03`.
