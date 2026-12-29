<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# FT8 and WSPR

This kit checks FT8 and WSPR implementations against the written protocol
descriptions, and against each other through WAV files. Each implementation is
a pair of commands declared in a TOML file. The kit declares these:

| Implementation | Mode | Pin | Licence |
| --- | --- | --- | --- |
| [ft8_lib](https://github.com/kgoba/ft8_lib) `gen_ft8`, `decode_ft8` | FT8 | 2.0 | MIT, with a BSD-3-Clause FFT; `ft4_ft8_public/` carries no licence notice |
| [WSJT-X](https://github.com/WSJTX/wsjtx) `wsprsim`, `wsprd` | WSPR | v3.0.2 | GPL-3.0-or-later; `lib/wsprd/fftw3.h` BSD-2-Clause |

[pins.toml](../weak_signal/pins.toml) holds the archive hashes. Setup extracts
the listed parts of each archive into the cache; the kit ships none of them.
FT8 reads its parity generator from either prepared tree, and checks that the
two agree when both are there.

## Setup

Setup needs Linux, `gcc`, `gfortran` and the single-precision FFTW 3
development files (`gfortran` and `libfftw3-dev` on Ubuntu).

```sh
hfinterop weak-signal setup
```

It downloads both archives, checks their hashes, builds the four programs in
the cache and writes a `build.json` receipt for each. The programs' sources are
unchanged. A small file linked into each decoder logs the bits of every message
it unpacks.

## Run

```sh
hfinterop weak-signal plan --out plan.json
hfinterop weak-signal run plan.json --out /tmp/weak-signal --workers 4
hfinterop weak-signal results /tmp/weak-signal
```

`plan` writes the pins, build hashes, seed and full matrix. `--mode`,
`--slots`, `--noise-slots`, `--seed` and `--implementation` change it.
`run` refuses a plan made for other builds. `results` checks a finished run's
hashes and prints it again.

A run directory holds `plan.json`, `trials.jsonl` with every trial and the
SHA-256 of its WAV file, and `result.json`. The same plan, builds and machine
give the same bytes, whatever `--workers` is.

| Exit | Meaning |
| --- | --- |
| 0 | No findings. |
| 1 | An implementation departs from the written description, or a decoder disagrees with what was sent. |
| 2 | Setup, usage or a command failed. |

## Checks

### Encoding

Every encoder sends each message in the plan. The bench reads the
channel symbols from the audio and compares the bits with its own packing of
the same message. An encoder's message is one of:

| Status | Meaning |
| --- | --- |
| `as-written` | The transmitted bits are the described ones. |
| `other-message` | A valid codeword with different bits. |
| `not-described` | A codeword for a message the written description does not carry; decoders are scored on the text as written. |
| `no-codeword`, `no-signal` | The audio holds no valid codeword, or no transmission. |
| `refused` | The encoder declined the message. |
| `not-applicable` | It declined a message class its declaration lists as not offered, or a message the written description does not carry. |

### Transmission

Tones, tone spacing, symbol length and count, start, duration,
frequency and 99% power bandwidth, measured from the same audio. The allowances
around the described values are the kit's own and are in `result.json` under
`limits`. A quantity outside its allowance is one finding per encoder, with
the measured range and the number of messages.

### Cross-feed

Every encoder's audio goes to every decoder without noise.
`written description` is the bench's own encoder. Decoders are compared with the
transmitted bits, then on text. `<...>` counts as the right text for a hashed
callsign, because each decoder starts with an empty callsign table. In a CQ
message with a non-standard callsign, the 12 hash bits are ignored: the
callsign they would name is not sent. When an encoder's audio holds no
codeword, that is the encoder's finding; the decoders' output is kept with the
status `nothing-sent` and is not scored.

### Threshold

Decode rate against SNR in 2500 Hz with white Gaussian noise, under time
offsets, frequency offsets, linear drift and several signals of equal strength.
Drift is the change from the first sample to the last. FT8 at `time +2 s`
loses its last 0.14 s past the end of the slot. Each slot keeps its noise and
messages at every SNR. The 50% point comes from a non-decreasing fit,
and the interval from resampling slots. These rates are measurements and are
never findings. Reported frequency, time and SNR are compared with what was
sent on the decoder's declared conventions; an SNR declared uncalibrated is
kept as reported and not compared.

### Noise alone

The share of slots with a false decode, with a one-sided 95%
upper bound. Decodes marked `sure = false` are counted separately.

## Add an implementation

Write a declaration and pass it with `--implementation`, once for each file. The
option replaces the two declarations above.

```toml
schema = "hfinterop.weak-signal/1"
name = "example"
modes = ["FT8", "WSPR"]

[encode]
command = ["/path/to/encode", "{mode}", "{message}", "{freq_hz}", "{offset_s}", "{wav}"]

[encode.not_offered]
"free text" = "why"

[decode]
command = ["/path/to/decode", "{mode}", "{wav}"]
dt_origin = "nominal"
snr_calibrated = true
```

`{python}` and `{kit}` name the running interpreter and the `weak_signal`
directory. Either command may be left out. `setup` names an entry in
`pins.toml`, for an implementation that this kit builds.

The encode command writes a 12 kHz mono 16-bit WAV file and exits 0, or exits 3
to decline the message. `freq_hz` is the lowest tone for FT8 and the centre for
WSPR. `offset_s` is added to the mode's usual start, 0.5 s into the slot for FT8
and 1 s for WSPR.

The decode command prints a JSON list with one object for each decode:

| Field | Value |
| --- | --- |
| `bits` | the 77 FT8 or 50 WSPR message bits, as text or left-aligned hex; `null` if unknown |
| `text` | the decoded message |
| `freq_hz`, `dt_s`, `snr_db` | as the implementation reports them |
| `sure` | optional; `false` for a low-confidence decode |

`dt_origin` is `slot` when `dt_s` counts from the start of the file and
`nominal` when it counts from the mode's usual start. `snr_calibrated` says
whether `snr_db` is meant as SNR in 2500 Hz.

The decode wrappers pass on what their program reports unchanged. The encode
wrappers shift or resample the program's audio, as listed below.

## Limits

- `gen_ft8` has no option for the start time, so its wrapper shifts the audio by
  `offset_s` and leaves the program's own start in place.
- `wsprsim` writes complex baseband samples at 375 Hz. Its wrapper
  interpolates them to 12 kHz audio around 1500 Hz.
- `wsprd` runs with its default options, without the ordered-statistics decoder,
  so none of its decodes is marked unsure.
- A WSPR type 3 message with a 4-character locator is in the plan, though the
  written description gives type 3 a 6-character one. The bench's own encoder
  sends nothing for it.
- FT8 contest exchanges other than the 6-character locator type, telemetry and
  DXpedition messages are not in the plan.

## Selftests

```sh
hfinterop weak-signal selftest -q -k peer_free
hfinterop weak-signal selftest -q
```

The first needs no setup, and `hfinterop selftest -k peer_free` includes it. The second also exchanges every message with the
prepared programs. A departure from the written description is a finding of a
run and does not fail the selftests.
