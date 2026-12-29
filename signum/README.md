<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Signum PACTOR pairs

This kit pairs signum with Shrike and hf using generated audio. Failed
connects, unexpected bytes, missed changes of direction and unconfirmed closes
remain findings. The kit does not correct payloads, remove identification or
greeting text, alter protocol timers, or retry host commands.

Signum is pinned to v2.1.0, `6a6f4fa77df1bcacc52806b36e48c52b9058c802`
([source](https://github.com/jfrancis42/signum)), GPL-3.0-or-later. Shrike uses
only hfmodem tag `v0.10.3`. The hf
peer uses `f542c17fd2991188f3db1f0cb420844e063342d8`. No other hfmodem
version is accepted.

## Build

Linux ARM64 needs Python 3.13, GCC/G++ 14, make, ALSA development headers,
libopus, zlib and liblzma. Install the harness's `signum` and `test` extras.
Shrike additionally needs its pinned checkout, matching Python packages and
Rust; follow [its setup instructions](../shrike/README.md). Use a private
checkout and cache for all builds.

```sh
export HFMODEM_TREE=/absolute/private/hfmodem-v0.10.3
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
invokes the hf kit's setup and writes to the same hf cache. The hf kit needs
Linux and GCC 14 and has its own commands: `loopback` checks the build, `pair
--caller hf|shrike` runs PACTOR-1 against Shrike without signum, and `compare`
checks two runs for exact repeats.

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
`p2-native-sample-seam-v1`. Both caller directions run. P1/P3 retain Shrike's
native interfaces. P3 retains its fixed decoder work setting,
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
raw expected/delivered bytes, phase coverage, native states, speed observations
and evidence coordinates. `trace.json` and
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
failures cannot produce a successful repeat verdict. A pair run alone does not establish eligibility for the common
throughput comparison.


## GQTor

GQTor is Signum's own mode, so it runs as self-pairs, in `hfinterop winlink`
only. The bench runs both stations on the adapter above, adds the host command
`GQTor 1` to the initial settings and requires `MYLevel` to read back 4.
Everything else keeps Signum's defaults: a call starts on P1 and P3 and moves to
GQTor at P3's top level. GQTor compresses every link and has no switch for it;
`MOde 0` covers the P1 and P3 phases only.

Each station's link mode is its own GQTor state, read at every 24-sample
service, and appears as `GQTor` or `PACTOR-N` in its PACTOR state. The
front-panel GQTor lamp, which lags it by up to 480 native samples, is recorded
beside it. A station starts without Signum's remembered GQTor stations
(`gqtor-peers`), which would make the call a direct GQTor call with no P3 phase;
the bench refuses to start one that has them. The screen counts a delivery only
when both stations report GQTor as it lands; any other trial ends as
`link-mode-fallback`. What P3 carries before the upgrade, the B2F handshake and
often the start of the message, is part of every GQTor call Signum makes and
counts with it. The record's link-mode split shows how much each call carried on
PACTOR-3 and on GQTor, when it upgraded, and GQTor's rate on its own.

Trials keep the PACTOR turn model, since every call starts on P3: only the
sending station is fed, and `OVER` passes the turn. Signum ignores `OVER` on a
GQTor link.

When GQTor engages, P3's queue past the acknowledged packet, then its held run,
moves to the front of GQTor's queue, and GQTor may pack it into a compressed
record at once. The flow observer keeps those host bytes in native storage until
every compressed byte they became is acknowledged. P3 bytes that were neither
acknowledged nor carried over stop the run, as does a carry-over that GQTor
then declines to engage.

```sh
hfinterop winlink plan --modem gqtor:signum --bandwidth 2400 --path speed --out /fresh/gqtor
```

## Common throughput bench

`hfinterop throughput` accepts Signum self-pairs at PACTOR-1, PACTOR-2 and
PACTOR-3 on Linux ARM64. The nominal settings are 500, 500 and 2,400 Hz;
measured occupied bandwidth comes from complete native transmit captures.
The settings have separate identities, and the common bench selects the
four-worker decoder build. P2 and P3 still use their native P1 connection
signaling; delivered protocol levels are recorded separately.

After the four-worker setup, prepare the native reader measurements:

```sh
hfinterop --kit signum throughput-fixtures --out /fresh/signum-fixtures
```

Follow the [three-cell smoke command](../docs/THROUGHPUT.md#signum-pactor-settings)
to exercise one self-pair per setting. The fixture command does not connect
stations or run a campaign. It measures native round demand, which is required
even for smoke, but takes its speed levels from the fixture rather than the
native source, so smoke cells stay `native-round-demand-unverified`. It leaves
comparison checks blocked until complete
transmit captures, level and rate evidence, flow tests and isolated replays
are supplied. A native round that needs more than the common host limit is
reported as a harness defect, without changing the limit or modem behavior.

The shared feeder offers the same byte stream, in chunks up to 256 bytes,
against the same 16,384-byte host limit used by every kit. JHOST4 acknowledgements
are checked against the native accepted-byte counter. The observer follows
original bytes through native escapes and held repeated-byte runs, distinguishes
pending input from retransmission storage, and retains credit accounting through
smaller retries. Queued input waits for the existing 120-sample host boundary.
Receiver delivery never supplies refill credit.

Throughput runs the existing sample owner inside the cell worker and gives the
native bridge its own supervised process. This removes the outer pipe exchange
for every stage while preserving every native tick, host boundary and PCM sample.
The common checks still validate all stage acknowledgements. The journal retains
native events, host acknowledgements and changes in flow; unchanged flow queries
are counted in compact records. Signum short cells have a five-hour wall watchdog
and a 30-second native IPC timeout. The smoke command explicitly reserves enough
invocation time for three cells. These wall limits do not alter simulated protocol
deadlines or the watchdogs of other kits.

The local transport passes arrays and event lists directly to the owner. Its
FIR uses the pinned SciPy path's convolution and overlap addition on the same
input partitions, avoiding generic filter setup and preserving float bits.
Signum-only cells discover their fixed log files after endpoint launch and
still stat every log at every original check. Mixed and other-kit cells keep
dynamic log discovery. Log limits, stage checks and wall watchdogs are unchanged.

The 24-sample service cadence is not a safe FIFO exchange size: `core.tick`
consumes RX and handles native events every sample. Enlarging FIFO or FIR
partitions changes causality or floating-point summation. The transport therefore
retains one native tick per exchange and five bus samples per scheduler interval.

To compare the speed changes against the starting implementation, extract its
four changed runtime modules once (or copy that extracted directory to Linux).
The starting commit is in the development history only, so these commands need
a development checkout, not the public repository:

```sh
mkdir /fresh/signum-speed-reference
git archive f318d67a526d9dbdf6dd68d0c93fc48ee37327c0 \
  signum/audio.py signum/staged.py signum/endpoint.py throughput_runner.py |
  tar -x -C /fresh/signum-speed-reference
python -m signum.speed_check --reference /fresh/signum-speed-reference \
  --standalone --profile --out /fresh/signum-speed-standalone
```

Run these module commands from the repository root with the installed harness
dependencies. The standalone comparison runs the actual old/new scheduler,
channel, feeder, journal and conversion code against an RX-dependent native
double. It checks host admission, binary delivery, key transitions and teardown.
It needs neither native builds nor process enumeration.

On Linux ARM64, after fresh setup and plan generation, use a real P1 or P2
self-cell plan from the throughput bench:

```sh
checker=$(python -c 'import pathlib, hfinterop; print(pathlib.Path(hfinterop.__file__).parent / "signum/speed_check.py")')
python "$checker" --reference /fresh/signum-speed-reference \
  --plan /fresh/smoke/0000-pactor1/plan.json --seconds 8 --profile \
  --out /fresh/signum-speed-p1
```

This runs both implementations with the same native binary, plan and seed.
Signum has no native round demand validator, so both copies run the cell past
the demand gate; only their timing and outputs are compared. The checker must
come from the same installation that generated the plan: endpoint
receipts include absolute adapter paths. For plans generated directly from this
checkout, use `python -m signum.speed_check` from this checkout instead. The
explicitly shortened diagnostic cell is saved as `cell.json`; it is not a new
admission or production timing receipt. Omit `--seconds` to compare the complete
cell. `comparison.json` requires byte-identical PCM, native captures, host/event
traces, diagnostics and protocol observations, with healthy infrastructure in
both runs. Only elapsed wall time and the two endpoint process-identity files
are excluded. Source hashes, raw observations and profiles are retained. A
native nondeterminism or diagnostic difference fails the comparison rather than
being silently normalized.


The adapter reads native queue and rendering storage without changing the
upstream implementation. Native default identification, greetings, amplitude,
protocol timers and host commands remain intact. Unexpected received bytes stay
integrity failures. A requested mode that never delivers data is not silently
replaced by a lower mode. Missing measurements remain missing evidence.

The common pair planner permits cross-implementation PACTOR cells:
Signum with hf or Shrike at P1, and with Shrike at P3. Its P2 throughput selection
is self-pair only; the experimental Shrike P2 interface above remains confined
to the pair and matrix commands.
