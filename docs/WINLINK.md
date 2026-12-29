<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Winlink acceptance screen

`hfinterop winlink` runs the software bench screen of the Winlink HF Modem
Acceptance Standard, Release 3 December 2026, on any prepared kit with a staged
adapter. It fixes the run matrix, checks the bench, times every trial from the
call command, scores the results and writes the screening record of section A4.

Read the standard for the rules themselves; section numbers here refer to it.
A pass here is a pre-submission result. Acceptance also needs the standard's
validation on a hardware IONOS bench, its review and its pilot.

## Run a screen

Prepare the kit first, as its guide describes. Then plan, run and report:

```sh
hfinterop winlink plan --modem vara:kestrel --bandwidth 2300 --path speed --out /tmp/speed
hfinterop winlink run /tmp/speed --workers 3
hfinterop winlink report /tmp/speed
```

`plan` writes every cell, sender, seed and payload hash to `plan.json` before the
first call. `run` continues where it stopped, so repeat the same command to
resume. `--budget-seconds` and `--limit` bound one invocation. `report` can run at
any time; each one goes to a fresh numbered directory.

| Path | Attachment | Deadline | Scored cells | A cell qualifies with |
| --- | --- | --- | --- | --- |
| `speed` | 120,000 B | 10 min | +20, +25, +30 dB in WGN, MPG, MPP | 5 of 5 verified and the target rate |
| `weak` | 32,000 B | 40 min | 0 dB in MPG, MPP; WGN recorded | 4 of 5 verified and 1,500 B/min |

The speed path needs two qualifying points of three in every profile.
`--series validation` uses section 2's 20 trials a cell, with 19 (speed) or 18
(weak) verified. That rehearses the counts; it is not the validation. `--sweep` adds
section 5's +30 to 0 dB characterization, recorded and never scored.
`--cell MPP:20` runs one cell of the same plan and leaves the rest open.

A speed screen is 45 trials and up to 7.5 simulated hours; a weak screen is 15
trials and up to 10. Real time and memory depend on the kit; try one cell with
`--cell` first. Trials run side by side, one core each.

## What a verdict means

| Verdict | Meaning |
| --- | --- |
| `pass` | Every scheduled trial ran, on calibrated and unchanged evidence, and every profile has enough qualifying points. |
| `fail` | Some profile can no longer reach its count, whatever the open trials do. |
| `incomplete` | Anything else: trials are missing, a point is uncalibrated, or evidence was changed. |

