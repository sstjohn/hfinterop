<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Mercury kit

See the [single-implementation bench guide](../docs/SINGLE-IMPLEMENTATION.md)
for pinned setup, native-reference evidence, IPC self-pairs and capability reasons.

The experimental sample owner is built separately with
`python -m mercury.staged_build` after ordinary setup and fidelity. It uses the
same pinned source, native parser, ARQ workers and adaptive ladder. Native waits
park continuations on the sample clock; the owner separates frozen TX, completion,
RX, host admission and timer service. Build receipts retain both source trees.

`python -m mercury.staged_build vectors OUTPUT` compares candidate backend PCM
and decoded bytes with the independent native reference. `python -m mercury.replay
OUTPUT` requests two deterministic PCM self-pair replays for each configured
bandwidth, perturbing endpoint order and IPC fragmentation. These are candidate
qualification tools. They do not alone enable the common throughput endpoint.
The explicit admission command checks current native fixtures, executable timing
regressions, flow observations and a calibrated replay before writing a separate
throughput qualification receipt.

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
inline admission and stopped retirement only; it does not certify maximum-rate
saturation, encoded/PCM copy bounds or native timing equivalence.

The candidate includes a scalar level adjustment at each complete native keydown,
before its ordinary playback path. It preserves sample count, silence, gaps,
preambles, NAV, patterns and the adaptive ladder. Native renderer comparisons
run with the adjustment disabled and enabled. Admission measures the complete
48 kHz fixtures, including converter tails, with the common occupied-bandwidth
estimator and active-level tolerance. Settings retain their measured maximum
width; nominal bandwidth never excludes a setting.

`python -m mercury.qualification EVIDENCE_ROOT` checks the retained native tests,
flow and TX captures and writes `throughput-qualified.json` in the private kit
cache. Resolution requires this receipt and rechecks its source, artifact and
capture hashes. Absence keeps the paced diagnostic surface excluded; stale
proof fails preflight. The ordinary paced self-pair commands remain diagnostic.

`python -m mercury.campaign OUTPUT CHANNEL_VALIDATION` runs the common
`initial-single/1` plan twice. Only the first realization contributes to the
common report; the second must match application outcomes, transcript and all
four PCM streams exactly. Single-realization noisy cells remain insufficient
for the statistical precision objective. These commands write private evidence;
they do not imply that qualification has already passed on this checkout.
