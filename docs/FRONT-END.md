<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Rig front ends

Bench stations are ideal rigs by default: no key-up lead, no T/R turnaround,
and a flat audio path apart from the channel's own passband filter. A channel
condition can instead declare a rig front end for station A, station B or both.
The front end sits at the station seam, between the sound card and the channel:

- TX: sound card, IF filter, ALC, key-up lead, PTT gate, channel.
- RX: channel, IF filter, AGC, T/R mute, sound card.

Declared [audio faults](REALTIME.md#audio-faults) stay at the sound card, on the
modem side of the front end. The front end uses no randomness. Its parameters
are in the cell's `front_end` record, so the plan hash covers them, and the
observation's `front_end.applied` receipt counts what each station's front end
did. The fixed bench latency is unchanged; the filters add their own group
delay.

```toml
[[channel.conditions]]
model = "awgn/1"
snr_db = 15
front_end = { A = "ssb-narrow/1", B = { profile = "data-wide/1", key_up_ms = 30, turnaround_ms = 20 } }
```

A station left out, or declared `ideal/1` with neither lead field, is an ideal
rig. A `front_end` whose stations are all ideal rigs is dropped from the plan,
specification included, so its plan, plan hash, cells, samples and receipts are
those of the same condition without it.
`hfinterop throughput --front-end FILE` applies a JSON object of the same form
to every cell. Front ends need staged endpoints; a `bench-fixture` cell with
one is not applicable.

## Profiles

| Profile | IF filter | ALC | AGC |
| --- | --- | --- | --- |
| `ideal/1` | none | none | none |
| `data-wide/1` | order 4, 0.5 dB ripple, 200–3,000 Hz; group delay spread 5.87 ms | threshold −10 dBFS, ratio 2, attack 2 ms, release 50 dB/s | target −10 dBFS, maximum gain 6 dB, range 20 dB, attack 5 ms, hang 0 ms, decay 50 dB/s |
| `ssb-narrow/1` | order 6, 1 dB ripple, 300–2,700 Hz; group delay spread 11.64 ms | threshold −14 dBFS, ratio 4, attack 1 ms, release 20 dB/s | target −10 dBFS, maximum gain 20 dB, range 60 dB, attack 1 ms, hang 250 ms, decay 20 dB/s |

Profiles never change once published; a different set of parameters is a new
profile ID. No profile has a key-up lead or T/R turnaround. A station declares
them with `key_up_ms` and `turnaround_ms`, 0–1,000 ms.

## Stages

### IF filter

A Chebyshev type I bandpass: the order-N lowpass prototype with
the declared ripple, through the lowpass-to-bandpass transform, then bilinear at
48 kHz with prewarped edges, run as cascaded biquads. The response lies between
0 dB and −ripple across the declared edges and crosses −ripple at them. The
group delay spread is the design's maximum less minimum delay between the
edges; it peaks near the lower edge. Each station applies the same filter on
TX and RX, so a path passes through two. The channel's SNR stays referenced to
0.12 RMS at the channel input, so TX filter loss lowers the received SNR by the
same amount.

### ALC and AGC

Both follow the peak level, in dBFS, over the last 5 ms (240
samples). ALC reduces gain by `(level − threshold) × (1 − 1/ratio)` dB above
the threshold. AGC sets gain `target − level`, held between `maximum gain` and
`maximum gain − range`. A larger reduction is taken at once; a smaller one only
as the held reduction falls at the release or decay rate, after the AGC hang.
A one-pole smoother with the attack time constant follows the held value, so a
step up settles to 1 − 1/e in the attack time and a fall starts one attack time
after the peak window and hang have passed. Like TX filter loss, ALC gain
reduction lowers the received SNR by the same amount. AGC output beyond full scale is passed on and counted in the receipt as
`rx_samples_beyond_full_scale`.

### Key-up lead and turnaround

A keying runs from a nonzero TX sample until 10 ms (480 samples) after the
last one, exactly as `interop_channel.Keyed` marks it, so a gap of up to 480
zero samples stays inside one keying. Keyings follow the sound card's TX
samples, after pacing and audio faults, so audio that a fault moves later keys
the rig later. The rig's TX output is exactly zero outside keyings, filter and
ALC tails included; inside the PTT hang the tails still play.

`key_up_ms` silences the first part of each keying at the rig's output.
Declaring `turnaround_ms` makes the station half duplex: its receiver is
silent while it is keyed and for `turnaround_ms` after each keying ends, so
`turnaround_ms = 0` mutes the receiver only while keyed. Leaving
`turnaround_ms` out keeps the station full duplex.

### Silence

Filter and smoother states decay toward zero only exponentially. At every
absolute 10 ms boundary, an IF filter whose input over the last 10 ms and whose
state are all below −240 dBFS, and an ALC or AGC smoother whose target was zero
for the last 10 ms and whose state is below 10⁻¹² dB, set their state to zero.
Tails end at exact zero and never reach subnormal values. A stage given an empty block returns an
empty block.

### Sound-card clock

Sound-card sample-clock error is the channel/2 station
clock: `clock_a` and `clock_b` with `mean_ppm` and `drift_ppm`, described in
[Propagation](PROPAGATION.md). The front end adds no second clock.

## Audio path check

`hfinterop audio-mer` plays a known 16QAM signal through an audio path and
measures it at the far end. The signal is fixed: 48 kHz, a 1,500 Hz carrier,
1,000 Bd, root raised cosine with rolloff 0.25, 4,000 seeded data symbols
between two 64-symbol markers, 0.12 RMS. The receipt records its PCM hash.

```sh
hfinterop audio-mer --write signal.wav
hfinterop audio-mer capture.wav --out receipt.json
hfinterop audio-mer --tx-rig ssb-narrow/1 --rx-rig data-wide/1 --snr-db 20
```

A capture is a WAV at any rate, first channel. With no capture, the signal
runs through the declared TX and RX front ends, with `--snr-db` AWGN between
them, set against 0.12 RMS before the TX rig, so filter and ALC loss lower the
received SNR. The receiver finds both markers within ±48 Hz of carrier offset
and ±1,000 ppm of clock error, mixes the offset out before the matched filter,
refines carrier and clock from the known symbols, then alternates an 11-tap
half-symbol-spaced least-squares equalizer with a carrier phase track fitted
to the equalized symbols in 64-symbol (64 ms) blocks, so filter delay, ripple
and slow carrier drift cost little. `recovery` reports the mean carrier
offset, `carrier_drift_hz` across the burst and `phase_wander_rms_deg`, the
track's RMS departure from a constant offset less the variance that noise
alone puts into each block's estimate.

The receipt (`hfinterop.audio-mer/1`) gives fixed-gain MER and RMS EVM against
the average symbol power: one gain for the whole burst, as a demodulator
without amplitude tracking sees it. The error splits in two:
`correlated_mer_db` counts each constellation point's mean error, the
distortion tied to the symbol sent, and `uncorrelated_mer_db` the scatter
about it. `uncorrelated_snr_db` is the scatter referred to 2,500 Hz; it is the
path's SNR when white noise is the only uncorrelated error, where MER is SNR
plus 4 dB. A figure is `null` when its error is too small to measure.
`compression.outer_vs_inner_db` is the outer ring's gain against the inner
ring's, near 0 dB under noise; `detected` is set when it falls more than
0.05 dB and four standard errors below. Clipping spreads much of its error
as scatter, so it raises both parts.

The rig profiles' AGC follows a 5 ms peak window, so its gain wanders within
the burst. That gain wander is uncorrelated error and holds fixed-gain MER
near 24 dB; re-fitting the gain every 8 to 32 symbols gives 29–37 dB.

## Validation

`hfinterop channel-validate` includes a `front_end` check. For each named
profile it streams an impulse through the IF filter in uneven call sizes and
measures, from the FFT of the response, the ripple (within 0.02 dB of
declared), the peak gain (within 0.02 dB of 0 dB), both −ripple edges (within
1 Hz) and the group delay spread (within 2%). The streamed response must equal
the response computed in one call. ALC and AGC take a 1 kHz tone whose level
rises on a waveform peak and falls one sample after one; the applied gain is
the output over the input. The
check measures ALC ratio (1%) and threshold (0.05 dB) from two settled levels
above threshold, AGC maximum gain, target and range (0.05 dB each), the attack
time constant (1%), the release or decay rate (1%, from a line fitted between
75% and 25% of the fall) and when that line leaves the old value. That is
`window + hang − 1 + (1 − a)/a` samples after the old level's last sample,
where `a = 1 − exp(−1/(attack × 48 kHz))` is the smoother's coefficient, within
2 samples. The IF filter followed by ALC, and followed by AGC, must give
settled output levels within 0.05 dB of the declared curves applied to the
input level plus the measured filter gain at 1 kHz. Keyed tone bursts with a
30 ms lead and 20 ms turnaround must radiate and mute exactly the samples that
the rules above give when evaluated directly from running counts of nonzero
samples. Two channel/2
station-clock pairs, +50/0 and −30/+20 ppm, carry a 1,300 Hz tone for 10 s;
the received frequency must match the declared clock ratio within 0.01 ppm.
