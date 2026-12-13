<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# VerityRF compatibility tests

This kit exchanges generated 48 kHz PCM with VerityRF 0.1.28 at HF BW500, BW2300 and BW2750.
The adapter drives its native link runners, receiver and renderer on a sample clock.
It opens no devices or host sockets.
The fixture covers generated audio and link exchanges.
Devices, radio control, host sockets, FM and real-time deadlines are outside its scope.

## Prerequisites

Install Rust **1.90.0** first in an external directory containing `cargo/bin/cargo`,
`cargo/bin/rustc` and `rustup/`.
Set `HFMODEM_INTEROP_TOOLCHAIN` to that directory.
Setup verifies both exact tool versions and disables automatic toolchain installation.
It never downloads a bootstrap program.
Python 3.13 or later, curl and a native compiler/linker are required.

Allow network access for initial source and Cargo dependencies, or prepare verified local copies.

## Setup

```sh
hfinterop --kit verityrf setup
```

Setup verifies the archive before extraction, rejects unsafe or duplicate
archive entries, and verifies every source file before and after compilation.
The adapter uses a separate copied tree through `matrix_native.py`. The original
inventory remains unchanged. Cargo builds with one job and `--locked`; registry
inputs are bound to the shipped lock's checksums. Audio backend features and the
upstream radio-control build are disabled, so no helper source downloads run. A
failed build preserves the previous build record, binary and staged tree.

For offline source provisioning, retain the entire verified source directory and run:

```sh
hfinterop --kit verityrf setup --source-copy /absolute/path/to/verified-source
```

The source copy must contain exactly the pinned files. Setup rejects changed, extra or missing files.
Setup also rejects symbolic links and special files.
Cargo dependencies must already be cached for an offline build.
Only explicit setup can fetch sources or dependencies; tests and pair runs validate prepared receipts.

The default cache is `${XDG_CACHE_HOME:-$HOME/.cache}/hfmodem/verityrf-interop/<workspace-id>`.
`HFMODEM_INTEROP_CACHE` selects a parent with a separate `verityrf/` subdirectory.
`HFMODEM_INTEROP_PYTHON` selects the harness interpreter.
Runtime validation checks the original source inventory, adapter inputs, staged source inventory and binary hash.

## Run

Before the Kestrel pair, complete its [prerequisites](../kestrel/README.md#prerequisites).
Complete [Kestrel setup](../kestrel/README.md#setup). Use a fresh output path.

```sh
hfinterop --kit verityrf control --out /tmp/verityrf-control
hfinterop pair --a verityrf --b kestrel --out /tmp/verityrf-kestrel --keep-going
```

The default pair covers both callers and all three bandwidths, exact bytes in
both directions and orderly close. Commands request nice 19, single-threaded
numerics and one Rayon worker.

## Read the result

Open `summary.txt`. Inspect `result.json`, the traces and the source/build identities.
See [session results](../docs/RESULTS.md#session-and-matrix-checks) for checks and exit conditions.
The fixture records selected built-in tables, actual payload levels and the source profile.
Keep the complete result directory when reporting a failure.

## Selftests

Keep the [shared Python environment](../README.md#install) active.
Install the selftest dependencies:

```sh
python -m pip install 'hfinterop[test]'
```

Run the checks that require no prepared implementations:

```sh
hfinterop --kit verityrf selftest -q -k peer_free
```

## Adapter and limits

This adapter supports staged channel sweeps and diagnostic throughput smoke;
see [sweep station eligibility](../CHANNELS.md#eligible-stations).
Its native hearing wait combines sample arrival with a sample-time timeout in
one RX continuation. A parked wait runs no work and reports its deadline through
the barrier, under the generic `sample-arrival-or-timeout/1` capability.
No wall-clock progress is used for protocol timing.

Throughput observations come from the native link machine's published queue,
acknowledged position and framed/resend prefix, extended read-only in the
disposable source copy. Unframed host-pending bytes and retained ARQ bytes are
reported separately. Native queue growth verifies each admission, including host
inputs while a transmission is parked. The observed framed prefix remains ARQ
storage through smaller retries until native acknowledgement retires it; a retry
does not return bytes to host-pending credit. The adapter bounds their combined
storage at 64 KiB and reports retained native byte buffers and rendered PCM
against a separate 64 MiB allowance. Throughput uses compression OFF. These are
bench capabilities; devices, host sockets and real-time operation remain outside
this interface.

The simulated VerityRF receiver starts with three seconds of deterministic noise and retains that floor under incoming PCM
(uniform amplitude ±0.0002, approximately -79 dBFS RMS, LCG seed `0x12345678`).
The fixture uses percentile-floor input mode with the native onset constants.
The adapter advances only when input samples arrive.

Matrix payload pins apply only after acquisition, at packet construction and receive geometry.
Coding, modulation, decoding and protocol timers remain native.
An observed fallback invalidates a requested-level cell as a harness error.
The matrix fixture selects built-in baselines and payload levels; other selections report N/A.

## Source and licence

[source.json](source.json) pins the 0.1.28 source archive and complete file inventory.
The archive SHA-256 is
`e8390d010ef9812feb0e29fcb36bb212b73aad8d3fbd53cd2dcbacd14fd812f1`.
Setup tries `https://modem.verityrf.com/0.1.28/verityrf-source.tar.gz`, then
`https://modem.verityrf.com/latest/verityrf-source.tar.gz` if the first returns 404 or 410.
Either download must match the pinned hash.
Different bytes stop setup, with the expected version and SHA-256 in the error.
Preserve a verified source copy for offline reuse.

The source manifests declare GPL-3.0-or-later.
Setup retains the full licence in the external verified source copy.
No implementation source, generated tables, recordings or binaries ship with hfinterop.
