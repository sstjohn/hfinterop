<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Aether HF staged PCM bench

Aether HF speaks `aether/link-13` and pairs with itself and with
[hfmodem-aether](../hfmodem-aether/README.md). The build path
supports Linux ARM64 with Rust 2024, Cargo, a C linker, pkg-config and the ALSA
development libraries required by the daemon crate. Sources are MIT OR Apache-2.0.
Setup reads a locally supplied source archive from the external cache, verifies its
SHA-256 and full file inventory, and uses the upstream Cargo lock with `--locked`.
The verified archive is always required; `--offline` also requires Cargo dependency caches.
No toolchain installer runs. Preflight, imports and peer-free tests never fetch
or compile. Platform, compiler, Python, numerical runtime, adapter, separate
source copies and executables are bound into the candidate receipt.

The source is pinned to `v0.3.0-beta.24`, commit
`f1ab937bb2ac8e2d41f19d13f979dbaf892494c9`, link protocol 13, in
[pin.json](pin.json). [source-audit.json](source-audit.json) records the source
verification; [SOURCES.md](SOURCES.md) lists the seams. The engine offers the
capabilities its air states, so the 2,300 Hz air also offers fast sessions with
the dense rungs.

The archive uses Ion's format: unprefixed `git archive --format=tar COMMIT`,
then gzip with timestamp zero. It is not a GitHub codeload archive. The pinned
gzip stream uses level 9 and no filename, through Python `gzip.GzipFile`.
The inventory digest is SHA-256 of the UTF-8 JSON object mapping every archived
file's relative POSIX path to its content SHA-256, with sorted keys and compact
separators (`(',', ':')`), as in `single_impl.sources.digest(inventory(tree))`.
No `.git` metadata is included. From this kit, prepare the cache from a full
local clone (the Git command only reads that clone):

```sh
python3 - /absolute/path/to/aether-hf <<'PY'
import gzip, subprocess, sys
from aether.build import pin
from single_impl.sources import cache
p = pin()
archive = cache() / 'archives' / p['archive']
archive.parent.mkdir(parents=True, exist_ok=True)
raw = subprocess.check_output(['git', '-C', sys.argv[1], 'archive', '--format=tar', p['commit']])
with archive.open('wb') as out:
    with gzip.GzipFile(filename='', mode='wb', compresslevel=9, mtime=0, fileobj=out) as z:
        z.write(raw)
print(archive)
PY
```

Setup checks both digests before building; it never downloads a replacement
archive. Cargo can resolve cached, registry or git dependencies unless `--offline`
is selected.

The small Rust bridge owns the native `GrantedEngine` and `HfAir`. The engine
has no clock or threads. Both receive and transmit DSP remain native, including
streaming acquisition, preambles, tone floor, HARQ and adaptive rate selection.
Native protocol methods are unchanged. A staged source copy exposes its clock
field, adds queue observations and isolated diagnostic constructors; these constructors never run in an endpoint.
A separate ordinary copy builds the native renderer/receiver and Station reference.

The daemon's lockstep channel protocol establishes the native audio-clock
reference. The direct bridge avoids Station's PTT `Instant` feedback, which can
change keying decisions with CPU speed. The native Station reference retains
that residual; its fidelity comparison concerns exact application bytes and
orderly close. Complete PCM and RX-vector comparisons use separately linked
native HF air code. The reference follows the in-tree station audio harness,
with `two_daemons.rs`, `tools/channel_server.py` and `tools/session_matrix.py`
retained as the native behavioral reference. Wall-paced `sim.rs` is not used.

Both airs use 48 kHz audio, with native settings of 500 and 2,300 Hz. Those
settings do not substitute for measured occupied bandwidth. The common
SampleClock orders completion, TX completion, RX, HOST and TIMERS. Native deadlines and exact TX completion split the 480-sample channel cadence;
slot start constraints are rounded upward to a sample. The clock-field seam
advances time at COMPLETE without firing timers ahead of RX or HOST. TIMERS
drains native due work to quiescence, including timers created at that boundary.
Samples during transmission
are muted through the native receiver rather than omitted. New exchanges retain
native carrier sense and late slots invoke native drop callbacks.

