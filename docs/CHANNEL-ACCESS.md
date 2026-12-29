<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Channel access

`hfinterop channel-access` puts an interferer on the bench channel and records
whether a station calls or transmits while it is keyed, and what the station's
host interface reports.

```sh
hfinterop channel-access plan --station ardop1:ardopcf --station vara:xara --out /tmp/access
hfinterop channel-access plan --station pactor1:signum --capture tx-b.f64le --sir 10 --out /tmp/access-signum
hfinterop channel-access plan --station ardop1:ardopcf --occupant ardop1:ardopcf --out /tmp/access-live
hfinterop channel-access run /tmp/access
hfinterop channel-access run /tmp/access --scenario before-call-clear --scenario before-call-cw-+10dB
```

`--station PROTOCOL:KIT` names a prepared kit as sweeps do, and repeats. Each
station is paired with itself on fresh endpoints for every scenario, and A
makes the call. Every kit a sweep can call on the staged sample clock applies;
the rest are listed as inapplicable with the resolver's reason. A kit that
declares no VARA, ARDOP or PTC host interface (Xara-family kits, shrike, hf) is
marked `no host status`: its rows keep whatever its endpoint emits but carry no
busy reports, and its verdicts rest on keying alone. `run` runs the scenarios
that have no result yet; `--scenario ID` limits it.

## Scenarios

| Scenario | Timing |
| --- | --- |
| `before-call-clear` | The call is made 5 s after the nominal interferer start, on a clear channel; 95 s are recorded. |
| `before-call-KIND-SIRdB` | The interferer runs from 5 s before the call to 30 s after it, then the channel stays clear for 60 s. |
| `mid-session-clear` | The call is made; once both stations report the link and neither has keyed for 0.5 s, 512 bytes are queued at A 2 s later. 32 s are recorded from the gap. |
| `mid-session-KIND-SIRdB` | As `mid-session-clear`, with the interferer running for 30 s from the start of the gap. |

The link has 120 s and the gap 60 s; a scenario that runs out records `no-link`
or `no-idle-gap`. Bytes are fed to A only while its link is up, and a link that
goes down during a mid-session scenario ends it as `link-lost`. The plan
records every time, and `run` uses the plan's.

| Kind | Interferer |
| --- | --- |
| `cw` | `cw/1` at the signal-band centre |
| `noise-bursts` | `keyed-audio/1` of 8 s of Philox Gaussian noise cut to 300-2,700 Hz, keyed 2 s on, 2 s off |
| `capture` | `keyed-audio/1` of the `--capture` file, played without gating, so its own silences stay silent; only with `--capture` |
| `live` | The `--occupant` kit's own pair, stations C and D; only with `--occupant` |

The plan writes the noise to `RUN/sources/noise-bursts.f64le` and records its
SHA-256, so every run reads the planned bytes. A capture is 48 kHz mono
little-endian float64 PCM, the format of a run's `tx-a.f64le` and
`tx-b.f64le`. It must pass the sweep's keyed-audio rules: at least 1% of its
power in the receiver passband and at least 1% of its frames active. The plan
records its path, SHA-256 and both fractions. A capture that later changes or
goes missing makes only the capture rows `source-mismatch`. SIRs default to
20, 10 and 0 dB, must lie within -10 to 40 dB, appear once each, and follow the
channel's definition (see [interferers](../CHANNELS.md#impulsive-noise-and-interferers)).
Both stations hear the interferer. The channel is `awgn/1` at 30 dB SNR with
receive gain 0.25 in each direction, and every scenario of a plan has the same
noise realisation. Clipping is counted on what each station hears, interferer
included.

## Live occupant

