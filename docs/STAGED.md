<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Staged sessions

Staged sessions advance both stations on a shared sample clock. Use them to run
repeatable channel sweeps and throughput tests with generated audio. Prepare
every selected kit and retain current native-reference evidence for ARDOP. The
[sweep guide](../CHANNELS.md) shows how to plan and run cases at an explicit
bandwidth through clean and fading controls. [Path timing and station
clocks](PROPAGATION.md) adds physical delay, long paths, independent echo and
ppm clock settings. [Throughput](THROUGHPUT.md) describes diagnostic smoke runs
and the checks required for comparisons. Keep generated measurements, audio and
reports outside the installed sources.

[Kestrel](../kestrel/README.md) uses the pinned hfmodem
`7c48240ab695638db949e4e065a517be85b948ab` sample-clock runtime. Its sweep
adapter retains the per-burst 0.12 RMS calibration.
[VerityRF](../verityrf/README.md) pauses receive waits until RX boundaries.
[M0LTE](M0LTE-STAGED.md) buffers stages and processes native inputs in TIMERS,
with platform-specific SDK pins.

[Shrike](../shrike/README.md) exposes normal P1 and P1-to-P3 core sessions.
P3 records its fixed decoder work setting as `p3-fixed-work-v1` in the common
report. Native continuations at the same sample run in bounded, ordered rounds.
Draining acknowledged close and P1 late idle-close have separate scenarios and
outcomes.

[Signum](../signum/README.md) has a separate PACTOR conformance matrix with
native JHOST4 control, a 9600 Hz FIFO cadence and retained PCM. Its Shrike P2
interface is experimental. Findings remain visible. Establishing decoder
determinism requires repeated records and PCM for paths actually exercised.

## Sample order and waits

Session sweeps record their timing contract as `staged-sample/1`: a frozen TX
pull followed by completion, TX completion, RX, queued host work and timers at
explicit sample boundaries. A native sample wait pauses its continuation and
reports the next sample or timeout boundary. Receive processing resumes only
when the required samples have arrived. Both endpoints consume the interval
before terminal teardown. A combined native step records its fixed internal
order and separates buffered host offers from input accepted by the native
parser.

A cooperative native runtime can retain worker stacks across sample waits
rather than reconstruct protocol state in the harness. Condition signals, mutex
ownership and timeout expiration must remain distinct; a signalled waiter
reacquires its mutex before continuing. RX workers run only when received
samples are supplied. Playback waits complete before RX, and protocol deadlines
run after host work. Frozen TX and barrier observations do not dispatch
continuations. Resource exhaustion or a blocking service outside the runtime's
control fails the candidate; it cannot report that all due work is complete.
A separate candidate build and replay record do not by themselves establish
native timing fidelity or eligibility for throughput comparisons.

## Queue accounting

Throughput accounting separates unframed host bytes from native ARQ storage.
A smaller retry retains ownership of every previously framed byte until native
ACK or explicit release removes it. Offers count only after the native code
accepts them. Reading frozen queue state cannot advance the sample clock or
retire bytes.
