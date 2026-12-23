<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# VARA sessions

VARA session tests run two prepared station kits against each other over a
simulated cable and check what each side delivered. Prepare each kit with its
own setup command first; the [kit list](KITS.md#kits-and-pins) links every kit
guide.

## pair

`hfinterop pair --a X --b Y` checks any two of the seven VARA station
implementations in [Kits and pins](KITS.md#kits-and-pins), in either order.
Within a kit, `pair --with Y` makes that kit A and Y B. Pair runs use
implementations already prepared by each kit's own setup command and never
fetch or build them. For two stations of the same implementation, use that
kit's `control` command. xara-streisand and XaraNext have none; run their
self-pairs as a [sweep](../CHANNELS.md#create-a-session-plan).

Repeat `--bw` to select bandwidths, and use `--caller` to choose the calling
station. [Pair settings](#pair-settings) and
[Execution settings](ENVIRONMENT.md#execution-settings) give the defaults, and
[Session and matrix checks](RESULTS.md#session-and-matrix-checks) the delivery
and host-interface requirements.

`summary.txt` lists each outcome. The output directory also holds
`result.json`, per-case JSON, traces and implementation logs, and
`--record-audio` adds directional PCM16 WAV files. Provenance records the
implementation, adapter, harness and runtime versions, hashes and source
identity. `--keep-going` finishes the remaining cases after a failure and
still exits with the failing status. When reporting a failure, include the
whole output directory.

### Pair settings

Shared VARA pairs run over clean 48 kHz PCM with a 50 ms delay in each
direction. By default a pair covers BW500, BW2300 and BW2750, with each station
taking a turn as caller. A and B stay fixed when the caller changes. Numbered
data levels identify protocol modes; RMS and dBFS describe signal level.

## matrix-v02

`hfinterop matrix-v02 --out RUN` checks the nonstandard station table matrix:
self-controls, both callers, three bandwidths, component variants, isolated
data and control mismatches, and bounded combined mismatches. `--pair A,B`,
`--bw`, `--kind` and `--component` restrict a diagnostic run, which then cannot
establish a complete matrix pass. `--analyzers` adds producer/analyzer cells.
Nonstandard table cells use `compare_v02`, built-in baseline rows check payload
delivery at recorded levels, and selections outside a fixture report N/A. The
run requires a fresh output directory.

[Table checks](TABLES.md) explains the tables the matrix varies, and
[Session and matrix checks](RESULTS.md#session-and-matrix-checks) defines the
matrix pass flags.
