<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Besra with Burst

This ARDOP kit runs hfmodem's Besra with ARDOP Burst. The ARDOP kit finds it
through [ardop-kit.json](ardop-kit.json), so `besra-burst` can be named wherever
a Burst kit can.

## Setup

The kit is pinned to hfmodem tag `v0.10.3`, the same pin as the ARDOP 1 `besra`
kit. Setup fetches the tag's archive and records the commit and hashes it
resolved to; it refuses while the tag is not published.

```sh
hfinterop --kit ardop setup besra-burst
hfinterop --kit ardop fidelity besra-burst --out /absolute/private/besra-burst-fidelity
```

To test an hfmodem commit of your own, set `HFMODEM_TREE` to a clean checkout and
`HFMODEM_COMMIT` to its full commit, and keep both set for every command below.
Setup then stages that commit's runtime packages, without hfmodem's tests. When
`HFMODEM_COMMIT` changes, setup and fidelity run again.

```sh
export HFMODEM_TREE=/absolute/path/to/hfmodem
export HFMODEM_COMMIT=$(git -C "$HFMODEM_TREE" rev-parse HEAD)
```

The ARDOP 2 kits (`ardop2-tnc`, `ardop2-tnc-alpha2`) run on Linux only; run
plans that include them in a Linux container or host.

## Turning Burst off

| Switch | How the bench drives it |
|---|---|
| `forced` | `ARQBW <width>FORCED` |
| `host` | `BESRABURST FALSE` |
| `start` | Besra starts with `options.burst = false` (`--no-burst`) |

## Scenarios

The shipped plans are inside the installed package:

```sh
plans=$(python -c 'import pathlib, hfinterop; print(pathlib.Path(hfinterop.__file__).parent / "ardop")')
hfinterop --kit ardop scenarios "$plans/burst-scenarios.toml" --list --out /absolute/private/burst-scenarios
hfinterop --kit ardop scenarios "$plans/burst-scenarios.toml" --out /absolute/private/burst-scenarios
```

Every kit the plan names needs setup and fidelity first: `ardop2-tnc` and
`besra-burst` for every Burst case, and `ardopcf`, `ardopb`, `m0lte` and `besra`
for the `ardop1-*` cases. For a first contact, prepare `ardop2-tnc` and
`besra-burst` and add `--only arqcall-1000:A`, which runs that case for its four
pairs with A calling.

[burst-scenarios.toml](../ardop/burst-scenarios.toml) names `ardop2-tnc` and
`besra-burst` as peers. A case runs each kit with itself and the two together
with each kit at A, or each kit against its `peers`, and leaves out a pair where
a station's kit lacks the case's `off` switch: the `host` and `start` cases run
only for pairs whose station B kit has that switch. Every pair of a case meets the same channel and station
seeds, as does a case named in another's `seeds_from`, and each pair runs twice,
once with each station calling; in one-way cases the caller sends. All run over
`awgn/1` at 25 dB unless a case says otherwise. Stations are half duplex: a
station hears silence from its first transmitted sample until 10 ms after its
last, as a PTT drops; `duplex = "full"` lets it hear while keyed. `--only CASE
...` selects cases, `CASE:A` or `CASE:B` one caller, and `--list` prints the
sessions.

| Kind | Passes when |
|---|---|
| `burst` | both stations name one Burst stream and report its width after the call, every byte arrives both ways, and both close reports match the delivered bytes |
| `classic` | the stations connect with `ARQCALL`, every byte arrives both ways, they disconnect, and neither reports a Burst stream |
| `refused-call` | at each station, every host command naming a suffixed callsign is answered within a second by a `FAULT` line naming that command, and the station does not key |
| `robust-word-loss` | after a fade a chosen keying is lost, every byte arrives, and both close reports match the delivered bytes |
| `identify` | during a one-way transfer longer than the ID interval, neither station goes longer than the interval plus 30 s without identifying |
| `receive-only-id` | after a one-way transfer and close, each station has identified and its peer's host was given an identification naming it |

Every check is scored at both stations. `cwid = true` starts both stations with
`CWID TRUE`. Every session lists each station's identification keyings and their
times.

`FAULT BURST DIGEST MISMATCH` from either station fails the session and is listed
as a finding.

Each session records the channel seed and both station seeds. A session that does
not pass keeps `a-to-b.wav` and `b-to-a.wav`, two channels each (sent, heard,
48 kHz), next to `result.json`, which holds both stations' host lines, and the
station logs. `table.json` collects the outcomes, and the time from connection to
the first delivered byte.

## Contacts

```sh
hfinterop --kit ardop contacts "$plans/burst-contacts.toml" --out /absolute/private/contacts --list
hfinterop --kit ardop contacts "$plans/burst-contacts.toml" --out /absolute/private/contacts --set short --jobs 4
hfinterop --kit ardop contacts "$plans/burst-contacts.toml" --out /absolute/private/contacts --set full --jobs 8
hfinterop --kit ardop contacts-table /absolute/private/contacts
```

