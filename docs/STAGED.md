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
`25afb703399a4584da47f91bdf4524eda72ac887` staged runtime. Its sweep adapter
retains the per-burst 0.12 RMS calibration.
[VerityRF](../verityrf/README.md) exposes parked hearing waits at RX boundaries.
[M0LTE](M0LTE-STAGED.md) buffers stages and settles native admissions in TIMERS,
with platform-specific SDK pins.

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
