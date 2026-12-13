<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Signum PACTOR conformance

This kit tests signum against Shrike and hf using generated audio. Failed
connects, unexpected bytes, missed changes of direction and unconfirmed closes
remain findings. The kit does not correct payloads, remove identification or
greeting text, alter protocol timers, or retry host commands.

Signum is pinned to v2.1.0, `6a6f4fa77df1bcacc52806b36e48c52b9058c802`
([source](https://github.com/jfrancis42/signum)), GPL-3.0-or-later. Shrike uses
only hfmodem v0.8.4, `7c48240ab695638db949e4e065a517be85b948ab`. The hf
peer uses `f542c17fd2991188f3db1f0cb420844e063342d8`. No other hfmodem
version is accepted.

## Build

Linux ARM64 needs Python 3.13, GCC/G++ 14, make, ALSA development headers,
libopus, zlib and liblzma. Install the harness's `signum` and `test` extras.
Shrike additionally needs its pinned checkout, matching Python packages and
Rust; follow [its setup instructions](../shrike/README.md). Use a private
checkout and cache for all builds.

```sh
export HFMODEM_TREE=/absolute/private/hfmodem-v0.8.4
export HFMODEM_INTEROP_CACHE=/absolute/private/kit-cache
hfinterop --kit shrike setup
hfinterop --kit signum setup /absolute/signum-clone --decode-threads 4
hfinterop --kit signum setup /absolute/signum-clone --decode-threads 0
hfinterop --kit hf setup /absolute/hf-clone
hfinterop --kit signum selftest -q
```

After both builds, `HFINTEROP_SIGNUM_NATIVE=1 hfinterop --kit signum selftest
-q` also checks each compiled bridge's settings and FIFO periods, and compares
P2 control/data/entry/break-in transmitted PCM and completion results with the
pinned synchronous native renderers. These checks do not establish correct P2
receive window scheduling or link behavior.

Setup extracts immutable Git archives into new output directories. Signum's
headless executable and the sample adapter link the same upstream objects, with
`NO_SETCAP=1`, the frontend stub and encryption disabled. No third-party source
file is changed. Rebuilds require a fresh cache. Both executables, compiler,
source selection, adapter inputs and numerical dependencies are recorded.

Signum's hf pairs use the hf kit's standard `hfkernel`, build record and
staged endpoint settings. The hf build compiles upstream `fsk/pactor.c`
directly with the kit's I/O and sample-clock adapters. `signum setup-hf` also
invokes the hf kit's setup and writes to the same hf cache.

## Clock and host interface

JHOST4 gives binary data, connect, `%O` changeover, `%I` break-in and `D`
disconnect through signum's unchanged host parser. The adapter replaces the
external pty transport with an acknowledged byte pipe, so the parser accepts
each command at a known sample. TCP host interfaces also change automatic
turn-taking policy; they are not used here. Native default greetings and peer
markers remain enabled. `MOde 0` selects uncompressed data; `LIsten 0` disables
the background monitor of unrelated contacts, without disabling addressed calls.

Each native tick uses the previous received sample, as in signum's FIFO loop.
The 48 kHz scheduler freezes five bus samples at a time. `CoreImpl::service`
runs after each 24 native samples, with host input accepted every 120 bus
samples. The scheduler never supplies future received samples. It uses no
wall-clock pacing or wall-clock protocol deadlines. Wall watchdogs only report
incomplete infrastructure runs. This fine cadence favors timing fidelity over
execution speed.

Conversion uses the hf kit's pinned 385-tap, 3600 Hz low-pass filter with a
ratio of five and int16 rounding. Each direction adds 192 bus samples of
filter delay. It is causal, with no delay removal or timing compensation.
Native TX uses `sample / 32768`, preserving signum's configured amplitude;
Shrike and hf retain their own recorded calibration policies.

As in signum's simplex simulator, emitted amplitude determines keying and
mutes reception during a burst. The adapter applies threshold 500 and a 20 ms
hang per native sample, independently of IPC block sizes. It does not use the
PTT flag to fill silent inter-burst gaps. Both pre-mute bus RX and actual
native RX are retained.

<a id="p2-surface"></a>

## Experimental P2 interface

The release's native sample-clock runtime accepts P1 and P3 only. This kit
explicitly selects the native `pactor2_only` option and ceiling 2, routes
received P2 PCM through the native control and packet readers, and suspends the
native synchronous P2 transmitter at its emission boundary until sample
completion. It records emitted reply geometry where the device driver normally
would. The native renderers, field layouts, control words and ARQ logic remain
intact. The native P2 transmit ladder stops at SL3; its receiver also has an SL4
rung.

This **experimental P2 adapter has no established timing or link fidelity**.
Its recorded interface name is
`p2-native-sample-seam-v1`. Both caller directions run. The known P2 defect is
recorded as an expected finding for the selected caller. It never causes a test
to be skipped or passed, and cannot excuse an adapter failure. P1/P3 retain
Shrike's native interfaces. P3 retains its fixed decoder work setting,
`p3-fixed-work-v1`: 24 acquisition attempts and 28 projected-search phases.

## Pairs and evidence

```sh
hfinterop --kit signum pair --peer shrike --protocol pactor2 --caller signum --out /fresh/p2
hfinterop --kit signum pair --peer hf --protocol pactor1 --caller hf --out /fresh/hf
hfinterop --kit signum matrix --out /fresh/all --scenarios baseline speed-down irs-close
hfinterop --kit signum compare /fresh/first /fresh/second
```

The matrix runs eight pair/caller selections per scenario, each twice. Repeat
with `--decode-threads 0` for the synchronous decode setting. The four-worker
build and synchronous build both use `SIGNUM_COMPUTE_THREADS=0` and no worker
real-time priority. Native worker determinism has **not been established** by
evidence shipped with the kit; the repeat commands measure it on the selected
build. A repeated failure to connect cannot establish decoder determinism in
modes never reached.

Each connected run offers the byte alphabet in both directions, asks for
changeover, sends a further payload through break-in, and requests QRT. The
`irs-close` case requests QRT from the other station. The `speed-down` case
blanks the caller's direction at bus samples 780000..1080000 by default;
`--blackout START END` selects another explicit window. These are test inputs,
not recovery actions. Baseline and IRS-close use the identity channel;
speed-down uses the shared filtered control channel with noise disabled. Both
have the shared 2400-sample first-path delay. Full channel specifications,
endpoint calibration and rig settings appear in the run records. An unreachable
phase is reported explicitly.

`receipt.json` (`hfinterop.signum-pair/1`) contains pins, settings, host commands,
raw expected/delivered bytes, phase coverage, native states, speed observations,
expected-finding context and evidence coordinates. `trace.json` and
`events.jsonl` retain native and host observations. Directional TX and heard
PCM are f64le at 48 kHz; signum also retains s16le native input/output at
9600 Hz. `adapter.log` contains native packet/control diagnostics with sample
stamps. Each finding references trace indices and PCM sample ranges; that
observation boundary alone does not establish which implementation caused it.

Repeats compare the entire protocol record, the trace and actual PCM file
hashes. `evidence.json` additionally hashes diagnostics and process records;
those contain process identities and diagnostic compute durations and are
outside bit-identical protocol comparison. No received bytes are removed
before the exactness check.

Pair exit codes: 0 has no findings, 1 records protocol findings, 2 records an
infrastructure failure. Matrix exit 0 means all selected observations repeated
identically with healthy infrastructure, even if they expose incompatibilities;
inspect every case's outcome. Missing files, corrupt PCM and identical adapter
failures cannot produce a successful repeat verdict. The kit does not establish
eligibility for the common throughput comparison or channel sweeps.
