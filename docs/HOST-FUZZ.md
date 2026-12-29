<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Host interface robustness

`hfinterop fuzz host` drives one implementation through its host interface with
generated input and records what each case did.

```sh
hfinterop fuzz host --kit opennms --out /tmp/fuzz-opennms
hfinterop fuzz host --kit ardopcf --count 52 --out /tmp/fuzz-ardopcf
hfinterop fuzz host --kit signum --protocol pactor2 --out /tmp/fuzz-signum
hfinterop fuzz host --interface vara --out /tmp/fuzz-kestrel-server \
    --launch 'python -m hfmodem.kestrel.host.run_server --cmd-port {port} --data-port {data_port} --quiet'
```

## Targets and seams

A target's seam is how host bytes reach the implementation. It is recorded in
`result.json` and at the top of `summary.txt`.

| Target | Seam | What the implementation receives |
| --- | --- | --- |
| `--launch`, `--connect` | raw-stream | Every byte on its own TCP host ports, as sent |
| `--kit signum` | raw-stream | Every byte through the seam's host input (PTC: WA8DED host mode with the SCS CRC extension, JHOST4) |
| `--kit ARDOP_KIT` | bench-framer | Command lines and data frames after the bench's ARDOP framer splits them |
| `--kit opennms`, `--kit speedbird` | line-per-write-adapter | Each whole command line in one write to its host server; the adapter is that server's only client |
| `--kit kestrel` | in-process-dispatch | Each command line dispatched in process, with no host socket; data goes to the modem's transmit queue |

On every seam but raw-stream the seam does the framing, so split-write,
pipelined, interleave, missing-terminator and data-framing cases are `not-run`
there and get no verdict. Cases a seam cannot carry at all (binary in an adapter
line, a reconnect with no socket, input the ARDOP framer refuses) are `not-run`
with the reason. Xara-family kits have no host server.

`--kit` starts a fresh endpoint for every case through the launch path its
sessions use. Kit endpoints run on the bench's sample clock, so `--bound` and
pauses are simulated time. The signum seam answers each host write at once and
its core is not ticked: pauses and the bound do not advance its time.

`--launch COMMAND` starts the implementation's own TCP host server for every
case, replacing `{port}` and `{data_port}` (`{port}` + 1) with free loopback
ports, and waits up to 30 s for them. Its output goes to the case's
`endpoint.log`. Examples:

```sh
# Kestrel's host server with its loopback modem
--launch 'python -m hfmodem.kestrel.host.run_server --cmd-port {port} --data-port {data_port} --quiet'
# opennmsmodem with its null audio backend, which cannot transmit
--launch 'opennmsmodem --call N0CALL --hf 500 --audio null --port {port} --kiss-port off --quiet'
# ardopcf; CAPTURE and PLAYBACK must name audio devices that reach no radio
--launch 'ardopcf {port} CAPTURE PLAYBACK'
```

`--connect HOST:PORT[:DATAPORT]` reaches host ports already listening; every
case opens new connections to the same process, so state carries between cases.
The data port defaults to the command port plus one.

Point `--launch` and `--connect` only at a dedicated instance with no rig or
transmitter attached: cases change station settings, and some call a station
(`CONNECT`, `ARQCALL`, PTC `C`). Those calling cases are `not-run` on TCP targets
unless `--allow-calls` is given. TCP timing is best effort: writes go out with
Nagle off and at least 20 ms apart, but the stack may still merge or split them.

## Cases

Each case has an id such as `vara-0007-split-write`: interface, index and family.
The case content derives from the root seed and index alone, so
`--seed SEED --case ID` replays it; `--replay cases/ID/case.json` replays a
recorded case as stored. `result.json` records the root seed; without `--seed` a
fresh one is drawn. `--count` defaults to two cases per family and `--start`
picks the first index. PTC cases address host-mode channel `--channel` (default
4, the channel signum sessions use); SCS PTC modems put PACTOR on channel 31
unless their PTCH command moves it, so give `--channel 31` for one of those. The
channel is recorded as `ptc_channel` and must be given again to replay by id.

