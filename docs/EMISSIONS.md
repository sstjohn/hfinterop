<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Transmit emissions

`hfinterop emissions` measures what an implementation keys into its
transmitter. It reads recorded transmit audio, cuts it into bursts at 20 ms of
silence as the bench's bandwidth receipts do, and measures each burst per implementation. The bench's transmit audio is exact
digital silence between bursts, so the cut falls only on samples that are exactly
zero; for recorded or dithered audio, `--silence-db` sets the level below which
samples count as silence. The report leads each implementation with how many
bursts were cut and measured. A verdict appears only where a
written limit applies, and it cites that limit.

```sh
hfinterop emissions tx-a.f64le tx-b.f64le --label mykit --necessary-hz 2400 \
    --mask sm1541-amateur-hf --mask winlink-acceptance --channel-hz 3000 --out emissions
hfinterop emissions --winlink-run results/winlink/run-1 --mask winlink-acceptance --out emissions
hfinterop emissions --sweep-run sweep-1 --passband-width '500 Hz=500' --passband-width '2300 Hz=2300' --out emissions
```

AUDIO is little-endian float64 samples at `--rate` (default 48000), or a mono
WAV file. Without `--label`, each file is its own implementation.
`--winlink-run` reads `evidence/tx-a.f64le` and `tx-b.f64le` from the attempts
the Winlink report reads (the selected attempt of each trial and clean
transfer), groups them by the kit that keyed them, and
takes the run's bandwidth as the necessary bandwidth unless `--necessary-hz`
says otherwise. `--sweep-run` reads `tx-a.f64le` and `tx-b.f64le` from every
attempt of a sweep run and groups them by bandwidth setting, labelled `N Hz`.

`--out` writes `emissions.json` (schema `hfinterop.emissions/1`, every burst)
and `emissions.md` (worst case per implementation and verdicts). The command
exits 1 if any verdict fails; 2 on a usage error, unreadable audio, a malformed
run plan or audio with no keyed bursts; and 0 otherwise.

## The emission model

The audio is read as the upper sideband of an ideal linear SSB transmitter.
0 Hz sits on the suppressed carrier, nothing is emitted below it or above the
audio's Nyquist frequency, and the RF envelope is the magnitude of the audio's
analytic signal. The bench's rigs key with zero delay, so the measurements
belong to the implementation's audio alone.

## Measurements

Spectra are the energy spectrum of the whole burst, keying edges included,
summed over 2^22-sample pieces for long bursts. Levels are mean power in a
reference bandwidth slid across the spectrum. The reference bandwidth is
`--rbw-hz`, by default 1% of the necessary bandwidth (Recommendation ITU-R
SM.1541-7, recommends 1.4) or 10 Hz when none is declared. A burst shorter than
8 divided by the reference bandwidth cannot resolve it; it is listed as too
short and not measured.

- Occupied bandwidth: 99% of the power, half a percent outside each edge.
- -26 dB bandwidth: the outermost frequencies within 26 dB of the strongest
  reference-bandwidth level.
- Out-of-band mask: attenuation against the mask from the edge of the
  necessary bandwidth to the out-of-band boundary, in dBsd (relative to the
  strongest level within the necessary bandwidth) or relative to PEP, as the
  mask states. The margin is the smallest distance under the mask. Mask offsets
  run from the emission centre: `--centre-hz`, or the middle of each burst's 99%
  band. Each side records the part of the mask's domain the audio covers. When
  the covered part asks for no attenuation, or misses the mask's strictest
  step, the verdict is "not testable within the audio bandwidth". The
  implementation's least-margin burst keeps its profile in `worst.mask_profile`:
  level and limit against offset from the centre on each side, each point the
  least-margin bin of up to 160 spans.
- Adjacent band power ratio: mean power over the power in a band centred
  one and two channel separations (`--channel-hz`) away on each side,
  Recommendation ITU-R SM.1541-7 Annex 1 section 1.4. The band width is
  `--adjacent-hz`, by default the burst's 99% occupied bandwidth (Annex 1
  section 1.3.1.2). A band reaching below 0 Hz or past Nyquist is not reported.
- Discrete lines: reference-bandwidth peaks standing `--line-threshold-db`
  (default 10 dB) over the median level within 10 reference bandwidths each side,
  with their level in dBc and whether they lie within the necessary bandwidth.
  Lines inside it include any carrier, pilot or tone the waveform keys.
