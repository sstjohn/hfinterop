<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Path timing and station clocks

Use the channel to test physical path delays, an optional
independent long-delay echo, and station sample clocks. These settings use
channel schema `hfinterop.channel/2`. Version `/1` retains
its original samples, default controls and latency policy. These are synthetic
bench conditions, not predictions of route occurrence or field performance.
Configurable receiver bandpass and AGC are deferred; the existing analytic
filter, calibrated noise and recorded fixed receive gain remain in use.

## Choose a path

Use a `hfinterop.sweep/2` plan with an explicit list of `channel.conditions`.
Each new condition declares `schema = "hfinterop.channel/2"`; `/2` uses filtered
controls (`model = "awgn/1"`, `noise_enabled = false`), never literal identity.
A `/2` sweep may also include unchanged `/1` controls as separate conditions.

| Profile | Physical path |
| --- | --- |
| `no-propagation/1` | Zero additional flight time; default. |
| `short-path/1` | Minor great-circle distance divided by light speed. |
| `long-path/1` | Complementary great-circle arc divided by light speed. |
| `short+long/1` | Short main path with an independent long-delay echo. |

Supply `distance_km`, the minor great-circle distance between the endpoints,
or an explicit `delay_seconds` override. Geometry uses a spherical Earth radius
of 6,371 km and light speed of 299,792.458 km/s. The long distance is
`2*pi*6371 - distance_km`. These approximations exclude hop geometry and
ionospheric group retardation. A 1,000 km short path is about 3.34 ms; its
complementary long path is about 130 ms. A 15,000 km minor arc has a long path
of about 84 ms. Do not combine unrelated short and long distances as one route.

Delays are rounded once to the nearest 48 kHz bus sample, with ties to even.
Results retain the input, override policy, requested seconds and realized
sample delay. Explicit delays are bounded to 0–10 seconds. Physical delay is
added to the existing 2,400-sample (50 ms) bench peak latency. That baseline
includes filtering and scheduling; it is not ionospheric flight time or causal
onset. FIR responses begin before their peaks. Adapter latency is separately
reported, or null with an unavailable reason.

Stations are ideal rigs: configurable key-up settle, PTT tail and receiver
recovery are zero. Fixed leads are recorded in each kit's `rig` entry. The
unchanged 50 ms bench latency and simulated propagation supply the delay;
protocol timing remains in effect.

Every transmitted waveform, including requests and ACKs, traverses its
physical path. Timers retain absolute bus deadlines; the runner does not sleep
or compensate protocol timers for propagation. TX completion remains local.
Use a condition's `reverse` table to override the return direction, for example:

```toml
[[channel.conditions]]
schema = "hfinterop.channel/2"
model = "awgn/1"
noise_enabled = false
path_profile = "short-path/1"
delay_seconds = 0.010

[channel.conditions.reverse]
delay_seconds = 0.080
```

## Compose an echo with fading

The existing AWGN and Watterson `model` IDs retain their meaning. Select
`path_profile = "short+long/1"` to add an independent echo to that model.
For geometry, the excess delay is `(2*pi*6371 - 2*distance_km)/299792.458`;
reject values outside 60–130 ms. An explicit `echo_excess_seconds` is recorded
as a synthetic override, separate from the route geometry.

```toml
[[channel.conditions]]
schema = "hfinterop.channel/2"
model = "watterson-moderate/1"
snr_db = 10
path_profile = "short+long/1"
delay_seconds = 0.003
echo_excess_seconds = 0.100
echo_db = -10
echo_centroid_hz = 0.5
echo_spread_hz = 0.5
echo_phase_rad = 0
```

Here `echo_spread_hz` is the Gaussian 2-sigma spread, not its sigma. Zero spread
selects a constant unit-magnitude fading multiplier, with the configured phase
and centroid still applied. Bounds are −60 to +20 dB for echo/main power,
0–10 Hz spread, and ±50 Hz centroid, subject to the channel passband guard.

For `r = 10**(echo_db/10)`, the main profile has mean power `1/(1+r)` and the
echo has `r/(1+r)`. Existing Watterson powers share the main allocation;
relative delays and spreads stay intact. Amplitudes use square roots of these
powers. The echo reads the original analytic TX through its own delay and
fading, independently of main-path fading. There is no instantaneous power
normalization: coherent paths can add or cancel. Nominal SNR refers to the
unit sum of mean tap powers before fixed gain. Common oscillator translation
follows path summation, then blackout and calibrated receiver noise.

## Station sample clocks

The `clock_a` and `clock_b` tables belong to fixed stations A and B, regardless
of caller or data direction. Both directions must share the same station laws
and seeds. Defaults explicitly resolve to zero ppm and zero drift.

```toml
[channel.conditions.clock_a]
mean_ppm = 20
drift_ppm = 10
knot_interval_seconds = 60
initial_phase_seconds = 17

[channel.conditions.clock_b]
mean_ppm = -10
drift_ppm = 5
knot_interval_seconds = 60
initial_phase_seconds = 0
```

`drift_ppm` is the half-width of bounded uniform knots around `mean_ppm`.
Indexed Philox streams provide independent station knots at fixed 60-second
intervals, with linear interpolation. Initial phase is in [0,60) seconds.
The entire schedule must remain within ±200 ppm and a 1 ppm/s slope bound;
this limits drift amplitude to 30 ppm. A clock inventory supports at most
100,000 knots. These are bench bounds, not oscillator specifications.

