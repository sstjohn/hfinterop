<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# PACTOR core-session kit

Shrike selects normal PACTOR-1, PACTOR-3 and alpha PACTOR-4 self-pairs through
hfmodem's sample-clock runtime. The calling harness controls sample timing. Only
continuous PCM travels between isolated endpoint processes. PACTOR-2 pairs with
signum use the separate experimental [signum kit](../signum/README.md). P2 on
the ordinary sample-clock interface, connection modes intended for difficult
or long paths, and the CRC host parser interface are outside this kit.

## Setup

Set `HFMODEM_TREE` to a clean checkout of hfmodem tag `v0.10.3`, the pin in
`paths.py`. To test a developer
commit, also set `HFMODEM_COMMIT` to its full lowercase 40-character hash.
`HEAD` must match that selection, and runtime/build sources must remain clean.
Receipts retain both the release pin and the selected commit; changing commits
requires fresh setup and evidence. Use a separate `HFMODEM_INTEROP_CACHE` for
each build. P4 speed levels come from the selected implementation's connected
transmit inventory, including additional levels supplied by that checkout.
Install the three matching runtime packages, NumPy, SciPy, pytest and
setuptools-rust in the selected Python environment. `setup` explicitly builds
the native release extension in that checkout and writes an external cache
build record. Runtime launches never fetch or build. Use a private checkout and
cache; setup rejects changed runtime or build inputs.

P4 setup also runs `python -m hfmodem.shrike.p4c2generated` and its `--check`
mode, retaining `c2-prewarm.log`. Prewarming is a prerequisite for SL6–10:
the native ladder stops at SL5 with a cold cache. Set `HFMODEM_C2_CACHE` to
a private cache directory (native default: `~/.cache/hfmodem/c2`). Cold
prewarming needs a C compiler and can take minutes. Setup records each recipe,
cache path, digest, validation state and available speed levels. Runtime and
qualification only inspect the cache; they never generate permutations.
Changing or removing an entry invalidates setup and admission evidence.

```
hfinterop --kit shrike setup
hfinterop --kit shrike fidelity --protocol pactor3 --out /absolute/fresh/waveforms
hfinterop --kit shrike replay --protocol pactor3 --caller A --out /absolute/fresh/replay-A1
hfinterop --kit shrike replay --protocol pactor3 --caller A --out /absolute/fresh/replay-A2
hfinterop --kit shrike compare /absolute/fresh/replay-A1 /absolute/fresh/replay-A2 --out /absolute/replay-A.json
# Repeat the three commands with --caller B for replay-B.json.
hfinterop --kit shrike qualify --protocol pactor3 --fidelity /absolute/fresh/waveforms/fidelity.json --out /absolute/fresh/admission --replay /absolute/replay-A.json --replay /absolute/replay-B.json --native-tests /absolute/native-staged.xml
```

## Timing and decoder settings

P1 records its sample-clock setting as `p1-staged-v1`. P3 uses hfmodem's fixed
decoder work setting, `p3-fixed-work-v1`: 24 bounded acquisition attempts per
receive window and 28 projected-search phases. This setting is recorded in
setup, spectrum, replay and throughput records and shown in the common
throughput table. Fidelity checks compare the adapter with the corresponding
native staged policy and synchronous waveforms. These checks do not assert
equivalence to a different decoder budget.

The pipe processes completion, playback completion, received samples, ordered
host input, timers and a final barrier in that order. The stage names are
`COMPLETE`, `TX-COMPLETE`, `RX`, `HOST`, `TIMERS` and `BARRIER`.
A bounded same-sample settling round handles new native continuations without
advancing time or repeating host input. TX reads frozen vectors and intervals
split at every native deadline, with at most 480 samples. Native float32 RX
conversion is retained. Per-burst active RMS is calibrated to 0.12; all enabled
connect, control, data and transition waveforms require spectrum receipts.

The shared byte feeder, recorded as `saturation-feeder/2`, offers 256 original
bytes and refills at every HOST up to 16,384 pending original bytes. Native ARQ
ownership, escape framing and deferred host reservations are observed
separately. The maximum byte demand between HOST stages is measured across
enabled readers against a 65,536-byte diagnostic reference; no kit-specific
feeder is provided. This requires the common 0.3.5 throughput modules. `qualify`
fails closed on earlier feeder contracts.

Select `pactor1:shrike:shrike` at 500 Hz, or `pactor3:shrike:shrike` and
`pactor4:shrike:shrike` at 2400 Hz
with the shared throughput command. These are configured spectral settings;
actual negotiated PACTOR levels are recorded separately. P3 delivery must
actually reach P3, and P4 delivery must reach P4. All required timing, storage, waveform and comparison checks
apply. Self-pairs report `interop=not-applicable`, `no-second-implementation`.

`acknowledged-close` requests closure while final payload drains and requires
native `goodbye_acked`. `p1-late-idle-close` requests closure after the final
ledger drains and ten idle cycles; its actual outcome is retained independently.
Cleanup cancellation never counts as either successful close. Replay compares
bytes, native event coordinates and PCM twice with the same channel seed;
fragmented IPC and opposite endpoint dispatch are available for perturbation.
No run results or records of passed throughput checks ship with this kit.

P4 fidelity covers the P1 opening plus native P4 words, both robust-short
headers, BODY, SL1 chirps, SL5 shorts and all available long levels, including
repeat and chirp-rank variants. Queue demand measures each native reader at
both shared HIGH and the diagnostic reference, with escaped and plain bytes.
P4 qualification requires the native P4 self-pair suite, P4 flow tests and two
isolated acknowledged-close replays for each caller. The answerer uses the
native gateway role. Substitute `pactor4` in the commands above; the native
JUnit must include `test_p4_self_pair_1215.py` and the shared staged deadline,
render, isolation and process-replay tests. Source/build receipts and worker
state retain cache availability; P4 comparison conditions include cache state.
Earlier hfmodem sources report `p4-staged-unavailable`.
