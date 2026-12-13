<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# FreeDATA kit

The ordinary `pair` surface is a paced native raw-message diagnostic. The separate
sample worker runs native Python continuations one at a time until they wait or
exit. Native time, events, queue waits, conditions, joins, timers and random
backoff are bound to the sample clock through imports scoped to native modules.
The protocol, decoder, raw command and adaptive policy remain unchanged.

The receive fidelity probe uses owned continuations for the native decoder
loops in both isolated processes. It drains each native 4,800-sample RX DSP block
before supplying the next block. Frames carry `block_end_sample`; only reports
from different modes in that same block are put in canonical mode-name order.
Per-mode FIFO, duplicates, payload bytes and cross-block positions compare
exactly. The callback reference and worker step retain their distinct input
entries. Wall pacing is diagnostic metadata, not a decoder scheduling decision.

`ObjectQueue` accounts for host reservations, native whole-object ownership and
native retirement separately. The common feeder fills the shared 16,384-byte
host limit at every HOST stage. Raw command registration grants admission;
remote receive events never release sender storage. Native complete keydowns,
including output-block padding, receive one scalar toward active 0.12 RMS.

An explicit offline setup and native fidelity run precede the staged probes:

```sh
python -m freedata.probes probe /private/output/native-probes
python -m freedata.probes replay /private/output/replay
python -m freedata.probes tx /private/output/tx-fixtures
python -m freedata.probes replay /private/output/calibrated-replay --calibrated
python -m freedata.qualification /private/output
python -m freedata.campaign /private/output/campaign /private/channel-validation.json
```

Qualification also requires executed timing/flow tests in `installed-green.xml`.
These commands run sequentially at nice at least 19 on the qualified Linux ARM64
platform with numerical threads limited to one and private offline inputs.
A successful build or candidate greeting never qualifies throughput. Only a
current explicit qualification receipt enables the common runner. The campaign
repeats every selected cell exactly; only its first pass contributes to the
common report. See the [bench guide](../docs/SINGLE-IMPLEMENTATION.md).
