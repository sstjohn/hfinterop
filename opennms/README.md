<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# opennmsmodem compatibility tests

This kit pairs opennmsmodem with any VARA station kit, itself included, through
the [shared runner](../docs/VARA.md#pair) with generated PCM. It checks exact
payloads in both directions, orderly disconnect and each host interface. It
also compares host replies with other host-server kits. See the [shared scope](../README.md#limits) for hardware exclusions.

## Prerequisites

1. Complete the [shared installation instructions](../README.md#install).
2. Complete the [Kestrel prerequisites](../kestrel/README.md#prerequisites).
3. Keep `HFMODEM_TREE` set for the commands below.
4. Install Git, CMake 3.13 or later, zlib development files and a C11 compiler.
5. On macOS, install Xcode Command Line Tools.
6. On Debian/Ubuntu, install build-essential and zlib1g-dev.
7. Allow initial setup access to GitLab.

The kit needs no station configuration or hardware access.

## Setup

```sh
hfinterop --kit opennms setup
```

To select another revision, use `--opennms-ref`.
To select another source location, use `--opennms-url`:

```sh
hfinterop --kit opennms setup --opennms-ref main
hfinterop --kit opennms setup --opennms-url /path/to/a/local/mirror
```

Setup resolves the request to an immutable commit.
It creates a separate detached checkout and builds the adapter.
The build record gives the requested ref, resolved commit and source URL.
Ordinary runs do not fetch.
Existing checkouts must be clean and match the resolved commit.
Setup rejects dirty or different checkouts without resetting them.
A failed build preserves the previous build record and adapter.

### Cache and source paths

Sources, CMake builds, adapter binaries and the build record use
`${XDG_CACHE_HOME:-$HOME/.cache}/hfmodem/opennms-interop/<source-id>`. The
selected checkout or kit path determines the cache namespace. Every run checks
the clean implementation commit, adapter sources and binary digest against the
receipt. Moving the kit or changing adapter sources requires setup again.

| Variable | Purpose |
| --- | --- |
| `HFMODEM_TREE` | Select a complete Kestrel checkout instead of installed packages |
| `HFMODEM_INTEROP_CACHE` | Select the cache for generated files at `<path>/opennms` |
| `HFMODEM_INTEROP_OPENNMS` | Select a clean checkout matching the resolved commit |
| `HFMODEM_INTEROP_PYTHON` | Select the interpreter for check.sh |

## Run

`pair` makes opennmsmodem A and the `--with` station B; `control` runs two
opennmsmodem stations.
`--call-a` and `--call-b` set callsigns, with defaults N0CALL and N1CALL.
`--dial` sets the spelling that the caller dials.

1. Select a fresh output directory.
2. Run a pair:

   ```sh
   hfinterop --kit opennms pair --with xaranext --bw 500 --caller opennms \
     --out /tmp/hfmodem-opennms-first
   ```

## Read the result

See [session and host checks](../docs/RESULTS.md#session-and-matrix-checks) for shared requirements.
`host` sends each `HOST_COMMANDS` entry to the opennmsmodem host server and to
each `--with` station's.
It records line-for-line reply differences without judging them.

`summary.txt` lists outcomes, connect times, transfer times and receiver levels from `BITRATE` lines.
JSON retains traces for each case.
`--record-audio` records directional PCM16 WAV files at each sender.
Provenance records requested and resolved sources, adapter/harness hashes, interpreter, platform, nice value and thread caps.
A Kestrel Git checkout reports its commit and working status.
An archive reports `kestrel_source_kind = "archive"` and runtime-package content identity.
See [Execution settings](../docs/ENVIRONMENT.md#execution-settings) for priority and thread limits.
See [Pair settings](../docs/VARA.md#pair-settings) for the clean channel.

## Optional cases

```sh
# Test all three HF bandwidths with both callers and 256 bytes in each direction.
hfinterop --kit opennms pair --with speedbird --keep-going --record-audio \
  --out /tmp/hfmodem-opennms-limited

# Test high speed capability with 4096 bytes in each direction and TEXT compression.
hfinterop --kit opennms pair --with xara --registered --bytes 4096 \
  --compression TEXT --keep-going --out /tmp/hfmodem-opennms-hs

# Test the same cases between two opennmsmodem stations.
hfinterop --kit opennms control --registered --bytes 4096 \
  --keep-going --out /tmp/hfmodem-opennms-control

# Test 120 seconds of idle time with different callsigns at BW500 and BW2750.
hfinterop --kit opennms pair --with verityrf --bw 500 --bw 2750 --idle 120 \
  --call-a N0AAA --call-b N0BBB --keep-going --out /tmp/hfmodem-opennms-idle

# Test a dialled spelling that differs from the answerer's MYCALL.
hfinterop --kit opennms pair --with kestrel --bw 2300 --caller kestrel \
  --call-a N0BBB-01 --dial N0BBB-1 --out /tmp/hfmodem-opennms-ssid

# Compare replies to the same commands at each host server.
hfinterop --kit opennms host --with speedbird --with kestrel \
  --bw 500 --bw 2300 --bw 2750 --out /tmp/hfmodem-opennms-host
```

Each case configures both hosts with `VERSION`, `MYCALL`, `BWnnn`, `COMPRESSION` and `LISTEN ON`.
It connects and idles for `--idle` seconds.
It sends A→B and waits `--application-gap` seconds.
It sends B→A and waits five seconds before disconnecting from A.

```sh
hfinterop --kit opennms pair --with xara --bw 500 \
  --keep-going --out /tmp/opennms-xara-pair
```

Selftests require pytest.
Checks named `peer_free` require no setup.
The other checks require setup:

```sh
hfinterop --kit opennms selftest -q
hfinterop --kit opennms selftest -q -k peer_free
```

## Adapter and timing

`CMakeLists.txt` embeds the fetched source with its documented library build:
`add_subdirectory`, program off. It links the line-and-PCM adapter in
`src/main.c`. Commands, status lines and data cross the implementation's VARA
host server through its in-memory example network port. Host checks therefore
use the same parser as a host application. The local audio port has no drivers
because the adapter moves samples. The example system port uses the sample clock
for log limiting instead of its monotonic clock. `port/barrier.h` supplies POSIX
barriers on macOS. `peer-a.log` and `peer-b.log` retain console logs, including
engine traces.

The channel processes 480-sample blocks at 48 kHz.
Kestrel's synchronous TX occupies its sample interval and blocks its receive cadence.
The harness normalizes its output to 0.12 RMS.
opennmsmodem retains its default -5 dB drive.
A fixed station seed makes each case repeatable.
These commands use the clean channel only; impaired channels run through
[sweeps](../CHANNELS.md#eligible-stations). The [shared limits](../README.md#limits) also apply.
`host --with speedbird --with kestrel` compares all three host servers.

## Source and licence

The default source is <https://gitlab.com/nmsgroup/opennmsmodem> at commit `adeb0243d5459d22137795856cc5e57c40d18fd0`.
opennmsmodem retains its upstream MIT license in the fetched checkout.
The harness is AGPL-3.0-only.
The kit includes neither upstream source nor a prebuilt adapter.
