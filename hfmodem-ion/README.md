<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# hfmodem-ion

hfmodem's Ion HF implementation, for Ion HF v0.1.0-beta.1. Its protocol identity
is `ion/hf/f063c1b64881f3649b461c533176a9c30ed0794e`, the same as the [Ion HF](../ion/README.md) kit's,
so sweeps and throughput plans pair the two kits. Cells with the Ion HF kit, contact or
throughput, need its current [qualification](../ion/README.md#prepare-and-check-the-endpoint);
without one they are planned `not-applicable` (`native-qualification-required`). A kit of
another protocol or version is refused with `protocol-differs` or `version-differs`.

## Setup

Set `HFMODEM_TREE` to a clean checkout of hfmodem tag `v0.10.3`. Setup asks the
public repository for the tag and refuses until it is published. The local tag
must name the same commit. The receipt labels the selection
`hfmodem v0.10.3 COMMIT`.

```sh
export HFMODEM_TREE=/path/to/hfmodem
hfinterop --kit hfmodem-ion setup
hfinterop --kit hfmodem-ion preflight
```

To test your own commit, also set `HFMODEM_COMMIT` to its full lowercase
40-character hash. `HEAD` must be that commit and its runtime sources must be
clean. Setup does not consult the release, and the receipt labels the selection
`hfmodem own commit COMMIT`:

```sh
export HFMODEM_TREE=/path/to/hfmodem
export HFMODEM_COMMIT=$(git -C "$HFMODEM_TREE" rev-parse HEAD)
hfinterop --kit hfmodem-ion setup
```

Every later command, sweeps included, needs the same `HFMODEM_TREE` and
`HFMODEM_COMMIT` as setup; another selection is refused until setup runs again.
Use a separate `HFMODEM_INTEROP_CACHE` for each commit you keep.

A commit whose Ion HF code reads its LDPC tables from the file `KAHU_TABLES` names needs
that variable set at setup. The station gets it, and the receipt records the file's
path and hash; a changed file is refused until setup runs again.

## Sweeps and throughput

Sweeps run the selected commit's staged pipe module on the staged sample clock,
with the arguments `BW CALL REMOTE REGISTERED COMPRESSION` and Kestrel's pipe
contract. `capabilities` names the module. Setting: 2450 Hz.
A commit without the module sets up, and its cells are not applicable with
`staged-seam-required`. Setup launches the station with the argv and environment
sweeps use, which pass `HFMODEM_TREE` and, for an own commit, `HFMODEM_COMMIT`,
and sends it one `FLOW` request; throughput cells run only when the reply
parses, and are otherwise not applicable with `native-flow-unavailable`. The
receipt records the reply.

Transmit PCM goes out at one fixed gain per width. Setup runs a short self-pair
contact per width on a clean channel and sets the gain to 0.12 over the median
active RMS (nonzero samples) of its bursts; the receipt records each burst, the
median and the gain, and the station gets the gains on its command line, so plans
record them. Setup refuses a contact that did not connect, keyed no bursts, did
not end in delivery or left a worker or cleanup failure. A contact that clips
only because native PCM reaches full scale still sets the gain, with the
clipped sample counts recorded; any other channel or infrastructure status is
refused. After each burst a `TX-LEVEL` event records its native peak and active
RMS, the gain and the active RMS sent, and the row gives each burst's effective
SNR against the channel's 0.12 RMS reference, except behind a rig front end.
Native PCM at or above full scale is a transmit finding.

```sh
hfinterop throughput --pair ion:ion:hfmodem-ion
```

The station's VARA-style host interface is the `[protocols.ion]` section, on the ports it names. `capabilities` lists it.
