<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# SPEEDBIRD compatibility tests

This kit tests Kestrel/SPEEDBIRD sessions with generated PCM.
It checks exact payloads in both directions, orderly disconnect and both host interfaces.
It also pairs SPEEDBIRD with other implementations through the [shared runner](../docs/VARA.md#pair).

## Prerequisites

1. Complete the [shared installation instructions](../README.md#install).
2. Complete the [Kestrel prerequisites](../kestrel/README.md#prerequisites).
3. Keep `HFMODEM_TREE` set for the commands below.
4. Allow initial setup access to speedbird.io and the Python Package Index.

The kit needs no station configuration or hardware access.

## Setup

```sh
hfinterop --kit speedbird setup
```

Setup pins a source archive by URL and SHA-256:

```
https://speedbird.io/downloads/files/SPEEDBIRD-EXP-src-0.1.18+20261129.150400.zip
sha256 9c0a86f1405c5af2bb0ff1e6d8cf192dbf43eb93f9a066cb383a05b59d39a979
```

Another downloaded or local archive requires its own digest:

```sh
hfinterop --kit speedbird setup \
  --speedbird-url /path/to/SPEEDBIRD-EXP-src-VERSION.zip --speedbird-sha256 HEX
```

Setup discards downloads with a different digest.
It unpacks each archive once into a directory named by its digest.
Setup verifies extracted bytes against the pinned archive before importing source.
Every run checks that directory file for file against the archive.
Runs reject changed trees without resetting them.
The modem runs from `code/libs/speedbird-python/src`, as its README specifies.

The kit installs SPEEDBIRD's numerical stack in a separate virtual environment.
Setup installs pinned versions `numpy==2.5.2`, `scipy==1.18.1`, `numba==0.68.1`
and `llvmlite==0.50.0`. The build record lists every installed package and a
hash of the runtime files. Before each run, validation queries the isolated
interpreter and verifies the pinned package contents.

Downloads, unpacked source, the environment, numba's cache and the build record
use `${XDG_CACHE_HOME:-$HOME/.cache}/hfmodem/speedbird-interop/<source-id>`. The
selected checkout or kit path determines the cache namespace.
`HFMODEM_INTEROP_CACHE` selects a parent cache with a `speedbird` subdirectory. Moving the kit or
changing the adapter requires setup again. See [shared environment
selection](../docs/ENVIRONMENT.md#running-from-source) for `HFMODEM_TREE` and interpreter selection.

## Run

1. Select a fresh output directory.
2. Run a session:

   ```sh
   hfinterop --kit speedbird session --bw 500 --caller kestrel \
     --out /tmp/hfmodem-speedbird-first
   ```

## Read the result

Cases use the shared `interop_sessions.py` checks and summaries.
See [shared session results](../docs/RESULTS.md#session-and-matrix-checks) for host checks, verdicts and output files.
Xara pairs check payloads and link state without Xara host lines.
Provenance records the archive URL, digest, version and unpacked-tree digest.
It also records interpreter, packages, adapter/harness hashes and Kestrel source identity.

## Optional cases

```sh
# Test all three HF bandwidths with both callers and 256 bytes in each direction.
hfinterop --kit speedbird session --keep-going --out /tmp/sb-limited

# Test 60 seconds of idle time and three seconds before B answers.
hfinterop --kit speedbird session --idle 60 --application-gap 3 \
  --keep-going --out /tmp/sb-idle

# Test high speed capability with 4096 bytes in each direction and TEXT compression.
hfinterop --kit speedbird session --registered --bytes 4096 \
  --compression TEXT --keep-going --out /tmp/sb-hs

# Test callsigns with CRC high bytes 0x14 and 0x00.
hfinterop --kit speedbird session --call-a K0ABS --call-b K0AOD \
  --keep-going --out /tmp/sb-calls
# Test letter SSIDs.
hfinterop --kit speedbird session --call-a KD9ABC-R --call-b N1XYZ-T \
  --keep-going --out /tmp/sb-ssid

# Compare replies from Kestrel, SPEEDBIRD and opennmsmodem to the same host commands.
hfinterop --kit speedbird host --bw 500 --bw 2300 --bw 2750 \
  --with opennms --out /tmp/sb-host

# Test two SPEEDBIRD stations.
hfinterop --kit speedbird control --keep-going --out /tmp/sb-control
# Test other implementations.
hfinterop --kit speedbird pair --with opennms --keep-going --out /tmp/sb-opennms
hfinterop --kit speedbird pair --with xara --keep-going --out /tmp/sb-xara
hfinterop --kit speedbird pair --with kestrel --bw 500 \
  --keep-going --out /tmp/speedbird-kestrel-pair
```

A is Kestrel in sessions.
A defaults to SPEEDBIRD in controls and pairs.
B is SPEEDBIRD except in a pair, where B is the other implementation.
Session caller labels are `kestrel` and `speedbird`.
Control caller labels are `a` and `b`.
Pair caller labels are `speedbird` and the other kit's name.
`pair` and `host --with opennms` require the other kit's setup first.
See the [opennmsmodem](../opennms/README.md) and [Xara](../xara/README.md) kits.
A run validates every selected kit.

Selftests require pytest.
Checks named `peer_free` require no setup:

```sh
hfinterop --kit speedbird selftest -q
hfinterop --kit speedbird selftest -q -k peer_free
```

## Adapter and scope

`adapter.py` runs in SPEEDBIRD's environment with `python -I -B`. Kestrel
environment variables do not reach that process. The adapter does not write
bytecode into the source tree. Numba compilation uses the kit cache. The adapter
builds SPEEDBIRD's `Station` and `Tnc` with default -5 dB drive and a fixed
seed. It binds the host server to two system-selected loopback ports. The
adapter is the only client of these two ports. Every command, status line and
payload byte crosses SPEEDBIRD's host server and parser. Harness `STEP` requests
clock audio in 480-sample blocks. The protocol for text lines and audio samples
matches the opennmsmodem adapter. `peer-a.log` and `peer-b.log` retain SPEEDBIRD
logs, including engine traces.

[Execution settings](../docs/ENVIRONMENT.md#execution-settings) apply in the SPEEDBIRD environment too.
The channel matches opennmsmodem's clean 48 kHz, 480-sample-block channel with 50 ms delay in each direction.
These commands use the clean channel only; impaired channels run through
[sweeps](../CHANNELS.md#eligible-stations). The kit excludes SPEEDBIRD's own protocol in addition to
the [shared limits](../README.md#limits).

## Source and licence

The [SPEEDBIRD source archive](https://speedbird.io/) retains its upstream MIT license.
The harness is AGPL-3.0-only.
The kit includes neither the archive nor its environment.