The record adds supplementary statistics that no verdict reads. Each complete
scored point gets an exact one-sided 95% lower bound on its delivery
probability, alone and simultaneously over every point the path schedules (9
for speed, 2 for weak). Each profile with two or more complete SNRs gets the SNR
at 50% and 90% delivery, as [sweeps estimate it](../CHANNELS.md#verdict-statistics).

Exit codes for `run` and `report` are 0, 1 and 3 in that order. Rates are
compared as exact integers: a rate equal to its target qualifies. A trial whose
attachment is late, incomplete or altered counts zero bytes and the full deadline.
What happens after the last byte is verified, such as a poor disconnect, is
recorded and does not change the score.

Once a call has an outcome it is final. That includes a station program that
stops during the call, or stops answering for 15 minutes: it is a loss,
`station-fault`, with the program's own error.
A kit can name the link mode its deliveries must land on, read from each
modem's own link state. A delivery that lands while either station is on another
mode ends the call as `link-mode-fallback`, a loss.

When a modem reports its link mode, the record splits each call by mode: the
bytes the receiving station took on each, the share, when the call first reached
it, the time spent on it and the rate on that mode alone, beside the whole-call
rate the standard scores. Each cell gives the totals, median shares and per-mode
rates. The split changes no verdict.
Only a bench fault is repeated on the next `run`: a channel or recording error, a
full disk, a wall-clock timeout, a station ended from outside, or an interrupted
command. Those attempts stay in the record with their reason.

`ledger.jsonl` notes when each attempt starts and the hash of its result. A result
that was edited, removed or added by hand is refused, and that trial is not run
again; start a new run instead. The ledger catches accidents and shortcuts. It is
not a signature.

## Channel and calibration

Both directions use the same profile and SNR, with separate fading and noise. Every
trial has its own channel index under the plan's root seed.

- **Fading:** the taps of [`hfinterop.channel/1`](../CHANNELS.md#channel-definitions):
  `watterson-good/1` for MPG and `watterson-poor-midlat/1` for MPP. Doppler
  spread is two standard deviations of the Gaussian spectrum. The IONOS 2.05
  firmware's filter puts its nominal spread at 2.05 to 2.07 standard
  deviations, so on this definition it measures 0.97 to 0.98 of nominal.
- **Passband:** one 300-3,300 Hz band-pass on signal and noise. It is flat inside
  the band and 60 dB down 60 Hz outside it.
- **SNR:** mean signal power over keyed audio against noise power in those
  3,000 Hz. The scale is not the 2,500 Hz one that sweeps and throughput use by
  default.
- **Levels:** a fixed 0.25 receive gain. A trial with a clipped sample is refused.

`run` prepares the bench before scoring anything:

1. It makes one clean 4,096-byte transfer in each direction, with SHA-256 checked.
2. It sends the recorded transmit audio through a fresh copy of the channel and
   compares every received sample. Audio that got round the channel, in the call
   or the return, would show here.
3. It plays the modem's own keyed audio through 256 or more fades a profile, sets
   the dial, and measures again on as many others. Both directions must land
   within 1 dB, with a standard error under 0.25 dB, or the point cannot qualify.

Most adapters send every burst at one RMS. An adapter with one fixed gain, as a
radio has, sends data bursts below its short answers, and that gap moves with the
speed the modem picks. Stations are then calibrated separately as sender and as
receiver. One unscored pilot transfer in each cell carries a full attachment and
supplies the levels the modem uses there; the clean transfers' levels stand
only where a pilot station never keyed. A cell whose trials then average more than
1 dB from their set SNR does not count.

In white noise there is no fading to average, so each trial's own SNR is held to
the same 1 dB. A trial outside it is refused, whatever its outcome, and is not run
again. The record says which side moved, from the bench's own measurements: how
far the keying station's in-band mean power sat from the level calibration
measured for it in that role, how far the noise power sat from the noise
calibration measured at the same dial, and calibration's own error. The three
sum to the miss. Noise off by more than six standard deviations of the two
readings is a bench fault; otherwise the larger of the station's keyed offset and
calibration's error accounts for the miss. Each refused trial's
`snr_attribution` in `record.json` carries these figures, an addition to the
`hfinterop.winlink-record/1` fields. In MPG and MPP a single trial's SNR moves with
its fades and is only recorded.

### The IONOS port

The standard recommends Ion HF's Rust port of IONOS firmware 2.05. Build it once,
then plan with `--channel ionos`:

```sh
hfinterop winlink setup-ionos
hfinterop winlink plan --modem vara:kestrel --bandwidth 2300 --path speed --channel ionos --out /tmp/ionos
```

Setup fetches the commit in [ion/pin.json](../ion/pin.json), or checks the checkout
given with `--source`. It runs the port's own tests and builds a pipe around the
unchanged library. It needs a Rust toolchain with edition 2024 and no crates. The
port's low-pass has no 300 Hz edge, so its output also goes through the band-pass
above. The port keeps the firmware's path gains, so two-path channels arrive
above the set level; calibration measures that and moves the dial.

## Harness

The harness runs a B2F peer-to-peer session between two stations with
hfmodem's `hfmodem.winlink` code. The caller sends one message with the
attachment. The clock runs from the call command to the last byte of a verified attachment.
Closing the session is recorded separately.

ARDOP Burst stations report the bytes the other side has not confirmed, so they
are fed from a 64 KiB window of those instead of the shared feeder. `plan --call`
chooses between a Burst call from the first frame, the default, and an ARDOP 1 call
that moves to Burst.

A PACTOR link is turned over when a station has nothing more to say, as a mail
program would. Each trial gives one call command. Host bytes use the bench's
[shared feeder](THROUGHPUT.md#workload-and-execution), but up to 48 KiB may wait in
a station instead of 16 KiB. A VARA sender sizes its turn by what is waiting, so
the smaller queue would charge the modem for a limit that a mail program doesn't
have.

## Integration checks

```sh
hfinterop winlink integration /tmp/speed --workers 3
```

| Scenario | What happens |
| --- | --- |
| `mail` | Both stations send a message in one session, then disconnect. |
| `cut-body` | The path dies 40% into an attachment. Both must unkey and drop the link by themselves within 15 minutes, then take a second call and finish the message once. |
| `cut-ack` | The path dies once the mail has landed. The repeated offer must be declined, leaving one copy. |
| `busy` | A call is ordered while time-reversed modem audio holds the channel for 30 s. The call must wait, then go. |

Results are `pass`, `fail` or `not-shown`, and join the run's record. A station
program that stops during a check fails it.

These checks drive the modem without a mail program in front of it. A modem that
reports a busy channel but still keys on command leaves holding the call to that
program, so `busy` is then `not-shown`. A kit adapter may also leave the busy
detector unconnected; check that before reading a `busy` failure as the modem's.

## Outside evidence

`hfinterop winlink requirements` prints every requirement, how it is checked and
what is still needed. These always need evidence from elsewhere, and a record
lists them without marking them met:

- the validation on a hardware IONOS bench, the review and any pilot
- a session between two Winlink Express stations, and one with an isolated test RMS
- push-to-talk release when the host program fails, and the PTT line itself
- the host API, sysop, deployment and support documents, and the installable build

## Readings where the standard leaves room

| Section | Question | Reading used |
| --- | --- | --- |
| 1, A1, A2 | The 2020 charts used the hardware box, levelled on signal peaks. A2 measures mean power. | A2. A waveform with high peaks therefore gets an easier test here than the charts imply. The record gives each trial's peak-referenced SNR beside it. |
| A1, A2 | The recommended port passes 0-3,300 Hz, but A2 asks for 300-3,300 Hz. | A2's passband, on either channel. |
| A2 | "3 kHz SNR" and band-limited noise. | Noise power between 300 and 3,300 Hz. The filter's skirts add under 0.1 dB, against the modem. |
| 3 | When is a delivery complete? | At the last byte of the verified attachment, not at disconnect. The deadline sample counts. |
| 3, A3 | May the operator call again inside a deadline? | No. One call command a trial; the modem's own retries are its business. |
| 3, 5 | Faulty trials: charged or repeated? | Bench faults are repeated and listed. Everything the modem does is charged, a crash included. |
| 2, A3 | Two of three points qualify but the third never ran: a pass? | No. Every scheduled trial has to run first. A fail can be settled earlier. |
| 3, A3 | "Disable modem-level compression", yet B2F compresses every message. | Modem compression off. B2F's own step stays; it adds 0.3 to 1% to random data. |
| 5, A3 | Is the +30 to 0 dB sweep part of the screen? | No. Section 5 puts it with validation, so `--sweep` is optional and unscored. |
| A3 | Weak path: WGN "for comparison". | Recorded, no threshold. |
| 4 | How is 99% bandwidth measured? | 0.5% of a burst's power outside each edge, for every keyed burst; a burst over 87 s is measured in 87 s pieces. Bursts under 2 s hold few symbols and scatter, so the widest longer one is given too. |
| 4 | How soon must a dead link be released? | No limit is given. The check allows 15 minutes and records the time. |
| 4 | Who defers a call on a busy channel, the modem or the mail program? | Either. The check passes only when the modem itself does. |
| 4 | Is the "proposed" 2.4 kHz ceiling a limit? | Reported as within or above. It does not change the path verdict. |
| A1, 3 | Drive "held fixed". | Most adapters set each burst to 0.12 RMS, which a radio would not. The record names this as a difference. Fixed-gain adapters keep one gain throughout. |
