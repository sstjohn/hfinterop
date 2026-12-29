<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Modem report

`hfinterop modem-report` runs one named implementation through every bench test
that applies to it and writes a report from the results.

```sh
hfinterop modem-report plan kestrel --out report-kestrel
hfinterop modem-report run report-kestrel
hfinterop modem-report render report-kestrel
```

`plan IMPL --out DIR` resolves the implementation and each peer the way the
tools will, and writes `DIR/plan.json` (schema `hfinterop.modem-report-plan/1`):
each section's commands with fixed seeds, the peers it pairs with, a time
estimate and its basis, and every test that does not apply with the reason. A
peer that is not set up, or whose adapter the tool would refuse, is listed with
the tool's reason and the rest go ahead. It prints the sections and the total.
`--replicates` sets the sweep's replicates per cell (default 10).
`--passband [LABEL=]LOW:HIGH` and `--passband-width [LABEL=]HZ` record a
passband or width the implementation declares, for every bandwidth setting or
for the setting LABEL (such as `500 Hz`); a label that names no setting is
refused. `--interferer-source PATH` declares the keyed-audio interferer, 48 kHz
mono float64 PCM; the plan records its path and SHA-256, and `run` refuses a
file that changed since planning. The same file is channel-access's
`--capture`. The plan's hash covers the plan, its
declarations and every input file it wrote.

| Section | Tool | Applies to |
| --- | --- | --- |
| Channel validity and sounding receipts | `channel-validate --extended`, `channel-sound` | any implementation with a sweep |
| Winlink screen, speed and weak paths | `winlink plan`, `run`, `integration`, `report` | each protocol the screen accepts the implementation on |
| Transmit emissions | `emissions --winlink-run` on the speed screen | each Winlink screen |
| Passband | `sweep run`, then `emissions --sweep-run` | each protocol: one clean-channel self-pair transfer per bandwidth setting, giving its 99% occupied band, judged only against a passband declared on `plan` |
| Interoperability sweep | `sweep plan`, `sweep run` | one sweep per peer of the same protocol, holding the cross pair and the peer with itself, and one for the implementation with itself; both callers, clean channel plus AWGN and three Watterson presets from 0 to 30 dB |
| Table-level session matrix | `matrix-v02` | VARA stations with a matrix fixture |
| Burst contacts | `--kit ardop contacts`, `contacts-table` | ARDOP Burst, against each Burst peer |
| MIL-STD-188-110 messages | `--kit willt125 matrix --controls` | `willt125` and `bateleur` |
| 2G ALE decoding | `--kit linuxale run` | `linuxale` |
| Host interface robustness | `fuzz host --kit` | kits with a VARA, ARDOP or PTC host interface |
| Physical-layer bit error rate | `--kit willt125 ber --requirement ROW` | `willt125` and `bateleur`: each row of the MIL-STD-188-110C serial-tone performance table on its bench channel, every sender and receiver pair; a row without a bench channel is listed not testable |
| Real-time behaviour | `sweep run` with `realtime` | each protocol: the implementation with itself on the clean channel, 3 sessions with 20 ms blocks and the CPU kernel, then 3 paced against the wall clock |
| Interference and audio faults | `sweep run` | each protocol: the implementation with itself, 5 sessions each at 15 dB SNR with noise only, co-channel CW at 10 dB SIR, Class A impulsive noise (A 0.1, Γ 0.1, 10 ms), and declared dropouts, slips and underruns; co-channel keyed audio at 10 dB SIR from the file declared with `plan --interferer-source`, not testable without one |
| Rig front ends | `sweep run` | each protocol: the implementation with itself, 3 sessions each on the clean channel and `watterson-moderate/1` at 20 dB SNR, through `ideal/1`, `data-wide/1` and `ssb-narrow/1` on both stations |
| Channel access | `channel-access run` | each protocol whose `channel-access` plan takes the station; the plan is written at planning with the report's seed, its default SIRs and timing, and the `--interferer-source` file as `--capture`. A capture that was not declared, or that the tool refuses, leaves the other scenarios planned; its calls read not testable with the reason and do not hold the section incomplete |
| Contact steps | `contact-steps run` | each protocol whose `contact-steps` plan takes the station with itself; the plan is written at planning with the report's seed and the tool's default steps |

Sections other than Passband use one setting per protocol: the widest the implementation
offers at or below the Winlink occupied-bandwidth ceiling of 2,400 Hz, else the
narrowest. Estimates are rough: sweeps take each cell's simulated horizon from
the expanded sweep plan, at one simulated second per wall second, plus cleanup;
`matrix-v02` cells count at their 120 s timeout; the channel receipts and
emissions are assumed figures. Process launches and cold compiles are not
counted.

`run DIR` runs the sections in order, each in `DIR/sections/ID` with its
tool's own result files, a log per command and `state.json`. It skips commands
that finished, resumes a sweep or Winlink run where it stopped, and refuses a
plan that changed or a directory run under another plan. A sweep whose latest
summary still has cells to run is incomplete and resumes on the next run. A
tool that refuses at run time ends its section and the run goes on. Ctrl-C
reaches the running tool, which cleans up before `run` stops. Exit 0 when every
section finished, 1 otherwise, 130 when interrupted.

`render DIR` reads only `plan.json` and the result files. It writes
`report.json` (schema `hfinterop.modem-report/1`) and `report.html`, a
self-contained page whose charts each carry a table view. A section whose
results cannot be read is marked unreadable with the error. A section with a
planned BER row, sweep session or channel-access scenario that has no result,
or that the bench could not carry out, reads incomplete and names each one. A
channel-access station fault counts as not measured, since the bench cannot
tell it from a fault of its own, and its call reads not testable. The report gives:

- conformance per written standard and clause, and to each declared passband,
  as passed, did not pass, not testable or inconclusive;
- differences against each peer by calling side, as each tool counts them. A
  clean-channel sweep failure between two implementations counts only where
  both delivered every session with themselves; otherwise the cell says why it
  was not counted. Each implementation's failures with itself are shown apart;
- completion probability and throughput against SNR per channel model, the
  emission spectrum against its mask, host-interface outcomes, and time to
  deliver and turnaround;
- bit error rate per table row, one chart per mode with its rows in order of
  SNR, every pair with the one-sided bounds its verdict uses and the row's
  required BER; zero errors sit on a floor labelled 0. The named
  implementation's own pair gives the verdict;
- CPU per audio second, per-block CPU and service percentiles, peak memory, and
  paced missed deadlines and capture overruns, marked wall-clock and not
  repeatable;
- delivery and time to deliver under each interference condition and the
  fault set beside noise alone, marked measured, with each fault as realized;
- delivery share with its 95% interval and time to deliver per channel and
  rig front end, marked measured;
- for channel access, each call before an occupied channel judged as the tool
  judges it, against the Winlink busy-channel requirement and the clause it
  cites; a timeline per scenario of the interferer's occupied spans, each
  station's keyings, busy reports and the bench's commands; and a table of first
  key-up, time keyed while occupied, busy state at key-up and outcome;
- for contact steps, a table per scenario of the step, the contact's and the
  step's outcomes, the lost keying, which station keyed next and after how
  long, and the transfer times; a timeline per contact of keyings, the lost
  span, speed reports and the bench's commands;
- every peer with its recorded pins and receipt hash, the plan hash, the
  harness at planning and at rendering.

A new result schema joins the report as one reader in `modem_report.py`'s
`READERS` and its section in `plan_sections`.
