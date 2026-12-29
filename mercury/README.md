<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Mercury kit

This kit tests Mercury, `mercury/1.9.28-rev0`, with generated audio, in
self-pairs and with [osprey](../osprey/README.md), and provides tools to
check a sample-clock runtime for throughput comparisons. See the
[single-implementation bench guide](../docs/SINGLE-IMPLEMENTATION.md) for pinned
setup, native-reference evidence, self-pairs over private process pipes and
reasons for unsupported operations.

The experimental sample-clock runtime is built separately with `python -m
mercury.staged_build` after ordinary setup and fidelity. It uses the same pinned
source, native parser, ARQ workers and adaptive ladder. Native waits park
continuations on the sample clock; the runtime separates frozen TX, completion,
RX, host input and timer service. Build records retain both source trees.
Run the `python -m` commands on this page from the hfinterop source root.

`python -m mercury.staged_build vectors OUTPUT` compares candidate backend PCM
and decoded bytes with the independent native reference. `python -m
mercury.replay OUTPUT` requests two deterministic PCM self-pair replays for each
configured bandwidth, perturbing endpoint order and IPC fragmentation. These are
tools for checking the candidate. They do not alone enable the common throughput
endpoint. The command that enables throughput checks current native fixtures,
executable timing regressions, flow observations and a calibrated replay before
writing a separate record of passed throughput checks.

The staged clock retains the ordinary daemon transport branches, including its
configured key-to-audio delay (10 ms by default) and RX flush/backlog policy.
Host parser and payload work runs in FIFO order in owned HOST continuations;
commands that join native workers may finish at a later sample boundary.
Replay continues after application delivery through native byte retirement,
requested disconnect and five seconds of final PCM. It requires both PTT states
off and no retained application bytes at the end. It covers a clean channel and
fixed call pair; busy/loss/retry behavior needs separate evidence. Worker exit
is process cleanup, not native shutdown equivalence.

`python -m mercury.flow_probe OUTPUT` exercises the common every-HOST feeder
against the candidate at every configured bandwidth, twice. The frozen flow
observer distinguishes Python reservations, bus ownership, successful native
ring admissions and retained carousel bytes. This held-queue probe establishes
immediate native acceptance and no release of stored bytes while the clock is
stopped; it does not certify maximum-rate saturation, encoded/PCM copy bounds or
native timing equivalence.

The candidate includes one level adjustment for each complete native
transmission, before its ordinary playback path. It preserves sample count,
silence, gaps, preambles, NAV, patterns and the adaptive ladder. Native renderer
comparisons run with the adjustment disabled and enabled. The throughput checks
measure the complete 48 kHz fixtures, including converter tails, with the common
occupied-bandwidth estimator and active-level tolerance. Settings retain their
measured maximum width; nominal bandwidth never excludes a setting.

`python -m mercury.qualification EVIDENCE_ROOT` checks the retained native
tests, flow and TX captures and writes `throughput-qualified.json` in the
private kit cache. `EVIDENCE_ROOT` holds the output of each check under a fixed
name:

| Name | Made by |
| --- | --- |
| `staged-vectors/` | `python -m mercury.staged_build vectors` |
| `mercury-round-demand/` | `python -m mercury.round_demand` |
| `native-flow/` | `python -m mercury.flow_probe` |
| `calibrated-replay/` | `python -m mercury.replay OUTPUT --calibrated` |
| `tx-reference/` | `mercury.staged_build.tx_reference(OUTPUT)`, from Python |
| `tx-fixtures/` | `python -m mercury.tx ARTIFACT REFERENCE OUTPUT` |
| `installed-green.xml`, `native-lifecycles.xml` | JUnit reports of the kit's native tests |

Each test that qualification names must appear once in its report and pass; a
skipped test fails it. The lifecycle tests drive the staged candidate and run
only with `HFINTEROP_TEST_MERCURY_STAGED=1` set, after `python -m
mercury.staged_build` on Linux ARM64:

```sh
python -m pytest tests/test_staged_mercury.py tests/test_mercury_seam_fixes.py \
  --junitxml=EVIDENCE_ROOT/installed-green.xml
HFINTEROP_TEST_MERCURY_STAGED=1 python -m pytest tests/test_mercury_seam_fixes.py \
  tests/test_mercury_admission.py -k 'tune_start_stop or partial_offer' \
  --junitxml=EVIDENCE_ROOT/native-lifecycles.xml
```

Selecting the endpoint requires this record and rechecks its
source, build-file and capture hashes. Absence keeps the paced diagnostic
interface excluded; stale evidence fails preflight. The ordinary paced self-pair
commands remain diagnostic.

`python -m mercury.campaign OUTPUT CHANNEL_VALIDATION` runs the common
`initial-single/1` plan twice. Only the first realization contributes to the
common report; the second must match application outcomes, transcript and all
four PCM streams exactly. Single-realization noisy cells remain insufficient
for the statistical precision objective. These commands write private evidence;
they do not imply that this checkout has already passed the throughput checks.