[burst-contacts.toml](../ardop/burst-contacts.toml) names two Burst kits as
peers, `ardop2-tnc` and `besra-burst`, and crosses calls, widths, traffic and
channels. Each cell runs eight contacts: each kit with itself, and the two kits
with each at A, each calling from A and from B. Contacts with the same caller in
a cell meet the same channel and station seeds, so each station of a cross
contact meets what the same station of its own kit's self-pair met, and each
station of each self-pair is met by exactly one cross contact. A contact is
named `caller>callee`, with the calling station in parentheses.
`wall_per_second` gives each kit's wall time per simulated second, and a pair
takes its slower kit's.

Traffic is one way from the caller, both ways at once, or turns that alternate
from the caller. AWGN rungs hold a fixed SNR inside the contact's width. The other
channels sit on the top rung: Watterson fading, a frequency offset, a sound-card
clock difference, lost keyings, and a keying cut off mid-frame.

Plans run in shards: `--set short` is a quick pass over every dimension and the
`off` and `suffix` scenario cases for every pair, `--set seeds` runs the contacts
in the plan's `[seeds]` table again on `count` further seeds, `--set releases`
runs the short cells and every scenario case for the two kits in `[releases]`
(the ARDOP 2 releases), `--set extra` runs the contacts in `[extra]` on all eight
ways of their cell and on its seeds, each with its bytes changed or with
`max_key_s` set at each station whose kit takes a rig `max_key_s` (pairs where
neither does are left out), and `--set full` is the whole matrix and every
scenario case. `--jobs` shards run at once, each its own process at nice 19,
and a shard with a `done` file is skipped on a rerun. `--shard NAME` runs one
shard in place. `--list` prints the shards with the contact count, wall hours at
`--jobs`, and disk use.

Each contact records whether it connected; bytes sent, confirmed and delivered at
each end; throughput; seconds from connection to the first delivered byte; and how
it closed: `clean`, `timeout`, `fault` or `lost`.

| Outcome | Meaning |
|---|---|
| `complete` | a Burst stream at both ends, every byte delivered, a clean close |
| `stayed-classic` | connected, but neither station opened a Burst stream |
| `incomplete` | no predicate broken, but not every byte delivered or no clean close |
| `violation` | a station confirmed more bytes than its peer delivered, a close report differs from the delivered bytes, only one station reports a Burst stream, a stream has no `BW` or only one from before the call, or bytes arrived altered |
| `not-exercised` | the lost or cut keying never happened |
| `starved` | a wall-clock watchdog fired, or one station step took 20 s or more |
| `error` | the bench failed |

Both stations run on the sample clock, so a slow host cannot change what happens
on the air; it can only bring a step close to a wall watchdog. Starved contacts,
errors and unexercised contacts are left out of the comparison. `FAULT` lines are
listed for each end.

`contacts-table` merges the shards into one table, then sets each cross contact
beside both self-pairs on the same seeds: station A against station A of its
kit's self-pair, and B likewise. For each it lists whether the outcome is the
same or differs, the throughput ratio, the difference in time to first data, and
the host lines (numbers and stream names masked) that differ, in order. A cross
scenario session is set beside its self-pairs the same way, by outcome. Line
differences are listed without a score. Each contact of a changed cell is set
beside the same contact of the cell it changes, by outcome, throughput ratio and
time to first data. An entry found in more than one shard counts once when its
id and result agree; otherwise the further copies are listed as run twice. It
also writes `merged.json`. A contact that does not complete keeps its
recordings and `A-host.txt` and `B-host.txt` transcripts.

`contacts-diff` sets two result directories side by side, such as one plan run
with two releases of a kit, or with one kit and then another:

```sh
hfinterop --kit ardop contacts-diff --as ardop2-tnc=ardop2-tnc-alpha2 \
  /absolute/private/contacts-614 /absolute/private/contacts-alpha2
```

Each takes the `contacts` output directory or a `scenarios` one. An entry is
matched with the other run's entry on the same cell, seed and caller with the
same kit at each station; each `--as KIT=KIT` names a kit of the second run that
stands in for one of the first, one to one. A contact of a changed cell with no
such entry is set beside the cell it changes. For each matched entry it lists
what differs, with both runs' values: the station and channel seeds, the
outcome and close, and violations or findings at each station, counted; where
both are scored, also throughput and time to first data, and at each station
bytes delivered and confirmed, Burst widths, `FAULT` lines and host lines (as in
`contacts-table`). It lists entries run twice in one directory with a different
result, and counts entries found in one run only. `--json` prints the whole
diff. It exits 0 when every entry has a match and none differ, 1 when something
differs or has no match, and 2 when a directory or `--as` cannot be read.

Checks without peers:

```sh
python -m pytest -q besra-burst/checks.py ardop/checks.py
```
