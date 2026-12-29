<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Contact steps

`hfinterop contact-steps` runs connected-mode contacts between two stations:
A calls B, sends data to B, B sends data to A, and A disconnects. Each
delivery is compared byte for byte. Each scenario adds one step: one keyed
transmission is lost, or the speed is changed while data flows.

```sh
hfinterop contact-steps plan --pair vara:opennms --pair ardop1:ardopcf/m0lte --out /tmp/steps
hfinterop contact-steps plan --pair vara:speedbird --lose ack:B:2 --lose A:5 --snr-step 30:15 --out /tmp/steps-2
hfinterop contact-steps run /tmp/steps
hfinterop contact-steps run /tmp/steps --scenario lose-data-A1
```

`--pair PROTOCOL:KIT[/KIT]` names prepared kits as sweeps do. A single kit is
paired with itself. Every kit that a sweep can run on the staged sample clock
applies. The contact runs at the widest bandwidth setting the two kits share,
up to 2,400 Hz. `run` runs the scenarios that have no result yet, and
`--scenario ID` limits it to the named ones.

## Scenarios

| Scenario | Step |
| --- | --- |
| `control` | none |
| `lose-PHASE-SIDEN` | the Nth keying from station SIDE in PHASE is lost |
| `speed-host-SIDE` | when B delivers A's data the second time, the bench sends the bandwidth command to station SIDE |
| `snr-FROM-to-TOdB` | the contact starts at FROM dB SNR; when B delivers A's data the second time, the SNR steps to TO dB |

`--lose [PHASE:]SIDE:ORDINAL` declares a loss, and can be repeated. The
default set is `connect:A:1`, `connect:B:1`, `data:A:1`, `ack:B:1`,
`close:A:1` and `any:B:3`. The phases are:

| Phase | Counts keyings of SIDE from | Withdrawn when |
| --- | --- | --- |
| `any` | the start of the contact | never |
| `connect` | the CONNECT command | both stations report the link |
| `data` (A only) | the offer of the A to B data | B holds every byte |
| `ack` (B only) | the offer of the A to B data | B holds every byte |
| `close` | the DISCONNECT command | both stations report the link down |

A keying runs from a nonzero transmit sample until 480 samples after the last
one, as in the channel's `Keyed` rule. The bench zeroes every transmit sample
of the selected keying before that station's channel, through the channel's
`Script`. The receiver's noise is unchanged, so for that span it hears noise
alone, apart from the channel filter's response to a neighbouring keying that
starts or ends within 1,792 samples of it. A loss that the phase ends before
is `not-reached`.

The host-commanded step sends the command that both adapters forward to their
modem:

| Kits | Command |
| --- | --- |
| opennms, speedbird | `BW{hz}` |
| ardopcf, ardopb, m0lte, besra, ardop2-tnc, besra-burst | `ARQBW {hz}MAX` |

`{hz}` is the narrowest other setting the two kits share. Otherwise
`speed-host-A` and `speed-host-B` are not applicable, and the plan gives one
of these reasons: the adapter's host commands are a closed set without a
bandwidth command, the kit has no host interface, its host interface has no
speed or bandwidth command, or the kits share only one bandwidth setting. The
bench never emulates the command.

Once the bench has sent the command, the ARDOP endpoints record a `BW` report,
a Burst `CMD BW` report or a second connected report with the same remote
call in `step.bandwidth_changes`, and the VARA-style endpoint records a second
connected report with the same calls. In any other contact, such a report
still ends it as `station-fault`.

Rates before and after a step count the bytes B delivers. The before window
runs from B's first delivery of A's data to its second, when the step fires;
the after window runs from A's first keying after the step to the end of the
transfer. A step is `not-reached` if B delivers fewer than two times before
the transfer ends.

The channel-driven step fades both transmitters through `Script.fade`, so the
SNR at each receiver changes by the step's size, 2,400 samples after the step
sample. The received signal level changes with the SNR; the noise level stays
fixed. FROM and TO must lie between the bench SNR and 60 dB below it. By
default the SNR steps from 30 to 10 dB and from 10 to 30 dB. A step that falls
after the A to B transfer has finished is `not-reached`.

The channel is `awgn/1` at 30 dB SNR with receive gain 0.25 in each direction.
Every scenario in a plan uses the same noise realisation. Each direction
carries 2,048 bytes. After the B to A transfer the bench waits until neither
host reports queued bytes and nothing has been delivered for 2 s, for at most
60 s, then sends DISCONNECT. Keyings in that wait are recorded. The limits are 120 s for the link, 600 s for
each transfer and 60 s for the close, and 5 s are recorded after the close.

## Output

`RUN/plan.json` (schema `hfinterop.contact-steps-plan/1`) holds the root seed,
timing, channel, data size, the SHA-256 of `contact_steps.py` and
`channel_access.py`, and for each pair its descriptors and scenarios. A
scenario that does not apply is marked as such, with the reason. `run`
refuses a plan that was edited or written by different code.

Each scenario writes `RUN/PROTOCOL-KIT-KIT/ID/NNN/`, containing
`events.jsonl` and `result.json` (schema `hfinterop.contact-steps/1`). Times
are seconds from the call.

| Field | Content |
| --- | --- |
| `outcome`, `detail` | `ok`, `no-link`, `link-lost`, `timeout`, `integrity-failure`, `close-timeout`, `refused`, `station-fault` or `adapter-error` |
| `phases` | Start and end of `connect`, `data-A->B`, `data-B->A`, `idle` and `close` |
| `idle_before_close` | Seconds the bench waited before DISCONNECT, whether it ended before the cap (`settled`), which hosts reported their buffer, and each station's keyings in the wait (count and seconds) |
| `keyings_s` | Each station's keyed intervals, as transmitted |
| `transfers` | Per direction: offered and completed times, delivery times with running byte counts, bytes delivered, and whether every delivered byte matched |
| `speed_reports` | Host lines that report speed, bandwidth or mode, verbatim, per station |
| `status`, `commands` | Host status lines and what the bench told each station; data commands appear as `SEND (n bytes)` |
| `linked_s`, `dropped_s` | When each station reported the link up, and when it reported it down |
| `channels` | Per direction: the noise key, clipped samples, validity, and the `Script` receipt with its fades, losses and lost spans |
| `step` | The planned step and its own `outcome` (fields below) |

| Step | `step.outcome` | Other fields |
| --- | --- | --- |
| lose | `lost`, `not-reached` | `keying` (start, end, length, samples, the span silent at the receiver, its ordinal from its station), `phase`, `next_keyings_s` per station, `silence_s` and `resumed_by` (the station that keyed next), `waited_s` per station, `repeats_before_reply` (keyings from the same station before the other one keyed), `result` |
| host | `applied`, `refused`, `not-reached`, `not-applicable` | `command`, `sides`, `at_s`, `host_replies`, `bandwidth_changes` per station, `before_window_s` and `after_window_s`, `bit_rate_before` and `bit_rate_after` (bits delivered to B per second in each window), `result` |
| snr | `applied`, `not-reached` | `from_db`, `to_db`, `at_s`, `heard_at_s`, `before_window_s`, `after_window_s`, `bit_rate_before`, `bit_rate_after`, `result` |
| control | `control` | none |

`run` then writes `RUN/result-NNN.json`, which holds every row, including the
not-applicable and not-run rows with their reasons, together with outcome
counts. It also writes `summary.txt`.

| Exit | Meaning |
| --- | --- |
| 0 | No station or adapter faulted |
| 1 | A station or adapter faulted |
| 2 | Usage or plan error, including a plan that was edited or written by different code |