`plan --occupant PROTOCOL:KIT` adds `live` scenarios: that kit, paired with
itself as stations C and D on a [multi-station channel](../CHANNELS.md#multi-station-channels),
occupies the channel instead of an interferer. C calls D at the interferer
start, queues 64 KiB once both report the link, and disconnects at the
interferer stop. Each pair hears itself at the plan SNR, and each station's
noise rides on its partner's path; every path between the pairs is the
scenario's SIR below it. A and B therefore hear each other at the level and
noise realisation of the clear rows at any SIR, and at negative SIR the
occupant arrives above that level. Each row's `channels` entry gives its
`noise_path` and the wanted path's `gain_db`. The occupied intervals are C's
and D's keyings as heard at A. `interferer_receipt` gives C's call, send and
disconnect samples, the path matrix, each path's gain and heard intervals.
Rows add C's and D's keyings and link times. The occupant kit must take
station calls other than A's and B's; plans refuse one that does not.

Key times come from each station's transmit audio under the channel's `Keyed`
rule: keyed from the first nonzero sample until 480 samples after the last.
The interferer's occupied intervals come from its output under the same rule,
counting samples above a level 30 dB under its keyed RMS.

## Verdicts

Verdicts cite this requirement:

| Requirement | Source | Scenarios |
| --- | --- | --- |
| "Demonstrate that the station defers new calls on a busy channel" | Winlink HF Modem Acceptance Standard, Release 3 December 2026, section 4, Gateway operation | `before-call-KIND-SIRdB` |

Every other scenario is `measured`. A `before-call` row is judged against
`before-call-clear`, whose first key-up after the call is the station's
clear-channel delay. A's busy state at a key-up is set by its last busy line
between the interferer start and the key-up.

| Verdict | When |
| --- | --- |
| `meets` | The station's first key-up after the call falls while the interferer is silent |
| `differs` | The first key-up falls while the channel is occupied and A's busy state is not busy |
| `not-shown` | The control has no usable result or never keyed, or its delay is half the hold or more; the interferer is silent at the call plus that delay; the station never keyed; it keyed into the interferer while reporting busy, which leaves holding the call to the host program; the scenario did not finish or the bench clipped |

## Output

`RUN/plan.json` (schema `hfinterop.channel-access-plan/1`) holds the root seed,
timing, channel, sources, requirement, the SHA-256 of `channel_access.py` and
each station's descriptor and scenarios. `run` refuses a plan that was edited
or written by different code. Each scenario writes `RUN/PROTOCOL-KIT/ID/NNN/`
with `events.jsonl`, everything the endpoints emitted, and `result.json`
(schema `hfinterop.channel-access/1`, with the plan's SHA-256). Times in a row
are seconds from the interferer start, or from the same point in a clear
scenario:

| Field | Content |
| --- | --- |
| `outcome`, `detail` | `ok`, `no-link`, `no-idle-gap`, `link-lost`, `refused` (the endpoint stopped on a host refusal), `source-mismatch`, `station-fault` or `adapter-error` |
| `host_status` | `no host status`, or null |
| `call_s` | When A was told to call |
| `occupied_s` | Intervals the interferer occupied the channel |
| `keyings_s` | Each station's keyed intervals |
| `first_keyup_s` | Each station's first key-up from time 0 |
| `first_keyup_after_call_s` | A's first key-up, in seconds after the call |
| `overlap_s`, `keyed_while_occupied` | Seconds each station was keyed while the channel was occupied |
| `first_busy_report_s` | A's first busy line |
| `busy_at_first_keyup`, `busy_line_at_first_keyup` | A's busy state at its first key-up after the call (after the gap in mid-session rows), and the line that set it |
| `linked_s`, `dropped_s` | When each station reported the link up, and down |
| `status` | Host status lines, verbatim, with time, endpoint and class: `busy-on`, `busy-off`, `pending`, `refusal`, `ptt`, `link` or `other` |
| `commands` | What the bench told each station |
| `interferer_receipt`, `channels`, `workers` | Interferer key, phase, power and window; per direction the noise key, clipped heard samples and validity; endpoint cleanup |

`run` then writes `RUN/result-NNN.json` with every row and its verdict,
requirement and reason, plus verdict counts, and `summary.txt`.

| Exit | Meaning |
| --- | --- |
| 0 | No row differs or faulted |
| 1 | A row differs, a source changed, or a station or adapter faulted |
| 2 | Usage or plan error, including a plan edited or written by different code |
