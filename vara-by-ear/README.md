<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# vara-by-ear table agreement

Compare tables from [vara-by-ear](https://github.com/whatthebaud/vara-by-ear)
derived from your recordings against hfmodem's built-in on-air table generator.
The MIT-licensed Python peer is pinned
to `39a44cf6b509f615146f44797affc557debb9d03`. Setup downloads only its decoder
source and licence, verifies their SHA-256 hashes and installs pinned numerical
dependencies in an external cache. No recordings ship with hfinterop or this kit.

```sh
hfinterop --kit vara-by-ear setup
nice -n 19 hfinterop tables --corpus /path/to/recordings --bw 500 \
  --out /tmp/table-agreement
```

From a checkout, use `bash vara-by-ear/check.sh setup` and `bash check.sh tables`.
`HFMODEM_INTEROP_PYTHON` selects the harness Python. The prepared peer has its own
environment. Setup needs network access; table runs never fetch or install.
The hfmodem 0.7.1 wheel contains the required APIs. `HFMODEM_TREE` can select a
checkout as described in the [suite README](../README.md), but is not required.

`--corpus` accepts one WAV/FLAC or a directory of them, recursively. Supply only
received audio. Inputs are read in place and the evidence records every audio
file's path and SHA-256. The default `--hf-reference generator` builds hfmodem's
own settled parameters without reading audio or taking states from vara-by-ear.
Use `--hf-reference corpus` to derive hfmodem's tables from the same sorted
recordings instead; that mode requires hfmodem-compatible receiver sidecars or
station session metadata beside the originals.
Use first-channel recordings centered on 1500 Hz containing repeated
low-level BW500 frames, including levels 1 and 2 or 3. Too little usable audio
can leave tables unresolved and returns failure.

The comparison covers channel and turbo interleavers, hop bases, pilot indices
and values, marker positions, 31,376 whitening bits and the complete PSK and
OFDM phasor grids. The generator reference retains hfmodem's on-air PSK row
offsets and phase coverage. With hfmodem 0.7.1, 4,677 of 6,123 PSK cells are known,
providing 4,664 of 6,110 adjacent pairs for comparison against a complete peer grid.
Unknown cells are saved as non-finite placeholders, never filled
from the peer. Phase grids use each implementation's own state.
`--bw` selects the data ladder: levels 1–13 at 500 Hz,
1–16 at 2300 Hz, or 1–17 at 2750 Hz. Repeat it for multiple bandwidths;
the default is all three. In corpus reference mode, each requested bandwidth
needs supporting recordings for hfmodem to resolve its tables. Control codebooks,
CQ and text dictionaries
are outside this comparison. Agreement describes the reported tables; it does not
mean every cell or high-level frame was present in the recordings.

Shapes, lengths, indices and bits must match exactly.
PSK phasors are compared by adjacent-pair products within each row and OFDM phasors by raw values, using configurable float tolerances on shared known cells with known/total coverage reported.
Pair products are `conj(x[c]) * x[c+1]`; their indices identify the left cell.
Before forming those products, each shared known PSK cell on both sides must have unit magnitude within the configured tolerances; non-unit cells are DISAGREE with their original cell location and affected side reported.
OFDM also serves absolute QAM detection. Compared complex values use
`abs(a-b) <= atol + rtol * max(abs(a), abs(b))`, with defaults `--atol 1e-7`
and `--rtol 1e-6`. A phasor table agrees when all comparable entries agree and
coverage is reported; partial coverage limits that agreement to the known entries.
Missing tables, absent comparable entries and ambiguous results on either
side are unresolved; empty outputs never agree.
The pinned vara-by-ear decoder searches only 65,536 reset-low-byte table states,
so a unique winner establishes uniqueness only within that class; this assumption
is recorded in its recovery evidence, each exported table's result and the summary.
Matching peer tables stay AGREE with their restricted-search assumption labelled against the independent generator reference, while corpus comparisons resting on that assumption stay UNRESOLVED.
In `--hf-reference corpus` mode, hfmodem defaults to the restricted
Randomize prepass (65,536 heads), with a full fallback if that prepass does not
resolve a head. Add `--hf-full-scan` to skip the prepass and search all 2²⁴ gap
states; this can take longer, so adjust `--timeout` if needed. The selected mode is recorded in the
inputs, result and summary. Any `randomize-class` assumption remains named in
the recovery evidence and each affected table's UNRESOLVED reason, even when
arrays match. BW500's assumption also applies to the stream derived under its
candidate class (whitening and phasors) and the other bands confirmed with that
stream. A full scan does not override unresolved recovery evidence.
Each worker has a `--timeout` in seconds
(default 1800). Runs request nice 19 and one numerical/Numba thread.

Use a fresh `--out`. It holds `inputs.json`, both workers' `tables.npz`,
recovery evidence and logs, plus `result.json`, `summary.txt` and
`first-differences.json` (up to five differing entries per table, with both values).
The latter also reports differences among comparable cells of unresolved tables;
those diagnostics do not override the table verdict. The terminal
and summary report separate agree, disagree and unresolved counts, with reasons
for each table and details of worker failures. No input audio is copied.
Any disagreement or unresolved result, including missing tables, ambiguous
results, changed inputs and worker errors, returns nonzero. Keep the whole
directory when reporting a result.

## Upstream lessons and known answers

The pinned upstream `lessons.flac` is not a complete independent table fixture.
Its [generator](https://github.com/whatthebaud/vara-by-ear/blob/39a44cf6b509f615146f44797affc557debb9d03/make_lessons.py)
uses an external `phrases.bin` and two generator states. `--seeds` supplies
the table and whitening states; without it the decoder learns them from the
existing `lessons.flac`. Neither those explicit inputs nor a generation receipt
is published in the pinned source tree. Learning the states from the audio and
then using either worker to generate the expected arrays would be circular.

The generator writes three BW500 level-1 FSK data frames (`500/r00`), carrying
the labels `lessons`, `plain` and `packed`, followed by BW2300 level-12 OFDM
frames (`2300/r11`) pairing plain text with compressed lessons. Its phrase
design uses `random.Random(5)`; that value is not either modem generator state.
It validates the phrase design before writing mono 8 kHz PCM-16 audio, with
0.4-second gaps. The
[upstream README](https://github.com/whatthebaud/vara-by-ear/blob/39a44cf6b509f615146f44797affc557debb9d03/README.md#-text-compression)
reports 25 lesson data frames and 515 phrase entries. The phrase file describes
eight text codebooks, not modem table seeds.

The dependencies of the compared arrays are visible in the pinned decoder's
[`build_levels`, `fsk_other`, `whitening` and phasor functions](https://github.com/whatthebaud/vara-by-ear/blob/39a44cf6b509f615146f44797affc557debb9d03/vara_turbo_decode.py):

| Compared arrays | What determines their values |
| --- | --- |
| Channel and turbo permutations, hop bases, pilot values, markers | Table state, frame geometry and generator draw order |
| Whitening bits, PSK and OFDM phasors | Whitening state and the respective draw/layout rules |
| FSK pilot indices | Frame geometry alone; no generator state |

There are 11 pilot-index arrays across the three ladders. Their schedule can be
calculated without a seed: start an accumulator at 1, add `(symbols - 2) / 24`
24 times using float32 at each step, and emit `int(accumulator) - 2` after each
addition. This is a geometry check, not an independent expected answer for the
other 152 arrays. The two transmitted modes exercise only portions of the
generated tables; there are no PSK or BW2750 lesson frames. An independently
specified pair of states and generator/layout rules could determine all 163
arrays, but would not make all of them observed in this recording.

The December 2026 investigation verified that the local lessons and sample files
match their respective Git blobs at the pin. The lessons file is 1,296,165 bytes,
116.872 seconds, SHA-256
`4aed8dffe549a60dfd018fbc295dfd5f424014800a13ace5348fe25ac365777a`.
The original lessons run's `inputs.json` named that file and its adjacent
sidecar after resolving the corpus symlink. The adapter calls `read_wav` on
each manifest path in a fresh worker; it never calls the decoder's default
entry point or loads an upstream lessons cache. The logs were different:
lessons settled at level 1 with one surviving pair after the padding checks;
sample continued to level 2 and retained five table candidates. Matching
selected states alone does not show that the same recording was read.

With hfmodem 0.7.1, the lessons observer produced exactly three BW500 record-0
index observations. Its recovery requires repeated record-1 or record-2
observations (levels 2 or 3) before searching the BW500 head. It exits at that
prerequisite even with `--hf-full-scan`; the level-12 phrase frames do not
satisfy it. A repeat at nice 19 reproduced 0 agree, 0 disagree and 163 unresolved
in about ten seconds, with both workers exiting successfully. The supplied
`emulated:` sidecar was present, but is not a generation receipt or evidence
that the audio was received over a radio.

No known-answer download command is provided for this pin. To add one, obtain
a producer's manifest binding the audio hash to the explicit table and whitening
states, plus independent expected arrays or a separately specified generator,
draw order and layouts. Include the phrase input and its hash if reproducing
the lessons is required. To exercise the current hfmodem recovery as well,
the input must contain repeated BW500 levels 2 or 3 alongside level 1, and
supporting low-level observations for each requested wider bandwidth, with
truthful provenance. A fixture must keep its expected states out of both
recovery workers. Audio would be fetched only into an external local cache at
run time; it must never be included in a repository or distribution.

Peer-free selftests need the `test` extra and neither setup nor recordings:

```sh
pip install 'hfinterop[test]'
nice -n 19 hfinterop --kit vara-by-ear selftest -q -k peer_free
```