- Envelope CCDF: envelope power over its burst mean, exceeded by 1%, 0.1%
  and 0.01% of samples, and its peak. A probability with fewer than ten expected
  samples is not reported. The implementation's CCDF pools all its bursts.
- Rise and fall: 10% to 90% of the burst's RMS envelope amplitude and back,
  on the envelope power smoothed over `--transient-ms` (default 1 ms). The
  smoothing sets a floor: an instant key-up reads about 0.3 ms. The reference is
  the RMS envelope, so for modes without a constant envelope the times include
  the modulation's own swings near the edges.
- Edge splatter: a `--splatter-ms` Hann window (default 10 ms) centred on
  key-up and on key-down, against the average of the same window across the
  burst's interior. Each reports its 99% bandwidth and the share of its energy
  more than four window-bins outside the steady 99% band, in dBc.

## Occupied band and declared passband

Every burst, including one too short for the reference bandwidth, records in
`bands` its 99% occupied band edges and width and its power centroid; bursts
long enough for the reference bandwidth also record their -26 dB edges.
Occupied bandwidth is as Radio Regulations No. 1.153 defines it: 0.5% of the
mean power beyond each limit. `worst.passband` holds the burst with the largest
excess over a claim, or else the widest, with its spectrum in `profile`: level
relative to the strongest bin against audio frequency, the highest bin of each
of 240 spans, reaching past the measured upper edge.

`--passband [LABEL=]LOW:HIGH` gives the passband edges an implementation
declares, in audio Hz; `--passband-width [LABEL=]HZ` gives a declared width
alone. Without a label the claim covers every group; each label takes one
claim. Against declared edges, a burst is within when its 99% occupied band
lies inside them; otherwise the verdict gives how far each edge runs past.
Against a width alone, a burst is within when its 99% occupied width is at most
the declared width; otherwise the verdict gives the excess, and the band judged
for the power below and above is the declared width centred on the burst's
centroid. With a claim and no measurable burst, the verdict is not testable.

## Limits

`--mask` names a written limit set; repeat it for more than one.

| Name | Limit | Source |
|---|---|---|
| `sm1541-amateur-hf` | Below PEP: 10 dB from 50% to 120%, 31 dB to 225% (100 Hz reference bandwidth), 38 dB to 250% (1 kHz), over max(BN, 4 kHz) | Recommendation ITU-R SM.1541-7, Unwanted emissions in the out-of-band domain, Annex 9 Figure 41; Recommendation ITU-R SM.1539-2, Variation of the boundary between the out-of-band and spurious domains, Table 2 (150 kHz-30 MHz) |
| `sm1541-fixed-hf-up-to-50w` | 0 dBsd to 55%, 25 at 120%, 40 at 180%, 48 at 250%, linear between, over max(BN, 30 kHz) | Recommendation ITU-R SM.1541-7, Annex 12 Table 38; Recommendation ITU-R SM.1539-2, Table 3 (fixed service 1.5-30 MHz, PT <= 50 W) |
| `sm1541-fixed-hf-over-50w` | The same mask over max(BN, 80 kHz) | The same, PT > 50 W |
| `winlink-acceptance` | 99% occupied bandwidth at most 2,400 Hz | Winlink HF Modem Acceptance Standard (3 December 2026) |

The SM.1541 masks need `--necessary-hz`. Per SM.1541-7 recommends 5, a
necessary bandwidth under the SM.1539-2 lower threshold BL is replaced by BL.
Figure 41 gives its mask only as a drawing. Its levels and the 120% and 225%
offsets are printed on it and the 50% and 250% steps lie on labelled grid lines,
so the mask uses those values exactly; where the drawn 120% step sits short of
its printed value, the printed value is used. PEP is the burst's peak envelope
power. With BL at 30 or 80 kHz, the fixed-service masks ask for no attenuation
within 24 kHz of audio, so they report "not testable within the audio
bandwidth".

`winlink-acceptance` gives the Winlink screen's own verdict: it takes the
screen's burst cut and widths at 48 kHz and its split between bursts of at
least 2 s and shorter ones (`within-ceiling`, `short-bursts-above-ceiling`,
`above-ceiling`). It needs 48 kHz audio and refuses `--silence-db`.
The report also gives the strongest level beyond the out-of-band boundary, with
no verdict: the spurious-domain limits depend on transmitter power and lie
outside this audio.

`--mask-points PCT:DB,...` declares any other mask as attenuation over offset
from the centre in percent of the necessary bandwidth. Its margin carries no
verdict. The adjacent band ratios, lines, CCDF and transients have no
written limit here and carry no verdict.
