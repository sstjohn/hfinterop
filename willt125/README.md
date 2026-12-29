<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# MIL-STD-188-110 serial tone kit

This kit sends messages between bateleur, hfmodem's 188-110 station, and
[Willt125's MIL-STD-188-110 modem](https://github.com/Willt125/MIL-STD-188-110)
in both directions. It covers the 19 fixed-frequency serial-tone modes from
75 to 4800 bit/s. The modem has no other 188-110 waveform, so bateleur's
9600 bit/s, 39-tone, 16-tone and FSK modes are outside this kit.

The modem is MIT licensed and pinned to
`917bfeda9e6dc3cf47b7ae89032cdd6b75d83acb` (version 1.0.0).

## Setup

```sh
python -m pip install 'hfinterop[willt125]'
hfinterop --kit willt125 setup
```

Setup clones the pinned commit into the cache, checks its licence and writes a
build record. A failed setup leaves the previous source in place. `--source` names another clone to fetch from. Runs never fetch.
Set `HFMODEM_TREE` to test an hfmodem checkout in place of the installed
package; each result records which was used.

## Run

```sh
hfinterop --kit willt125 matrix --out /tmp/willt125-first --modes 2400S 600L
hfinterop --kit willt125 matrix --out /tmp/willt125-fading --modes 600L \
  --model watterson-moderate/1 --snr 20 --seeds 0 1 2
hfinterop --kit willt125 symbols
hfinterop --kit willt125 selftest -q
```

`matrix` sends one message for each mode, size, seed and direction through the
[shared channel](../CHANNELS.md). `--controls` adds each modem paired with
itself, which separates a disagreement from a limit of one modem. `--framing
8N1` sends start-stop characters and `--order msb` reverses the bit order.
bateleur is told beforehand when a mode has no interleaver, because the
preamble does not say so.

A trial is delivered when the receiver reads the right mode, returns exactly
the bytes sent and sees the end of the message. Otherwise its findings name
what went wrong: `nothing-heard`, `wrong-mode`, `split`, `lost-bytes`,
`wrong-bytes`, `extra-bytes`, `no-eom` or `receiver-failure`. A trial whose
modem process or harness fails records `trial-error` with the error, and the
other trials go on. Options are checked before the output directory is made, and
a selection with no trials is refused. `result.json` holds every trial and the
exact versions of both modems.

`symbols` compares what the two transmitters send, symbol by symbol, and
compares bateleur's probes with a recorded 2400 bit/s modem described in the
modem's own test data.

## Bit error rate

```sh
hfinterop --kit willt125 requirements
hfinterop --kit willt125 ber --out /tmp/willt125-ber --requirement 2400-2ms-1hz
hfinterop --kit willt125 ber --out /tmp/willt125-600l --mode 600L \
  --model watterson-moderate/1 --snr 10 --bits 100000
```

`ber` sends a [known pattern](../CHANNELS.md#bit-error-rate) through every
sender and receiver pair, self-pairs included, and reports each pair's bit
errors, slips and losses of sync with an exact interval. `--requirement` runs a
row of the standard's serial-tone table at the long interleaver, or 4800N, on
its bench channel and SNR, for the bits its declared test needs, and gives each
pair `meets`, `does-not-meet` or `inconclusive`. `--trials` (default 10) splits
the bits over independent channel realizations, `--burst-bits` declares a burst
length that multiplies the bits, and `--minimum-units` sets the interleaver
spans and fade periods a verdict needs. The command exits 0 when every pair
counted bits and either meets or had no requirement named.

## Audio

bateleur runs as its station does, with every automatic receiver listening, on
48 kHz audio in 480-sample blocks. The other modem runs in its own process at
its native 9600 samples/s.
