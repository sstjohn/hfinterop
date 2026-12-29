<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Kestrel compatibility tests

This kit tests Kestrel against other implementations through the [shared pair
command](../docs/VARA.md#pair). It also provides a control that pairs two
Kestrel stations.

## Prerequisites

1. Prepare the [shared Python environment](../README.md#install).
2. Obtain a checkout at tag `v0.10.3`.
3. Set `HFMODEM_TREE` to the absolute path of that checkout.

The kit verifies the commit and records runtime hashes. `HEAD` must be the
tag's commit, and `git status` must list nothing, tracked or untracked, under
`packages/<name>/<name>/` or `packages/<name>/pyproject.toml` for `hfmodem`,
`hfhost` and `creance`. Build output there, such as an in-place
`_dsp.abi3.so`, refuses the checkout unless Git ignores it.

## Setup

```sh
hfinterop --kit kestrel setup
```

Initial setup needs access to the Python Package Index. Setup stores the build
record at `${XDG_CACHE_HOME:-$HOME/.cache}/hfmodem/kestrel-interop/<source-id>`.
The selected checkout or kit path determines the cache namespace.
`HFMODEM_INTEROP_CACHE` selects a parent cache with a `kestrel` subdirectory.
Moving the kit or changing the selected runtime requires setup again.

## Run

The session adapter below does not take part in staged sweeps; Kestrel joins those through its separate [staged adapter](#optional-cases). See [sweep station eligibility](../CHANNELS.md#eligible-stations).

1. Select a fresh output directory.
2. Run a control case:

   ```sh
   hfinterop --kit kestrel control --bw 500 --caller a \
     --out /tmp/hfmodem-kestrel-first
   ```

## Read the result

Each control checks exact payloads in both directions, both host interfaces and orderly disconnect.
Results contain JSON, summaries, traces, source identity and harness hashes.
See [session results](../docs/RESULTS.md#session-and-matrix-checks) for verdicts and output files.
See [Execution settings](../docs/ENVIRONMENT.md#execution-settings) for priority and thread limits. See [Pair settings](../docs/VARA.md#pair-settings) for the channel.

## Optional cases

Controls default to all three HF bandwidths and both callers: six cases.
A and B are Kestrel stations.
Caller labels are `a` and `b`.

```sh
hfinterop --kit kestrel control --keep-going --out /tmp/kestrel-control
hfinterop --kit kestrel control --registered --bytes 4096 --compression TEXT \
  --keep-going --out /tmp/kestrel-control-text
```

```sh
hfinterop --kit opennms setup
hfinterop --kit kestrel pair --with opennms --bw 500 \
  --keep-going --out /tmp/kestrel-opennms-pair
```

Selftests require pytest.
Checks named `peer_free` require no setup:

```sh
hfinterop --kit kestrel selftest -q
hfinterop --kit kestrel selftest -q -k peer_free
```

The common sample-driven sweep uses hfmodem's native `StagedHostRuntime`,
launched through `staged.py`. The native API's PCM cannot be changed and is
unscaled; the sweep adapter retains the existing per-burst 0.12 RMS calibration.
Completion, RX, queued host work and timers have separate processing stages. The
ordinary control and pair commands retain their existing real-time adapter.
After preparing both Kestrel and [XaraNext](../xaranext/README.md), plan
`kestrel/staged-smoke.toml` with the shared `sweep plan` command and run it with
a matching channel-validation receipt. It exercises native Kestrel self-pairs
and XaraNext pairs at 500 Hz, in both caller roles, 257 bytes in each direction
and close, through identity and Watterson-good channels. Both controls use the
same quarter receive gain to leave fading headroom. Throughput observations
require compression OFF. They count deferred native host commands, queued
original bytes and retained ARQ separately. Native ACK/discard retires ARQ; a
smaller retry never returns those bytes to host-pending credit.

## Source and licence

[Kestrel source](https://github.com/sstjohn/hfmodem) retains its upstream license in its distribution.
The kit includes no implementation source.
The harness is AGPL-3.0-only.
