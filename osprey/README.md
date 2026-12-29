<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# osprey

hfmodem's Mercury implementation, for Mercury 1.9.28, link revision 0. Its protocol identity
is `mercury/1.9.28-rev0`, the same as the [Mercury](../mercury/README.md) kit's, so sweeps and throughput
plans pair the two kits. A kit of another protocol or version is refused with
`protocol-differs` or `version-differs`.

## Setup

Set `HFMODEM_TREE` to a clean checkout of hfmodem tag `v0.10.3`. Setup asks the
public repository for the tag and refuses until it is published. The local tag
must name the same commit. The receipt labels the selection
`hfmodem v0.10.3 COMMIT`.

```sh
export HFMODEM_TREE=/path/to/hfmodem
hfinterop --kit osprey setup
hfinterop --kit osprey preflight
```

To test your own commit, also set `HFMODEM_COMMIT` to its full lowercase
40-character hash. `HEAD` must be that commit and its runtime sources must be
clean. Setup does not consult the release, and the receipt labels the selection
`hfmodem own commit COMMIT`:

```sh
export HFMODEM_TREE=/path/to/hfmodem
export HFMODEM_COMMIT=$(git -C "$HFMODEM_TREE" rev-parse HEAD)
hfinterop --kit osprey setup
```

Every later command, sweeps included, needs the same `HFMODEM_TREE` and
`HFMODEM_COMMIT` as setup; another selection is refused until setup runs again.
Use a separate `HFMODEM_INTEROP_CACHE` for each commit you keep.

## Sweeps and throughput

Sweeps run the selected commit's staged pipe module on the staged sample clock,
with the arguments `BW CALL REMOTE REGISTERED COMPRESSION` and Kestrel's pipe
contract. `capabilities` names the module. Settings: 500, 2300, 2750 Hz.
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
hfinterop throughput --pair mercury:mercury:osprey
```

The station's VARA-style host interface is the `[protocols.mercury]` section with `host = "mercury"`: command
port 8400, data port 8401. `capabilities` lists it.
