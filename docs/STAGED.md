<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Staged sessions

Session sweeps use `staged-sample/1`: a frozen TX pull followed by completion,
TX completion, RX, queued host work and timers at explicit sample boundaries.
A native sample wait parks its continuation and reports the next sample or
timeout boundary. RX admission releases hearing only when the required samples
have arrived. Both endpoints consume the interval before terminal teardown.
A combined native step records its fixed internal order and separates buffered
host offers from native parser admission.

[Kestrel](../kestrel/README.md) uses the pinned hfmodem
`7c48240ab695638db949e4e065a517be85b948ab` staged runtime. Its sweep adapter
retains the per-burst 0.12 RMS calibration.
[VerityRF](../verityrf/README.md) exposes parked hearing waits at RX boundaries.
[M0LTE](M0LTE-STAGED.md) buffers stages and settles native admissions in TIMERS,
with platform-specific SDK pins.

A cooperative native owner can retain worker stacks across sample waits rather
than reconstruct protocol state in the harness. Condition signals, mutex ownership
and timeout expiration must remain distinct; a signalled waiter reacquires its
mutex before continuing. RX workers run only at RX admission, playback waits
complete before RX, and protocol deadlines run after host work. Frozen TX and
barrier observations do not dispatch continuations. Resource exhaustion or an
unowned blocking service fails the candidate instead of acknowledging quiescence.
A separate candidate build and replay receipt do not by themselves establish
native timing fidelity or throughput admission.

[Shrike](../shrike/README.md) exposes normal P1 and P1-to-P3 core sessions.
P3 records `p3-fixed-work-v1` as its setting identity in the common report.
Native same-sample continuations use bounded ordered settling rounds. Draining
acknowledged close and P1 late idle-close have separate scenarios and outcomes.

[Signum](../signum/README.md) has a separate PACTOR conformance matrix with
native JHOST4 control, a 9600 Hz FIFO cadence and retained PCM. Its Shrike P2
surface is experimental. Findings remain visible, and decoder determinism
requires repeated receipts and PCM for paths actually exercised.

Throughput flow separates unframed host bytes from native ARQ storage. A smaller
retry retains ownership of every previously framed byte until native ACK or
explicit release removes it. Offers count only after native admission. Frozen
flow observations cannot advance the sample clock or retire bytes.

Prepare every selected kit and retain current fidelity evidence for ARDOP.
Use the [sweep guide](../CHANNELS.md) to plan and run cases at an explicit
bandwidth through clean and fading controls. [Path timing and station clocks](PROPAGATION.md)
adds physical delay, long paths, independent echo and ppm clock settings.
[Throughput](THROUGHPUT.md) describes diagnostic smoke and comparison admission.
Keep generated measurements, audio and reports outside the installed sources.