| Family | Input |
| --- | --- |
| valid-command | A command from the grammar |
| unknown-verb | A verb outside the grammar |
| invalid-argument | A known verb with an argument the grammar does not allow |
| oversize-line | A command line of 255 to 16,384 bytes |
| missing-terminator | A command, a pause, then its CR |
| split-write | One command in two to five writes with pauses |
| pipelined | Several commands in one write |
| binary-in-text | Control and high bytes inside a command line |
| case-and-space | Lower case, extra or leading spaces, tabs, an empty line |
| interleave | A command divided by writes on the data port |
| rapid-reconnect | Host connections closed and reopened in quick succession |
| out-of-state | Data before a connection, disconnect or abort while idle, a second call |
| data-burst | Up to 64 KiB on the VARA data port |
| data-framing | ARDOP data frames: zero length, truncated, 65,535 bytes, split prefix, two in one write |
| truncated-frame, bad-crc, bad-stuffing, length-mismatch, wrong-channel | JHOST4 frames with one fault each |
| repeated-toggle | The same JHOST4 frame sent two to four times |
| noise | Random bytes on the PTC stream |
| oversize-frame | A full 256-byte JHOST4 information frame followed by stray bytes |

The grammars hold the commands the bench already sends in its sessions. Cases
never send the probe verb; ZX-prefixed verbs stay clear of every grammar and of
device commands.

## Outcomes

After the case the runner waits `--bound` seconds, then sends a probe that must
still work: `VERSION` on the line interfaces, a host-mode poll on PTC. A reply
counts for the case only when it answers a command the case sent: a refusal,
`OK`, or a line starting with a verb sent.

| Outcome | Meaning |
| --- | --- |
| accepted | A reply that is not the interface's refusal |
| refused | `WRONG` (VARA), `FAULT` (ARDOP), a code 2 reply or a repeat request `AA AA AA 55` (PTC) |
| ignored | No reply, and the probe works |
| closed | The endpoint closed a host connection |
| hung | No probe reply within the bound, or a write or request stalled |
| crashed | The endpoint process exited or was signalled, or an in-process endpoint raised |
| wrong-state | The probe was answered, but not as the interface describes |
| not-run | The seam cannot carry this input, or its adapter stopped on it; the reason is recorded |
| harness-error | The bench failed; the reason is recorded |

When a kit's adapter or worker exits, the runner reads its log: an adapter
reporting that the host server closed its port gives `closed`, other adapter
stops and ARDOP framer refusals give `not-run`, and bench assertions give
`harness-error`. Signals and other exits stay `crashed`.

Where a written interface description states the effect, the case carries the
requirement and its source, and the summary marks it `meets` or `differs`:

| Requirement | Source |
| --- | --- |
| A command ends at its CR, however the stream is divided (split-write, pipelined) | Host Interface Spec for WL2K supported Protocols/TNCs (2017-11-09), section 4.1 |
| Commands are case insensitive (lower-case variant) | Same, section 4.1 |
| ARDOP: improper syntax or parameter values are answered `FAULT` (unknown-verb, invalid-argument) | Same, appendix C |
| PTC: a repeated sequence toggle gets the previous response unchanged | Same, appendices A and B |

Other cases record behaviour only.

## Output

`--out` holds `result.json` (seam, root seed, target and receipt, outcome
counts, crashed and hung counts, requirements checked and differing, one row per
case), `summary.txt`, and `cases/ID/` with `case.json` (operations, probe,
requirement, outcome, observations) and `transcript.jsonl`: everything the
transport sent and received, by phase, as the seam carried it.

| Exit | Meaning |
| --- | --- |
| 0 | No case crashed, hung, differed from a stated requirement or met a harness error |
| 1 | A case differed from a stated requirement, or a harness error |
| 2 | Usage or setup error, including an unreachable `--connect` port |
| 3 | A case crashed or hung the implementation |
