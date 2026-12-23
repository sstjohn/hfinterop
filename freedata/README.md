<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# FreeDATA kit

This kit tests FreeDATA raw-message self-pairs with generated audio. The
ordinary `pair` command uses wall-clock pacing for diagnostics. The separate
sample-clock worker runs native Python continuations one at a time until they
wait or exit. Native time, events, queue waits, conditions, joins, timers and
random backoff are bound to the sample clock through imports scoped to native
modules. The protocol, decoder, raw command and adaptive policy remain
unchanged.

## Setup and checks

Complete the [pinned setup and native-reference
checks](../docs/SINGLE-IMPLEMENTATION.md#setup-and-evidence) offline, then run
the sample-clock probes from the hfinterop source root:

```sh
python -m freedata.probes probe /private/output/native-probes
python -m freedata.probes replay /private/output/replay
python -m freedata.probes tx /private/output/tx-fixtures
python -m freedata.probes replay /private/output/calibrated-replay --calibrated
python -m freedata.qualification /private/output
python -m freedata.campaign /private/output/campaign /private/channel-validation.json
```

## Runtime checks and limits

The receive fidelity probe uses scheduled continuations for the native decoder
loops in both isolated processes. It drains each native 4,800-sample RX DSP
block before supplying the next block. Frames carry `block_end_sample`; only
reports from different modes in that same block are put in canonical mode-name
order. Per-mode FIFO, duplicates, payload bytes and cross-block positions
compare exactly. The callback reference and worker step retain their distinct
input entries. Wall pacing is diagnostic metadata, not a decoder scheduling
decision.

The `ObjectQueue` tracks host reservations, native whole-object ownership and
native retirement separately. The common feeder fills the shared 16,384-byte
host limit at every HOST stage. Input counts as accepted only when the native
code registers the raw command; remote receive events never release sender
storage. Each complete native transmission, including output-block padding,
receives one level adjustment toward active 0.12 RMS.

Enabling throughput also requires executed timing and queue tests in
`installed-green.xml`. These commands run sequentially at nice at least 19 on
the qualified Linux ARM64 platform with numerical threads limited to one and
private offline inputs. A successful build or startup response does not
establish readiness for throughput runs. Only a current record of passed
throughput checks enables the common runner. The campaign repeats every selected
cell exactly; only its first pass contributes to the common report. See the
[bench guide](../docs/SINGLE-IMPLEMENTATION.md).
