<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Xara compatibility tests

This kit tests Kestrel/Xara sessions with generated PCM.
It checks exact payloads in both directions and orderly disconnect.
It also provides controls between two Xara stations, independent physical-layer
(PHY) decoding and comparisons on impaired channels.
A pass applies to the tested versions, channel settings and cases.

## Prerequisites

1. Complete the [shared installation instructions](../README.md#install).
2. Complete the [Kestrel prerequisites](../kestrel/README.md#prerequisites).
3. Keep `HFMODEM_TREE` set for the commands below.
4. Install Git and a native compiler/linker.
5. On macOS, install Xcode Command Line Tools.
6. On Debian/Ubuntu, install build-essential.
7. Allow setup access to GitHub and the Cargo registry.

The kit needs no station configuration or hardware access.
Install Rust 1.90.0 before setup. Set `HFMODEM_INTEROP_TOOLCHAIN` to an external
directory containing `cargo/bin/cargo`, `cargo/bin/rustc` and `rustup/`.
Setup checks both versions and disables automatic toolchain installation.

## Setup

```sh
hfinterop --kit xara setup
```

Setup uses the prepared Rust 1.90.0 toolchain.
It builds the offline adapter with the checked-in Cargo.lock and `--locked`.
It does not change the shell profile or system Rust installation.

Tags, full hashes and remote HEAD are explicit selections:

```sh
hfinterop --kit xara setup --xara-ref v0.1.3
hfinterop --kit xara setup --xara-ref 09a9201381b00499ada9d9c816bd05bb8f175705
hfinterop --kit xara setup --xara-ref HEAD
```

Setup resolves the request to an immutable commit.
It creates a separate detached checkout and builds the adapter.
The build record gives the requested ref, resolved commit and source URL.
Ordinary runs do not fetch or follow a floating ref.
Only another `setup --xara-ref HEAD` refreshes remote HEAD.
Setup without `--xara-ref` restores the default pin.
A successful build activates the new build record atomically.
A failed alternative build preserves the active build record and adapter.

`setup --xara-url /path/to/a/local/mirror` resolves the same request against that mirror.
Existing source checkouts must be clean and match the resolved commit.
Setup rejects dirty or different checkouts without resetting them.

### Cache and source paths

Sources, the local toolchain, generated manifests and adapter binaries use `${XDG_CACHE_HOME:-$HOME/.cache}/hfmodem/xara-interop/<source-id>`.
The selected checkout determines the source ID.
In-tree use selects the enclosing hfmodem checkout.
Standalone use selects the kit directory.
Existing in-tree cache IDs remain unchanged.
Separate kits retain separate active selections.
The kit does not write into installed package resources.
Every run checks the clean Xara commit and adapter receipt.
Checks include Rust source, manifest, lock hashes and the binary digest.
Moving the kit or changing build inputs requires setup again.

| Variable | Purpose |
| --- | --- |
| `HFMODEM_TREE` | Select a complete Kestrel checkout; check imported package origins |
| `HFMODEM_INTEROP_ROOT` | Alias for `HFMODEM_TREE`; `HFMODEM_TREE` takes precedence |
| `HFMODEM_INTEROP_CACHE` | Select the cache for generated files |
| `HFMODEM_INTEROP_XARA` | Select a clean checkout matching the resolved commit |
| `HFMODEM_INTEROP_TOOLCHAIN` | Reuse a toolchain directory containing `cargo/` and `rustup/` |
| `HFMODEM_INTEROP_PYTHON` | Select the interpreter for check.sh |

Use absolute override paths.
The generated Cargo manifest and Xara station-module inclusion use absolute paths independent of the calling directory.
Missing source packages or preloaded modules from another tree cause failure.

## Run

1. Select a fresh output directory.
2. Run a session:

   ```sh
   hfinterop --kit xara session --bw 500 --caller kestrel \
     --out /tmp/hfmodem-xara-first
   ```

## Read the result

See [shared session results](../docs/RESULTS.md#session-and-matrix-checks) for common fields.

A session requires exact payloads in both directions, no duplicate bytes after close and disconnect notifications from both stations.
The harness checks each payload prefix immediately.
On clean or `inf` channels, a second Xara 11-symbol IDLE without an intervening answer produces `idle-unanswered`.
`unanswered_idles` lists these times.

Results contain JSON traces for each case.
`--record-audio` adds directional PCM16 WAV files before channel delay and noise.
The harness removes successful PHY PCM unless `--keep-audio` retains it.
Failed PCM remains.
Preserve the whole output directory when reporting a failure.
`--keep-going` completes independent cases and retains failure status.

Provenance records the requested/resolved Xara version, source URL,
adapter/harness hashes, interpreter, platform and case arguments. It also
records process nice value and thread caps. A Kestrel Git checkout reports its
actual commit and working status. An archive reports `kestrel_source_kind =
"archive"`, null Git fields and deterministic content identity.
`kestrel_source_identity` lists the three package versions. It hashes runtime
package trees and their pyproject.toml files, including runtime assets. It
excludes tests and Python/test caches. This identity does not cover a whole
release archive or certify a release. `harness_sha256` identifies harness inputs
separately. Package versions and runtime declarations must agree.

## Optional cases

Commands use one Cargo job in addition to the [Execution settings](../docs/ENVIRONMENT.md#execution-settings).
A priority-setting failure produces a warning.
Run one heavy job at a time.

```sh
# Test all three HF bandwidths with both callers and 256 bytes in each direction.
hfinterop --kit xara session --keep-going --record-audio \
  --out /tmp/hfmodem-xara-limited

# Test high speed capability with TEXT compression at BW2300 and 4096 bytes in each direction.
hfinterop --kit xara session --bw 2300 --registered \
  --compression TEXT --bytes 4096 --record-audio --keep-going \
  --out /tmp/hfmodem-xara-text

# Diagnose host timing with Xara calling at both wide bandwidths.
hfinterop --kit xara session --bw 2300 --bw 2750 --caller xara \
  --application-gap 3 --keep-going --out /tmp/hfmodem-xara-delayed

# Test independent cross-decoding at every normal HF level and QAM pairs.
hfinterop --kit xara phy --pairs --out /tmp/hfmodem-xara-phy

# Test Xara/Xara controls.
hfinterop --kit xara control --out /tmp/hfmodem-xara-control
```

`--kestrel-call` and `--xara-call` set callsigns for sessions and controls.
Their defaults are N0CALL and N1CALL.
The idle answer, short-frame trailer and SSID packing depend on these callsigns.

```sh
# Test idle exchanges with different callsigns.
hfinterop --kit xara session --bw 2750 --registered --bytes 1024 \
  --application-gap 30 --kestrel-call KC9GHZ --xara-call W1AW --out /tmp/hfmodem-xara-idle
# Test K0ABS trailer-marker substitution.
hfinterop --kit xara session --bw 500 --registered --bytes 1024 \
  --kestrel-call K0ABS --xara-call KC9GHZ --out /tmp/hfmodem-xara-marker
# Test letter and zero-padded SSIDs.
hfinterop --kit xara session --bw 500 --registered --bytes 1024 \
  --kestrel-call W1AW-01 --xara-call KC9GHZ-T --out /tmp/hfmodem-xara-ssid
```

```sh
hfinterop --kit xara pair --with opennms --bw 500 \
  --keep-going --out /tmp/xara-opennms-pair
```

### Selftests

1. Install the selftest dependencies:

   ```sh
   python -m pip install 'hfinterop[test]'
   ```

2. Run the checks that require no prepared implementations:

   ```sh
   hfinterop --kit xara selftest -q -k peer_free
   ```

3. For the full selftests, complete [setup](#setup) first.
4. Run the full selftests:

   ```sh
   hfinterop --kit xara selftest -q
   ```

Full selftests remain outside default pytest collection.
They cover scheduler, source/archive identity, build fingerprints, selections, invalid inputs and IPC deadlines/cleanup.
They also run implementation waveform and station checks.

`selftest -k host_idle --noconftest` replays recorded idle command-port replies through Kestrel's host session.

### Existing kit channel

This interface fixes noise RMS and changes signal level for finite SNR. The
[common sweep channel](../CHANNELS.md) uses fixed reference signal power and
changes noise power. Keep these contracts separate. The `ladder` command runs a
set of channel conditions.

`--noise` fails with migration guidance because its old receiver RMS value does not specify dB.
Select `--snr clean`, `--snr inf` or `--snr DB`.

```sh
# Test one custom channel with both callers and all bandwidths.
hfinterop --kit xara session --snr 3 --fading moderate --seed 20261025 \
  --keep-going --out /tmp/hfmodem-xara-moderate
hfinterop --kit xara control --snr 3 --fading moderate --seed 20261025 \
  --keep-going --out /tmp/hfmodem-xara-moderate-control

# Test paired default and full ladders with independent PHY controls.
hfinterop --kit xara ladder --ladder default --keep-going \
  --out /tmp/hfmodem-xara-ladder
hfinterop --kit xara ladder --ladder full --keep-going \
  --out /tmp/hfmodem-xara-full

# Select one custom paired condition with channel flags instead of --ladder.
hfinterop --kit xara ladder --snr 10 --offset 50 --drift 0.1 \
  --clock-ppm 50 --qrn standard --bw 2300 --keep-going \
  --out /tmp/hfmodem-xara-custom

# Test impaired PHY levels 1 and 4 with Xara-TX/Xara-RX controls.
hfinterop --kit xara phy --level 1 --level 4 --snr 3 \
  --out /tmp/hfmodem-xara-phy-noise
```

The default ladder has 11 conditions:

| Condition | SNR dB | Fading | Offset Hz | Drift Hz/s | Clock ppm |
| --- | --- | --- | --- | --- | --- |
| Clean | clean | none | 0 | 0 | 0 |
| Filtered | inf | none | 0 | 0 | 0 |
| AWGN | 10 | none | 0 | 0 | 0 |
| AWGN | 3 | none | 0 | 0 | 0 |
| AWGN | 0 | none | 0 | 0 | 0 |
| AWGN | -5 | none | 0 | 0 | 0 |
| AWGN | -10 | none | 0 | 0 | 0 |
| AWGN | -15 | none | 0 | 0 | 0 |
| Fading | 3 | moderate | 0 | 0 | 0 |
| Fading | 3 | poor | 0 | 0 | 0 |
| Oscillator | 10 | moderate | 50 | 0.1 | 50 |
It uses one seed, speed limited mode and 256 bytes/OFF.
Before filters, it contains 66 sessions and 66 controls.
Default PHY probes levels 1 and 4 at clean and AWGN/+3 with directional controls.

The full ladder adds good/+3/-5/-10, moderate/-5/-10 and poor/-5/-10.
It also adds independent ±50 Hz, ±0.1 Hz/s and ±50 ppm at +10, plus AWGN/0 with QRN.
The runner executes the clean condition once.
Other conditions use three independent seed replicates.
High speed capable mode applies only at clean, inf, AWGN/+10/+3 and good/+3.
Full PHY uses every normal level, QAM pairs, clean/inf, the AWGN waterfall and moderate/+3/-5/-10 with one seed.
Short high speed capable transfers report actual levels without establishing sustained high speed.

## Session timing and ladder observations

A and B remain fixed when the caller changes.
A is Kestrel in sessions and Xara in controls.
B is always Xara.
Both callers send A→B before B→A with identical payloads, deadlines, channels and seeds.
Immediate application writes follow both CONNECTED reports.
Reverse writes follow forward delivery.
Warm-up takes one second.
Connection allows 75 s.
Each transfer allows `60 + 3*8*bytes/min_bps` using the bandwidth's lowest normal inventory rate.
Five seconds precede A's DISCONNECT, which allows 60 s.
A further five seconds detects late or duplicate delivery.
IPC has a separate wall-clock watchdog.

Timeout, early close and missing close are ordinary failures.
Crashes, IPC errors, harness errors and calibration errors invalidate evidence.
Corrupt or duplicate application delivery fails the case, for either receiver.
Each paired row records the session outcome and matching control outcome separately.
Results identify the receiver, direction and replay observations. A control result
cannot exempt a session from its integrity checks.

For each bandwidth, fading profile and mode, results record the lowest passing
tested SNR for the session and control, their difference, and
caller/seed/replicate coverage. Missing or duplicate caller/seed/replicate
records make coverage incomplete. Single-seed thresholds have
`coverage=single-seed`. Threshold values do not determine success. Ladders
return nonzero for corruption, invalid evidence or incomplete coverage.

The inventory prints before execution and remains in `result.json`.
That file also retains provenance, raw traces, calibration, channel seeds and payload lengths/hashes.
It records highest/final transmitted and decoded levels, simulated timing and wall time.
`summary.txt` places controls beside each direction in a fixed-column table.
It gives threshold blocks for each bandwidth/profile/mode and trace paths below the table.
Connect time ends at both CONNECTED reports.
Transfer goodput includes retries and turnaround.
Kestrel's synchronous `driver_seconds` remains separate.
Unavailable retry identities are null with a reason.
Repeated control codes do not establish retry identities.

The default ladder schedules 66 paired cases and 24 PHY probes.
The full ladder schedules 516 paired cases plus the PHY waterfall.

## Kit channel reference

The clean channel uses 48 kHz PCM in 480-sample blocks with 50 ms delay in each direction.
Kestrel's synchronous TX occupies its sample interval and blocks its receive cadence.
The harness normalizes its codec output to 0.12 RMS.
Xara retains native -5 dB drive.

SNR2500 is keyed signal power divided by noise power in 2500 Hz, expressed in dB: `10 log10(Pkeyed / (N0 * 2500))`.
The reference interval is 250–2750 Hz.
Silence between transmissions does not count as signal power.
QRN is additional interference outside the AWGN SNR calculation.
Requested SNR applies before fading.
Noise gain does not increase to follow a fade.
For finite SNR, reference-band noise is fixed at 0.05 RMS.
Keyed signal RMS is `0.05 * 10**(SNR/20)`.
`inf` uses 0.12 RMS signal without AWGN.

Both implementations measure keyed extent from first to last nonzero sample.
Kestrel scales its complete rendered burst.
The harness measures Xara's native RMS table with adapter data/control render commands.
It applies the matching scalar before channel processing.
Each case caches its calibration entries.
CW ID uses mean native data-level RMS and records this fallback.
PTT completion bounds fallback calibration.
Its first-to-last-nonzero extent also supplies channel evidence.
Calibration errors invalidate evidence.

The impaired path uses this signal-processing sequence:

1. The channel mixes at 1500 Hz with analytic gain 2.
2. The channel applies the causal image filter.
3. The channel applies Sabir's continuous Watterson taps.
4. The channel applies frequency rotation.
5. The channel applies persistent 32-tap sinc clock interpolation.
6. The channel adds AWGN and QRN.
7. The channel applies the SSB receive filter.

The path has no AGC or clipping.
Fixed 480-sample partitions make the realization independent of caller chunking.
Good/moderate/poor profiles use Sabir's two equal-power Rayleigh taps:

| Profile | Delays | Doppler spread |
| --- | --- | --- |
| good | 0, 0.5 ms | 0.1 Hz |
| moderate | 0, 1 ms | 0.5 Hz |
| poor | 0, 2 ms | 1 Hz |

Doppler spreads are two-sided 2-sigma Gaussian widths.
Tap traces cover 3600 seconds plus guards.
Delayed input history persists across blocks.

The image filter passes |f| ≤1450 Hz and stops at 1575 Hz.
It is a 1055-tap equiripple linear-phase FIR.
The receive filter passes 60–3150 Hz within 0.1 dB.
It rejects frequencies below 20 Hz and above 3500 Hz by at least 60 dB.
It is a minimum-order elliptic bandpass IIR with 18 poles and nine second-order sections.
This avoids the long delay of a narrow-transition linear-phase receive FIR.
Group delay is about 15 samples at 1500 Hz and varies with frequency.
JSON records coefficient hashes/counts, nominal group delay and equivalent noise bandwidth.
Coefficient arrays remain internal.
Signal and real noise pass through the filter together.
Reference gain corrects raw noise variance.
Separate signal, AWGN and QRN measurements retain wider total receive-noise power.

Nominal end-to-end delay is 2400 samples (50 ms).
It includes group delay at 1500 Hz, one 480-sample partition and clock buffering.
Propagation padding decreases to include these costs.
Zero ppm reserves only the 16-sample interpolator margin.
Nonzero ppm additionally reserves `ceil(abs(ppm)*1e-6*horizon*48000)+480` samples.
Nominal delay increases only when processing exceeds 2400 samples.
JSON records resulting delay, propagation padding and clock headroom.
The frozen inventory's longest session horizon sets clock headroom.
At 256 bytes and zero application gap, BW500's lowest normal rate is 18.1 bps.
It gives a 399.45 s transfer deadline and 944.90 s worst-case horizon.
That horizon includes warm-up, connection, two transfers, close observation and scheduler rounding.
Realized burst windows invert the clock mapping.
Image delay precedes the warp; receive delay follows it.
Kestrel also accepts production receive buffering latency of 4800 samples.
Clock error cannot exceed ±50 ppm.
Horizons cannot exceed 3600 seconds.
Positive ppm advances source time.
Positive offset/drift/clock flags apply A→B with their negatives B→A.
Frequency phase is `2*pi*(offset*t + drift*t*t/2)`.
Clock-induced audio shift remains separate.

QRN uses 20 Poisson arrivals/s and log-uniform 0.05–0.3 ms Gaussian slabs.
Slab power after the receive filter is +25 dB relative to keyed reference-band signal power.
Slabs overlap additively and retain boundary tails.
JSON records event count and realized energy.
The default seed is 20261025.
Paired controls use the same environment for matching bandwidth, caller, condition, replicate, direction and seed.
Idle time and packet boundaries do not restart it.
Different ARQ timing samples different parts of that environment.

`clean` retains original gains, the 50 ms cable and Kestrel receive segmentation.
It rejects other impairments.
`inf` exercises filters and the production RX path without noise.
Impaired Kestrel reception uses the actual `StationTransport` queue, float32, 4800-sample pieces, stream recognition, `Segmenter`, sample cutoffs and generation resets.

Each Kestrel case replays received PCM and application commands into a `ptt-replay` diagnostic.
The diagnostic uses known peer PTT intervals with filter support and pre-roll.
The harness discards diagnostic transmissions.
It separately records connection, outgoing payload confirmation, incoming payload delivery and local disconnect recovery.
It cannot make primary delivery pass.
Reverse payload delivery alone cannot explain failed close or connection.

## Limits

The kit excludes native Xara CLI/audio-device behavior and every loss/retry/compression permutation.
The [shared limits](../README.md#limits) also apply.

## Source and licence

Default setup fetches Xara v0.1.3 commit `09a9201381b00499ada9d9c816bd05bb8f175705` from <https://github.com/Tom-Neverwinter/xara-streisand>.
Xara is MIT licensed, © 2026 x0rro.
The fetched checkout retains its upstream MIT license.
The harness is AGPL-3.0-only.
The kit includes neither upstream source nor prebuilt adapters.
Retain upstream notices when redistributing a locally built adapter.
