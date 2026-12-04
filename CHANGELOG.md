<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Changelog

## 0.3.2

- Add a throughput benchmark with a standard workload and a characterization
  preset. Compare modems fairly by occupied bandwidth and host interface, report
  verified application goodput versus signal-to-noise ratio, and estimate run
  time from measured smoke runs.
- Reorganize the README and move detailed guides into docs/.
- Fix the peer-free CI selftests so they work with an empty home and caches.
- Version 0.3.1 was not published to PyPI; 0.3.2 is the first PyPI release
  after 0.1.1.

## 0.3.1

- Add source-pinned ARDOP kits for ardopcf, ardopb, M0LTE.Ardop and Besra,
  with native reference checks, isolated stations and shared audio conversion.
- Add ARDOP pair and bandwidth negotiation plans for 200, 500, 1000 and
  2000 Hz, both callers, and explicit traffic and host-interface scenarios.
- Add shared two-way channels for clean audio, noise and fading, with frequency
  offset, drift, separate conditions in each direction and signal blackouts.
  Channel checks cover signal levels, spectra, timing and repeatable simulation.
- Add channel sweep plans that bind conditions and source records before a run.
  Keep attempts, selected outcomes, audio and other evidence under stable identities.
  Summaries distinguish delivery, protocol failures, time limits, setup errors
  and measurements that the adapter cannot supply.
- Expand the station table matrix to cover both callers, all three VARA
  bandwidths, individual table changes, and separate data and control mismatches.
- Add random-keying round trips and default-table round trips. Generate audio,
  derive tables in separate analyzer processes and compare them with the
  selected answer tables, retaining coverage and search assumptions.
- Add the VerityRF kit with pinned source archive and file hashes.
- Check exact delivery through disconnect and drain, including corrupt,
  duplicate and late bytes. Include requested analyzers in matrix completion.
- Bound pipe I/O and ARDOP transfer time; retain results and cleanup records
  through cancellation, startup errors, retries and shutdown.
- Verify retained evidence on resume and comparison, prepared toolchains,
  runtime contents and active staged builds. Remove unused worker and plugin paths.
- Package the shared NumPy baseline and installed command workflows. Document
  prerequisites, setup, command options, result fields and adapter contracts.

## 0.1.1

- Pin the vara-by-ear kit's source. `tables --corpus` compares its tables with
  hfmodem's, checking indices and bits exactly, applying float tolerances and
  retaining evidence for each table.
- Compare against hfmodem's built-in on-air generator by default;
  `--hf-reference corpus` remains available. Matching tables receive AGREE
  against this independent reference with their assumptions labelled, and
  conditional corpus derivations remain UNRESOLVED.
- Record both workers' search assumptions in table evidence and summaries.
- Add `--hf-full-scan` to select full search instead of the default restricted
  Randomize prepass.
- Report non-unit PSK phasors with cell locations before adjacent-pair
  comparisons, which also rejects alternating reciprocal gains.
- Include comparable cells from unresolved phase grids in first differences.
- Keep recordings external. Document runtime installation and optional selftest
  dependencies separately, along with corpus inputs and comparison evidence.
