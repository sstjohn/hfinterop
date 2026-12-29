<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Kits

A kit supplies setup and test commands for one implementation. Setup prepares
pinned sources and builds an adapter that connects the implementation to the
bench. Every run verifies the prepared selection.

## Kits and pins

| Kit | Protocol | Default selection | Staged guide |
| --- | --- | --- | --- |
| [Mercury](SINGLE-IMPLEMENTATION.md) | Mercury 1.9.28, link revision 0 | v1.9.28 `c336566a9d367fb87ff051dea560c0def6ec5dbe`; Linux ARM64 native TNC IPC; macOS not yet | [Self-pairs](SINGLE-IMPLEMENTATION.md); pairs with [osprey](../osprey/README.md) |
| [FreeDATA](SINGLE-IMPLEMENTATION.md) | FreeDATA raw ARQ/1 | `2b3f037db7aefa5c693acbbf51548fd43cd0e1c3`; Linux ARM64 raw-ARQ IPC; macOS not yet | [Self-pairs](SINGLE-IMPLEMENTATION.md) |
| [Ion HF](../ion/README.md) | Ion HF | v0.1.0-beta.1 `f063c1b64881f3649b461c533176a9c30ed0794e`; Linux ARM64; macOS not yet | [Self-pairs](SINGLE-IMPLEMENTATION.md); pairs with [hfmodem-ion](../hfmodem-ion/README.md) |
| [Data2G](../data2g/README.md) | Data2G 1.0 | v1.0.0-beta4 `ed910284f53592f286f74bbf2b9516fc6ce95e19`; Linux ARM64; macOS not yet | [Self-pairs](SINGLE-IMPLEMENTATION.md); pairs with [hobby](../hobby/README.md) |
| [Aether HF](../aether/README.md) | Aether HF link protocol 13 | v0.3.0-beta.24 `f1ab937bb2ac8e2d41f19d13f979dbaf892494c9`; Linux ARM64; macOS not yet | [Self-pairs](SINGLE-IMPLEMENTATION.md); pairs with [hfmodem-aether](../hfmodem-aether/README.md) |
| [osprey](../osprey/README.md) | Mercury 1.9.28, link revision 0 | hfmodem tag `v0.10.3`, or `HFMODEM_COMMIT` | [osprey](../osprey/README.md) |
| [hobby](../hobby/README.md) | Data2G 1.0 | hfmodem tag `v0.10.3`, or `HFMODEM_COMMIT` | [hobby](../hobby/README.md) |
| [hfmodem-aether](../hfmodem-aether/README.md) | Aether HF link protocol 13 | hfmodem tag `v0.10.3`, or `HFMODEM_COMMIT` | [hfmodem-aether](../hfmodem-aether/README.md) |
| [hfmodem-ion](../hfmodem-ion/README.md) | Ion HF | hfmodem tag `v0.10.3`, or `HFMODEM_COMMIT` | [hfmodem-ion](../hfmodem-ion/README.md) |
| [hf](../signum/README.md#build) | PACTOR-1 | `f542c17fd2991188f3db1f0cb420844e063342d8`; Linux | [PACTOR pairs](../signum/README.md) |
| [Shrike](../shrike/README.md) | PACTOR-1 / PACTOR-3 / PACTOR-4 | hfmodem tag `v0.10.3` | [Core sessions](../shrike/README.md) |
| [Signum](../signum/README.md) | PACTOR-1 / PACTOR-2 / PACTOR-3 | v2.1.0 `6a6f4fa77df1bcacc52806b36e48c52b9058c802`; Linux ARM64 | [PACTOR pairs](../signum/README.md) |
| [Signum](../signum/README.md#gqtor) | GQTor | v2.1.0 `6a6f4fa77df1bcacc52806b36e48c52b9058c802`; Linux ARM64 | [Winlink self-pairs](../signum/README.md#gqtor) |
| [Willt125](../willt125/README.md) | MIL-STD-188-110 serial tone | v1.0.0 `917bfeda9e6dc3cf47b7ae89032cdd6b75d83acb` | [One-way messages](../willt125/README.md) |
| [Kestrel](../kestrel/README.md) | VARA | hfmodem tag `v0.10.3`, selected through `HFMODEM_TREE` | [Staged](STAGED.md) |
| [opennmsmodem](../opennms/README.md) | VARA | `adeb0243d5459d22137795856cc5e57c40d18fd0` | [Staged](STAGED.md) |
| [Xara](../xara/README.md) | VARA | v0.1.3, `09a9201381b00499ada9d9c816bd05bb8f175705` | [Staged](STAGED.md) |
| [XaraNext](../xaranext/README.md) | VARA | File-pinned 1.3 source; built-in HF and generated named keyings | [Staged](STAGED.md) |
| [xara-streisand](../xara-streisand/README.md) | VARA | `b0b8a65e8528226b647735f3b453c16ce17c2c17` | [Staged](STAGED.md) |
| [SPEEDBIRD](../speedbird/README.md) | VARA | `0.1.18+20261129.150400`; archive SHA-256 `9c0a86f1405c5af2bb0ff1e6d8cf192dbf43eb93f9a066cb383a05b59d39a979` | [Staged](STAGED.md) |
| [VerityRF](../verityrf/README.md) | VARA | 0.1.28; archive SHA-256 `e8390d010ef9812feb0e29fcb36bb212b73aad8d3fbd53cd2dcbacd14fd812f1`; complete file inventory | [Staged](STAGED.md) |
| [vara-by-ear](../vara-by-ear/README.md) | VARA tables | `39a44cf6b509f615146f44797affc557debb9d03`; table agreement | Table producer |
| [LinuxALE](../linuxale/README.md) | 2G ALE | 0.0.2; archive SHA-256 `90693c6c36ac6bc58c20c5650b65d0278244293eb98d8b612ecfc3185e86231f`; decoder only | [LinuxALE](../linuxale/README.md) |
| [ft8_lib](WEAK-SIGNAL.md) | FT8 | 2.0 `50ee0c06361388a992c80a1af9c1189652b72e51`; Linux | [FT8 and WSPR](WEAK-SIGNAL.md) |
| [WSJT-X](WEAK-SIGNAL.md) | WSPR | v3.0.2 `ccdfaf3c1c109010d15399674ce278167cfde848`; `wsprsim` and `wsprd`; Linux | [FT8 and WSPR](WEAK-SIGNAL.md) |
| [FreeDV](VOICE.md) | RADE V2 voice | v3.0.0 `51370aba18c97afb8668b13dcf81c2fb7cc26045`, freedv-backend v2.0.0, rade_c v2.0.0 | [Digital voice](VOICE.md) |
| [ardopcf](../ardop/README.md) | ARDOP 1 | `e27af046c04f973ed8958a219844f655ead6c419` | [Staged](STAGED.md) |
| [ardopb](../ardop/README.md) | ARDOP 1 | `1f6d15b96da42c821d3c5988485cc48bb84c5a00` | [Staged](STAGED.md) |
| [M0LTE.Ardop](../ardop/README.md) | ARDOP 1 | `880b921827d9d66eba27bb58b3c22552d36ed790` | [M0LTE](M0LTE-STAGED.md) |
| [Besra](../ardop/README.md) | ARDOP 1 | hfmodem tag `v0.10.3`, Burst off; setup records the resolved commit | [Staged](STAGED.md) |
| [ARDOP 2 TNC 2.0.0-alpha.2](../ardop/README.md#ardop-burst) | ARDOP Burst | 2.0.0-alpha.2, closed source and never redistributed; hashes in [ardop2-pins.json](../ardop/ardop2-pins.json) | [ARDOP Burst](../ardop/README.md#ardop-burst) |
| [ARDOP 2 TNC 2.0.0 field test 623](../ardop/README.md#ardop-burst) | ARDOP Burst | 2.0.0 field test 623, closed source and never redistributed; hashes in [ardop2-pins.json](../ardop/ardop2-pins.json) | [ARDOP Burst](../ardop/README.md#ardop-burst) |
| [Besra with Burst](../besra-burst/README.md) | ARDOP Burst | hfmodem tag `v0.10.3`; setup records the resolved commit | [Besra with Burst](../besra-burst/README.md) |

The VARA kits each have their own guide. The ARDOP kits share the
[ARDOP guide](../ardop/README.md), which lists their sources and build targets,
and [pins.json](../ardop/pins.json) records their archive hashes, source
inventories and licences.

[Path timing and station clocks](PROPAGATION.md) applies to eligible staged kits.

## Writing a kit

Build on the shared session and table checks, so a new kit's results carry the
same fields, verdicts and evidence as every other kit. First decide which
adapter roles the kit fills:

| Role | Contract and registration |
| --- | --- |
| VARA session | [VARA station contract](#adapter-contract), `interop_pair.py` |
| ARDOP session | [ARDOP adapter and timing](../ardop/README.md#timing-and-levels), `ardop/worker.py` |
| Table producer | Selected arrays and audio in `receipt_producers.py` |
| Table analyzer | Audio analysis in `interop_receipts.py`; [comparison API](TABLES.md#comparison-api) |
| Staged sweep | [Adapter interface](../CHANNELS.md#adapter-interface), built-in `sweep_backends.py` and planner capabilities |

A session adapter exchanges payloads between stations. A table producer supplies
generated audio and an answer key, and a table analyzer derives tables from
audio. A sweep adapter also implements the staged clock contract.

### Add a VARA session kit

1. Add `KIT/README.md`, `check.sh`, `cli.py`, `paths.py`, `prepare.py` and
   `checks.py`, with adapter sources and build inputs in the kit directory and
   a `run.py` for kit-specific cases if needed. The README records
   prerequisites, source selection and setup commands. `check.sh` selects
   Python, and `cli.py` uses `interop_kit.command_line` for setup, selftests
   and case commands.
2. In `paths.py`, record a source URL with an immutable commit, or an archive
   SHA-256 with a complete file inventory. Pin the toolchains and dependencies,
   keep the lockfiles, and record hashes for the adapter and build inputs. Use
   `interop_kit.cache(KIT)` for separate external sources and build products.
   Expose `validate()` and `provenance()` to check the prepared selection and
   record its identity. Validation rejects absent, changed or stale inputs
   without fetching or building anything.
3. `prepare.py` performs explicit setup, using only the Python standard library
   until dependencies are installed. It fetches the pinned sources, verifies
   their hashes, builds the adapter and writes a receipt with source,
   toolchain, runtime and adapter hashes. Ordinary imports, help, installation,
   builds and peer-free selftests must all work without setup and without
   launching a modem.
4. Register the kit in [console.py](../console.py) and the shared command
   choices in [interop_kit.py](../interop_kit.py). For sessions, add its
   station factory and label in [interop_pair.py](../interop_pair.py); a
   factory returns the kit identity and an `interop_sessions.Station` with its
   launcher. For table production or analysis, connect the adapter to
   [receipt_producers.py](../receipt_producers.py) or
   [interop_receipts.py](../interop_receipts.py). Declare what the station
   fixture can do in `STATIONS` in [interop_matrix.py](../interop_matrix.py);
   the matrix derives every pair's cells from it and reports the rest N/A.
5. List the kit's files in the package data in [pyproject.toml](../pyproject.toml),
   updating [MANIFEST.in](../MANIFEST.in) if
   source-distribution entries are missing. Add the kit to the distribution
   checks and the workflow selftest lists. Keep downloaded sources, build
   products and generated audio out of the distribution.
6. Run the shared [selftests](ENVIRONMENT.md#selftests) that need no prepared
   implementations, the kit's own selftests, and the repository and
   distribution checks. Verify the installed wheel outside the checkout.

### Adapter contract

A station exposes connection state, disconnection state, delivered bytes and
protocol events through the shared `Endpoint` interface. Its launcher receives
the run arguments, bandwidth, callsigns, a trace callback, a log path and
resource cleanup. Register cleanup for every process and resource. Expose host
checks only when commands and responses cross the implementation's host
interface.

The shared `Pipe` transport sends one newline-terminated request at a time.
`STEP N` is followed by N little-endian float64 PCM samples at 48 kHz. A reply
starts with the event-byte count as an unsigned 32-bit little-endian integer,
followed by the UTF-8 event lines and, for `STEP`, exactly N output samples in
the request's PCM format. Keep diagnostic output on stderr, since stdout is the
transport. The adapter translates connect, send, disconnect and polling
requests into the implementation's API. Deliveries are `DATA:` followed by hex
bytes; host-port adapters use `CMD:` for host response lines. Report each
delivered byte once, preserve event order and keep implementation logs.
[interop_sessions.py](../interop_sessions.py) supplies the transport,
deadlines, channel clock, delivery and host checks.

Table producers export the actual selected arrays before modulation, with
canonical shapes, dtypes, required masks and hashes. Analyzers receive copied
audio and public geometry in fresh processes, and the scoring parent reads the
answer separately. Keep answer files and selected names out of analyzer inputs,
apart from assumptions declared before analysis. Use the shared records that
bind files by hash and the comparison API, and record known values separately
from directly observed ones. Missing or unsupported analysis keeps an unresolved
reason for every affected table.

### Isolation and levels

Keep each kit's source, build and runtime selections separate, and verify each
selection before a case starts. Run commands through the shared dispatcher,
which applies nice 19 and sets all six numerical thread caps to 1. Give every
worker a time limit, and stop each process group when work ends, including
after timeouts and errors. Write run output to a fresh directory with
provenance and evidence from both directions.

Record the bandwidth, the requested level and the levels actually transmitted
and received. A pinned-level matrix case must hold payload construction and
retry geometry at the requested level in the required directions; handshake
level reports alone do not establish payload coverage. A component-mismatch
case must show that transmitted payloads used the changed entries. Fallback
invalidates that check, and a fixture without level control declares N/A
before running it. Built-in sessions establish only the levels evidenced in
that run.
