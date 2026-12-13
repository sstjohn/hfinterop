<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# M0LTE staged operation

This guide prepares M0LTE.Ardop for sample-clock channel sweeps and diagnostic
throughput runs. Native-reference checks must pass for the local build before
execution.

<a id="setup-and-admission"></a>

## Setup and native-reference checks

Run `hfinterop --kit ardop setup m0lte`, followed by
`hfinterop --kit ardop fidelity m0lte --out /absolute/path/to/fresh-evidence`.
Keep the fidelity directory with the local build record. Rebuild and repeat
fidelity whenever adapter inputs, the SDK or runtime selection change.

Select `m0lte` in an `ardop1` sweep after the native-reference checks pass.
Diagnostic throughput smoke also accepts this selector; comparisons additionally
require the bandwidth, rate, feeder and calibration evidence described in
[Throughput](THROUGHPUT.md). See [staged sessions](STAGED.md) for the common
clock contract and [path timing](PROPAGATION.md) for propagation controls.

## Runtime timing and storage

macOS ARM64 uses Microsoft SDK 11.0.100, targeting net11.0, with SDK
roll-forward disabled. Linux retains SDK 10.0.107 / net10.0. The independent
reference is compiled with the candidate build record's exact SDK, framework and
package lock. Setup still requires fresh local fidelity before execution.

The generic `combined-sample-step/1` contract admits one sample-time step whose
internal order is completion, RX, host sequence, due sample delays, then native
polling. The bridge drains continuations within that order. Earlier stage and
host replies acknowledge buffering; actual parser admissions follow TIMERS.
The next event is the minimum of playback completion, sample-delay expiry and
the next absolute 480-sample polling boundary. TX pulls consume frozen PCM.

Flow observations read the native engine's outbound queue. Unacknowledged bytes
remain ARQ storage and never become host-pending credit. The adapter limits
native admission to 65,536 bytes. Native queue growth verifies each admission;
queued offers settle after TIMERS at the same sample. Encoded storage includes
native queued/current frames, bridge PCM and the native retained retry frame;
shared references may be counted twice, conservatively. A stopped sample clock
cannot retire ARQ bytes.