The clock integral is `C_S(t) = integral(48000*(1+ppm_S(u)*1e-6), u=0..t)`
with `C_S(0)=0`. Station-local sample counts use its floor. For physical delay
`tau`, receive index `m` at B samples A at `C_A(C_B_inverse(m)-tau)`;
negative transmit time is silence. Processing delay is accounted separately.
For drifting clocks, the local rate ratio uses A's transmit-time frequency and
B's receive-time frequency. Constant-clock ratios are reciprocal; drifting
ratios generally are not. Equal nonzero station clocks still change each
station's count against the bus timebase.

A stateful 129-point Kaiser-windowed sinc resampler at each TX/RX boundary
provides antialias filtering. Each boundary contributes 66 bus samples of
processing latency when either clock is enabled; zero clocks bypass both
exactly. Existing filtering, calibrated noise and fixed gain precede RX clock
conversion. Resampler phase/history, physical queues and filter state survive
checkpoints. Silence advances all state; packet boundaries reset nothing.

Adapters must declare `station_clock_contract = "station-clock/1"` and implement
`bind_sample_clock(law)`. Their staged APIs keep bus timestamps and bus timer
deadlines, accept variable local sample counts, and map local TX-completion
indices through `law.time(index)` to the next bus boundary. The runner supplies
local TX counts and delivers local RX arrays. Current native adapters lacking
this mapping are explicitly unavailable for ppm conditions. Synthetic staged
fixtures exercise the contract; unsupported adapters are never silently run
at zero ppm.

## Validation and a small smoke plan

Run validation and retain its receipt outside the source tree:

```sh
python -c "from importlib.resources import files; from pathlib import Path; Path('/tmp/sweep-propagation-smoke.toml').write_bytes(files('hfinterop').joinpath('sweep-propagation-smoke.toml').read_bytes())"
hfinterop channel-selftest -q
hfinterop channel-validate --extended --out /tmp/channel-validation-033.json
hfinterop sweep plan /tmp/sweep-propagation-smoke.toml --out /tmp/long-path-plan.json
hfinterop sweep run /tmp/long-path-plan.json \
  --validation /tmp/channel-validation-033.json --out /tmp/long-path-smoke
```

The shipped smoke plan is a single synthetic tone pair on a long path. Its
protocol/application observations are N/A by construction; it checks harness
execution and retained PCM. Use the existing [sweep workflow](../CHANNELS.md)
to select prepared native endpoints for private protocol smoke runs.

Extended `/2` receipts bind simulator/validation sources and numerical versions.
Independent checks of emitted PCM measure added delay, asymmetric round trips,
60/100/130 ms echo separation, coherent addition/cancellation and clock marker
timing. A fixed-seed one-second 250–2750 Hz pseudorandom burst with a silent
tail identifies real and imaginary path gains by least squares. Full column rank
and condition number at most 10 are required; the 1/2 kHz tone pair cannot
identify these echo delays. Absolute main power, echo power and their ratio must
agree within 0.2 dB. Unit-phasor isolated and combined tap fixtures preserve
weights.

Statistical checks retain Rayleigh envelope, Gaussian PSD, 2-sigma width,
centroid, ACF and stream independence, plus drift-knot distribution and bounds,
with fixed seeds and 99% simultaneous bands. Replay checks cover chunking,
checkpoints, longer horizons and `/1` compatibility. Regression mutations add
two delay samples, increase echo or common gain by 3 dB, reverse/omit ppm, or
omit equal nonzero clocks; each must fail its independent check.

## Read and compare conditions

Every `/2` result, including failed or unrun rows, carries
`propagation_conditions` for A→B and B→A: expanded paths and normalization,
requested/realized delays, station laws and keys, resampler/filter identities,
fixed gain, SNR reference point, and separated physical/processing/adapter
latencies. Unmeasured peak latency and unavailable adapter delay remain null
with reasons. Validation identity is null with a reason before execution.
CSV exports include the expanded condition JSON.

Check compatibility, mismatches and unavailable reasons before interpreting
rates. Comparisons require matching conditions and the existing interface,
workload, level and bandwidth gates, preserving seed pairing without pooling
conditions. Missing `/2` fields and historical latency-policy mismatches are
rejected. The `physical-delay` comparison axis permits explicit flight-time
changes and their derived delays alone; other axes use explicit condition leaf
names. Schema, latency policy and host interface cannot be ignored as axes.
Throughput plots keep distinct propagation conditions in separate panels.

## Optional throughput axes

The [throughput bench](THROUGHPUT.md) has optional named extensions that append
complete conditions: `directional-delay/1`, `long-path/1`, `long-echo/1`,
`clock-ppm/1`, and `clock-drift/1`. They append explicit conditions; the base
workload, observation deadlines and precision targets are unchanged. Base
controls keep `/1`. All extra stochastic conditions use the base replicate
target, or one replicate for smoke. Ppm cells retain adapter availability
refusals.

Supply `--extension NAME --revised-budget /path/budget.json`. The JSON must
explicitly declare positive `maximum_sessions`, `wall_seconds` and
`disk_budget_bytes`; disk bytes must equal `--disk-budget-bytes`. Expansion freezes
the full session count, observation/capture time, storage reservation and
extended validation requirement before launch. The revised session budget must
cover the expansion. These extra cells have no base six-hour estimate. Use
`--plan-only` to review counts, eligibility and measured timing estimates.
Smoke still has a 24-cell ceiling and must cover all selected base and extension
conditions; reduce selections or run separately when that cannot fit.

Public files contain bench contracts and synthetic examples only. Native
measurements, comparisons, plots and implementation judgments remain private
operator artifacts.
