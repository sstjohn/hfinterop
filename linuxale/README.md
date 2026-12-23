<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# LinuxALE

This kit records 2G ALE contacts between simulated hfmodem stations and has
[LinuxALE](https://sourceforge.net/projects/linuxale/) 0.0.2 decode them.
LinuxALE is a free program from 2001 (GPL version 2 or later) with no code in
common with hfmodem. It only receives, so nothing it sends can test hfmodem's
receiver.

## Setup

Setup needs a C compiler and `patch`. It downloads LinuxALE's source archive,
checks its hash and builds it in the cache:

```sh
hfinterop --kit linuxale setup
```

`--from FILE` uses an archive you already have. `HFMODEM_TREE` selects an
hfmodem checkout; otherwise the installed hfmodem is tested. The kit is tested
on Linux x86-64.

Setup builds two decoders. `stock` is LinuxALE's own code. `symbol-timing` adds
[symbol-timing.patch](symbol-timing.patch), which keeps every timing candidate
and picks one at the end of the tone. Error correction, word sync and output are
unchanged.

## Run

```sh
hfinterop --kit linuxale run --out /tmp/linuxale --workers 4
```

This takes about two minutes with four workers. `--case` and `--condition`
select part of it, and `--alignments` sets how many times each contact is
decoded. Each attempt starts at a different point within a tone, and noisy
attempts each have their own noise.

| Cases | Contact |
| --- | --- |
| `call`, `scanning-call`, `short-address`, `long-address` | call, response, acknowledgment and link end |
| `amd-letters`, `amd-spaces` | the same, with a text message in the call |
| `lqa-request` | the same, with a link quality request and report |
| `sound-tis`, `sound-twas` | sounding |
| `allcall`, `anycall`, `group`, `net` | calls to several stations, with their responses |
| `reversed-bits` | a control with each tone's bits reversed, which must not decode |

`tables` compares the two programs' Golay encoders on all 4,096 codewords, and
their correctors on every pattern of up to three bit errors, one codeword each.

## Reading the result

A case passes when all of these hold:

- the hfmodem stations completed the contact
- neither decoder printed an address or message word that was not sent, or
  printed one out of order
- the stock decoder read each different word it can print at least once
- the symbol-timing decoder read more than half of the contacts whole
- neither decoder ended other than as below

A case is `incomplete` if only the third is missing; more alignments may
settle it. A case that cannot run fails, with the error in `result.json`, and the
other cases go on. The command exits 0 only if every case passes and the tables
agree.

Each case directory holds, for each condition, the recording and LinuxALE's
output for each decoder's fullest reading, and `result.json` with the words
sent, the command, the hashes and every other reading. To decode a recording
again, run the decoder from the cache with `-f FILE`. It exits with status 255
at the end of every file; any other status, output on stderr, or a decoder still
running after 600 s is listed under `abnormal_ends`.

## What LinuxALE cannot show

- It prints a DATA or REP word only if its three characters are letters,
  digits, `@` or `?`. Message words with spaces or punctuation are read but not
  printed; `result.json` lists them as `hidden`.
- It prints the three characters of a command word and interprets none, so it
  confirms that a link quality word arrived, not what it means.
- It does not reassemble addresses, messages or calls. It does not decode DTM
  or DBM blocks or linking protection.
- Printed commands that were not sent are counted as false commands and do not
  fail a case.

## Selftests

```sh
hfinterop --kit linuxale selftest -q -k peer_free
```

Without `-k peer_free`, the selftests also run the prepared decoders.
