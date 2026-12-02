<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Changelog

## 0.1.1

- Add the pinned vara-by-ear kit and `tables --corpus` comparison against
  hfmodem, with exact index/bit checks, float tolerances and per-table evidence.
- Record either worker's recovery assumptions in table evidence and summaries;
  keep conditional corpus derivations UNRESOLVED and label matching peer tables
  AGREE against the independent generator reference; expose `--hf-full-scan`
  alongside the default restricted Randomize prepass.
- Reject non-unit PSK phasors with their cell locations before comparing
  adjacent-pair products, including alternating reciprocal gains.
- Default table comparisons to hfmodem's built-in on-air generator; keep
  `--hf-reference corpus` and report first differing entries, including
  diagnostics for comparable cells of unresolved phase grids.
- Keep recordings external and distinguish runtime installation from the
  optional selftest dependencies.
- Document the upstream lessons' frame coverage, missing independent table
  inputs and the requirements for a known-answer fixture.