The native connected stream bypasses the daemon's VARA-compatible network host
and KISS datagrams. Those frontends are deferred surfaces. Compression is OFF.
Every HOST stage feeds the common payload through the shared 16,384-byte Feeder,
in offers of at most 256 bytes. Queue ownership counts unframed input separately
from retained native records, including acknowledged records still held in
memory. Aggregate input is bounded to 65,536 bytes. A worker has a 2 GiB address
space limit, a 256 MiB file limit, bounded IPC and owned process-group cleanup.
Kernel restrictions deny sockets and devices before native code loads.

The ideal rig sets key lead, playback lead, PTT tail and receive turnaround to
zero. This includes the host-keyed PTT lead whose native default is 150 ms.
The protocol retains `DECODE_BUDGET_S` 300 ms for both families, `KEY_S` 350 ms,
`GUARD_S` 50 ms and `SLACK_S` 350 ms, recorded by `interop_kit.rig('aether')`.
The native 29-second burst budget follows the daemon's 30-second key budget less
its one-second margin with configurable leads zeroed. Link-engine identifier
settings remain at their defaults; daemon station services are outside this surface.

## Explicit evidence and admission

After supplying the pinned archive:

```sh
hfinterop --kit aether setup
# Add --offline above when the Cargo dependency cache is already populated.
mkdir -p /private/evidence/aether
python -m pytest -q tests/test_staged_aether.py tests/test_aether_admission.py \
  tests/test_ideal_rigs.py tests/test_single_impl_campaign.py \
  tests/test_freedata_ion_review.py \
  --junitxml=/private/evidence/aether/installed-green.xml
hfinterop --kit aether demand --out /private/evidence/aether/native-demand
hfinterop --kit aether flow --out /private/evidence/aether/native-flow
hfinterop --kit aether tx --out /private/evidence/aether/tx-fixtures
hfinterop --kit aether native --out /private/evidence/aether/native-reference
hfinterop --kit aether replay --out /private/evidence/aether/replay
hfinterop --kit aether admit --out /private/evidence/aether
hfinterop --kit aether preflight
hfinterop --kit aether campaign --out /private/aether-campaign \
  --validation /private/channel-validation.json
```

Setup compiles separate ordinary and staged `hfinterop-aether` crates with
`cargo build --locked --release -p hfinterop-aether`; it records every resulting
artifact. Dependency retrieval happens only during setup. Tests above require
no upstream build. The evidence commands require the candidate build explicitly.

Native round demand compares bounded and ample input across every rung, round
count, retransmission and header-room policy of each session the engine offers:
an ordinary peer, and on the 2,300 Hz air a fast one with the dense rungs. The
engine reports each session's rungs and data frame limit and its retransmission
redundancy-version sequence, so the inventory and the TX fixtures follow the
pinned source. A shortened native round leaves throughput cells unverified. Stopped-retirement probes hold a full queue, frame without ACK retirement,
refill host credit with native records retained, and exercise a seven-byte suffix.

TX fixtures render complete native homogeneous trains, both header families,
every rung and every redundancy version the engine sends, maximum payloads and
four payload seeds.
Native duration tables determine which trains fit the keydown budget. The
ordinary renderer and receiver must match the staged copy exactly. Each complete
keydown receives one scalar adjustment to active 0.12 RMS. The shared spectrum
code measures each capture and rejects clipping, nonfinite samples and
level errors. Fixtures are rendered, compared and measured in batches; the first
seed's capture, which the receiver decodes, is kept with its RX journal, and the
other seeds keep their hashes and measurements. Admission renders and measures
every fixture again in the same batches; the journal and the kept captures must match. The run reserves the kept captures and one batch, from the native
durations, before it renders. Coverage is per frame, because the renderer joins frame basebands
through one audio chain and every qualification proves, on a fixed sample of mixed
trains, that a train is the sum of its frames within 1e-6 of peak and inside their
measured level and band. A live frame outside the inventory, or a train whose length
breaks that composition, fails the run and grants no admission or protocol success.

Common-feeder sessions send 519 and 16,391 bytes twice, at both settings, before
and after calibration. Every replay drains native ownership, closes and retains
five seconds of final audio. PCM and journals must repeat exactly. Native Station
sessions independently check the same application payloads and orderly close.
Qualification requires executed passing tests, all current retained evidence,
successful isolation and cleanup, and valid shared throughput admission receipts.
A candidate always retains `qualified=false`.

The campaign delegates observation checks and exact repeat comparisons to
`single_impl/campaign.py`. Workload, channel, occupied bandwidth, Shannon reference
and reporting all use the shared path. Repeats contribute no independent sample.
All captures, measurements and reports remain private operator artifacts.
