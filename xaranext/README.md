<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# XaraNext compatibility tests

This kit tests XaraNext 1.3 pairs through its station API with generated 48 kHz
PCM. It covers HF BW500, BW2300 and BW2750. It builds a station adapter and
upstream `xara-keygen`. The default uses built-in tables. Named keyings require
generation and verification before use. The adapter has no host server. FM, SAT
and device operation are outside this kit.

## Prerequisites

1. Install Python 3.13 or later, curl and a native compiler/linker.
2. Install Rust 1.90.0 in an external kit-toolchain directory, such as `/opt/hfinterop-rust`.
3. Put rustup proxies at `cargo/bin/cargo` and `cargo/bin/rustc`, with the toolchain under `rustup/`.
4. Set `HFMODEM_INTEROP_TOOLCHAIN` to that directory.
5. Allow network access for initial source and dependency setup.

Without an override, install the toolchain in the default cache's toolchain directory before setup.
Setup checks both exact versions before fetching source.
It disables rustup auto-install.
Unavailable versions cause a setup error.
Setup does not install Rust or download or execute a bootstrap installer.
Builds use the shipped Cargo lock and `--locked`.
`HFMODEM_INTEROP_PYTHON` selects the harness interpreter.

## Setup

```sh
hfinterop --kit xaranext setup
```

The source endpoint is
`https://anonymous.4open.science/api/repo/xara-55B2/file/<path>`.
[source.json](source.json) pins each selected file by SHA-256, including the
upstream licence and dependency lock. The inventory covers the source needed by
these binaries. Setup downloads only the listed files and validates them before
and after building. The verified copy remains under `sources/<inventory-hash>`.

### Reuse a verified source copy

For later setup without the source mirror, keep a copy of the verified source directory.

1. Copy the entire verified directory to durable local storage.
2. Use that copy for setup without the mirror:

   ```sh
   hfinterop --kit xaranext setup --source-copy /absolute/path/to/verified-source
   ```

The local copy must contain exactly the pinned files.
Setup rejects missing, extra, changed or symlinked source entries.
It does not repair or reset existing copies.
A failed setup preserves the active build receipt and binaries.
Normal runs verify source, build inputs and both binary hashes.
Install Rust before a source-copy build.
Cargo needs cached dependencies or download access.

The default cache is `${XDG_CACHE_HOME:-$HOME/.cache}/hfmodem/xaranext-interop/<workspace-id>`.
`HFMODEM_INTEROP_CACHE` selects a parent cache with an `xaranext` subdirectory.
`HFMODEM_INTEROP_TOOLCHAIN` selects the installed toolchain directory containing `cargo/` and `rustup/`.

## Run

1. Complete the [Kestrel prerequisites](../kestrel/README.md#prerequisites).
2. Complete [Kestrel setup](../kestrel/README.md#setup).
3. Run a pair with a fresh output directory:

   ```sh
   hfinterop pair --a xaranext --b kestrel --bw 500 --out /tmp/xaranext-kestrel
   ```

## Read the result

A pass requires exact payloads in both directions and orderly disconnect.
Agreement applies only to the tested versions and cases.
Results record source/build identity and the selected keying's generation receipt.
See [session results](../docs/RESULTS.md#session-and-matrix-checks) for shared verdict rules.

## Optional cases

Commands use one Cargo job in addition to the [Execution settings](../docs/ENVIRONMENT.md#execution-settings).

### Test a table mismatch

This example selects named tables at XaraNext only. The other station uses built-in tables.
Use this example to test a mismatch. Use [matrix-v02](../docs/VARA.md#matrix-v02)
to select matching tables at both stations.

1. Generate the files for a new keying name:

   ```sh
   hfinterop --kit xaranext keygen --name hfinterop-A
   ```

2. Select that prepared name for a pair:

   ```sh
   hfinterop --kit xaranext pair --with kestrel --xaranext-keying hfinterop-A \
     --bw 500 --out /tmp/xaranext-named
   ```

`keygen` invokes the pinned upstream key generator. It keeps generated HF/FM
outputs in the external cache. It verifies HF contents against XaraNext's
deterministic generator and records every output hash. The name determines the
tables and is not secret. Pairing accepts only built-in tables or a prepared
generated name. It verifies the receipt and files. It rechecks loaded HF keying
against the generator before station creation.

A pair requires matching payloads and orderly close; matrix negatives require bounded rejection.

Selftests use fake sources and processes without downloads or Rust:

```sh
python -m pip install 'hfinterop[test]'
hfinterop --kit xaranext selftest -q -k peer_free
```

## Source and licence

The binaries link station, keying, CLI and logging modules without the
device-backend application library.

The pinned source is MIT licensed, copyright (c) 2026 x0rro.
Setup retains its full `LICENSE` with the source copy.
The repository and distributions include no implementation source, generated tables, audio or binaries.
