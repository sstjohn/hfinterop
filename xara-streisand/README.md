<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# xara-streisand compatibility tests

This kit tests xara-streisand pairs through the [shared
runner](../docs/VARA.md#pair). Its station API exchanges generated 48 kHz PCM at
HF BW500, BW2300 and BW2750. It supports registration and OFF/TEXT/FILES
compression. It pairs with Kestrel, Xara, opennmsmodem and SPEEDBIRD with either
station calling. The adapter has no host-server checks. FM, SAT and native
device operation are outside this kit.

## Prerequisites

1. Install Python 3.13 or later, Git, curl and a native compiler/linker.
2. On macOS, install Xcode Command Line Tools.
3. Install Rust 1.90.0 in an external directory containing `cargo/bin/cargo`, `cargo/bin/rustc` and `rustup/`.
4. Set `HFMODEM_INTEROP_TOOLCHAIN` to that directory.
5. Allow setup access to GitHub and Cargo.

Interpreter selection follows the [shared environment rules](../docs/ENVIRONMENT.md#running-from-source).
`HFMODEM_INTEROP_PYTHON=/absolute/path/to/venv/bin/python` overrides that selection.

## Setup

```sh
hfinterop --kit xara-streisand setup
```

`setup --xara-ref HEAD` selects remote HEAD.
A tag or full SHA selects another version.
`--xara-url /absolute/path/to/mirror` selects a mirror.
Setup without overrides restores the default pin.
A failed build preserves the active build record.
Existing checkouts must be clean and match the selected commit.
Setup does not reset them.
Runs verify source identity, build-input hashes and the binary digest.

The cache is `${XDG_CACHE_HOME:-$HOME/.cache}/hfmodem/xara-streisand-interop/<source-id>`.
Downloads, the toolchain and build products remain outside the source tree.
`HFMODEM_INTEROP_CACHE` selects a parent cache with a separate subdirectory for this kit.
Absolute `HFMODEM_INTEROP_XARA_STREISAND` selects a clean matching checkout.
`HFMODEM_INTEROP_TOOLCHAIN` reuses a directory containing `cargo/` and `rustup/`.

## Run

1. Complete the [Kestrel prerequisites](../kestrel/README.md#prerequisites).
2. Complete [Kestrel setup](../kestrel/README.md#setup).
3. Run a pair with a fresh output directory:

   ```sh
   hfinterop pair --a xara-streisand --b kestrel --bw 500 \
     --keep-going --out /tmp/xara-streisand-kestrel
   ```

## Read the result

A pass requires exact payloads in both directions and orderly disconnect.
Results include traces, source/build provenance and delivery/close verdicts.
The profile is `legacy-hf` with native -5 dB drive and zero device latency.
The adapter does not load alternate tables.
Each receipt and result records the profile.
See [session results](../docs/RESULTS.md#session-and-matrix-checks) for shared verdict rules.

## Optional cases

The per-kit command selects xara-streisand as station A.
Omit `--bw` to test all three HF bandwidths:

```sh
hfinterop --kit xara-streisand pair --with xara --bw 2300 \
  --keep-going --out /tmp/xara-streisand-xara
```

Install the `test` extra. Run the selftests below.
These selftests do not download sources or use Rust:

```sh
python -m pip install 'hfinterop[test]'
hfinterop --kit xara-streisand selftest -q -k peer_free
```

Commands use one Cargo build job in addition to the [Execution settings](../docs/ENVIRONMENT.md#execution-settings).

## Source and licence

The default source is
[Tom-Neverwinter/xara-streisand](https://github.com/Tom-Neverwinter/xara-streisand).
The pin is full Git commit `b0b8a65e8528226b647735f3b453c16ce17c2c17`. Setup
verifies the commit after fetching and before making the new build active. The
kit pins Rust to 1.90.0. Cargo uses the shipped lockfile and `--locked`. The
Xara v0.1.3 kit remains a separate implementation. The kit includes no
implementation source or binaries.
