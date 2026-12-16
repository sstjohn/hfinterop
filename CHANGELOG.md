<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Changelog

## 0.3.7

- Add shrike PACTOR-4 self-pairs to the throughput comparison. Speed levels follow the implementation; setup prepares and
  records the SL6–10 permutation cache.
- Add signum PACTOR-1/2/3 to the throughput comparison.
- Run signum, the channel and the audio converters faster with byte-identical
  results.
- Hold replay decisions to 480-sample boundaries so perturbed block sizes
  cannot move them.
- Pin shrike and Kestrel to hfmodem v0.9.1 and Besra to v0.9.0.
- Order the modem table by protocol and implementation.

## 0.3.6

Revise public guides for clearer setup and usage. Explain internal terms and
preserve the documented checks, timing rules and limits.

## 0.3.5

- Add the shrike PACTOR-1/3 kit, with PACTOR-2 pairs through the signum kit.
- Add the DavidGriffith/hf PACTOR-1 kit. Compile upstream PACTOR behavior
  unchanged, without kit-side quoting, QRT or speed-up changes.
- Add the signum PACTOR-1/2/3 kit pinned to v2.1.0, paired against shrike at
  P1/P2/P3 and hf at P1 in both caller directions, with exact-repeat receipts.
  Preserve implementation mismatches as findings.
- Pin shrike, Kestrel and Besra to hfmodem v0.8.4. Accept hfmodem's own
  in-tree build products during shrike setup.
- Fix signum emission suspension so native calls resume at sample completion
  with their context and completion results retained.

- Finish terminal sample-clock rounds once without replaying host commands or
  admitting more throughput data; session close timing can shift by one host-processing interval.
- Add Mercury, FreeDATA and Ion HF self-pairs to the common throughput
  comparison under the same channel conditions, with explicit timing, storage
  and waveform checks. Add the Ion HF staged PCM kit for Linux ARM64.
- Add a sample-clocked Mercury runtime for native workers, waits, TX completion
  and housekeeping, with native-reference and repeated PCM replay checks.
- Add a bounded FreeDATA object queue for the common byte-stream workload.
  Track host reservations, native object admission and retirement separately.
- Apply the shared 16,384-byte host limit to every kit and top up available
  credit at every HOST stage. Supersede measurements made under the
  previous feeder policy.
- Report measured occupied bandwidth and the ideal AWGN Shannon reference
  alongside throughput. No kit is excluded for not fitting a bandwidth class.
- Use ideal rigs with zero configurable key-up settle, PTT tail and receive
  recovery. Record fixed leads in each kit's `rig` entry and retain the 50 ms
  bench latency.
- Continue single-implementation campaigns past documented channel exclusions
  when observations and cleanup remain intact. Require both passes to agree on
  exclusions, reasons, channel receipts and retained PCM and transcripts; keep
  adapter, worker, cleanup and missing-observation failures fatal.

## 0.3.4

- Add Mercury and FreeDATA self-pair kits for Linux ARM64, with pinned offline
  setup, reference checks and documented scenarios. Self-pairs test each
  implementation against itself; interoperability with another implementation
  is reported as not applicable.
- Exclude both kits from throughput comparisons because their native timing
  cannot yet be advanced in repeatable sample steps and their queue limits are
  unverified. Mercury also needs signal bandwidth and level checks;
  FreeDATA accepts whole messages rather than a bounded byte stream.
- Add a scenario inventory and an opt-in Mercury characterization planner that
  reports these exclusions.

## 0.3.3

- Add staged channel sweeps and throughput benchmarks for VerityRF, M0LTE and
  Kestrel, with pinned setup and M0LTE build support on macOS.
- Correct throughput accounting when a kit retains data for native ARQ retries.
  This corrected accounting supersedes measurements from 0.3.2 for kits
  retaining native ARQ storage.
- Fix Besra receive handling and its readiness check so incoming audio is
  processed consistently across successive blocks.
- Add propagation channels with short and long path delays, delayed echoes,
  separate conditions in each direction, and station clock offset and drift.
  Extend channel validation and offer opt-in throughput plans for these conditions.
- Keep sweep records for the full run and preserve low process priority when
  starting throughput workers. Update setup and channel guides.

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
