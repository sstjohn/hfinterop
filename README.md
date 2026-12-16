<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# hfinterop

hfinterop is an offline testbench for compatibility and performance across
high-frequency (HF) data modems. Kits exchange generated pulse-code modulation
(PCM) audio through a simulated HF channel, so no radio is involved.

The following kits provide session, table and throughput checks:

| Protocol | Modem | Compatibility checks | Throughput |
| --- | --- | --- | --- |
| ARDOP 1 | [ardopb](ardop/README.md) | with the other ARDOP kits | Yes |
| ARDOP 1 | [ardopcf](ardop/README.md) | with the other ARDOP kits | Yes |
| ARDOP 1 | [Besra](ardop/README.md) | with the other ARDOP kits | Yes |
| ARDOP 1 | [M0LTE.Ardop](ardop/README.md) | with the other ARDOP kits | Yes |
| FreeDATA raw ARQ/1 | [FreeDATA](freedata/README.md) | self-pairs only | Yes |
| Ion HF | [Ion HF](ion/README.md) | self-pairs only | Yes |
| Mercury carousel | [Mercury](mercury/README.md) | self-pairs only | Yes |
| PACTOR 1 | [hf](signum/README.md#build) | with shrike and signum | Yes |
| PACTOR 1/2/3/4 | [shrike](shrike/README.md) | with hf at PACTOR 1; signum at PACTOR 1/2/3 (PACTOR 2 experimental) | Yes |
| PACTOR 1/2/3 | [signum](signum/README.md) | with shrike at PACTOR 1/2/3 (PACTOR 2 experimental); hf at PACTOR 1 | Yes |
| VARA | [Kestrel](kestrel/README.md) | with the other VARA kits | Yes |
| VARA | [opennmsmodem](opennms/README.md) | with the other VARA kits | Yes |
| VARA | [SPEEDBIRD](speedbird/README.md) | with the other VARA kits | Yes |
| VARA tables | [vara-by-ear](vara-by-ear/README.md) (tables only) | table agreement only; no session pairs | No |
| VARA | [VerityRF](verityrf/README.md) | with the other VARA kits | Yes |
| VARA | [Xara](xara/README.md) | with the other VARA kits | Yes |
| VARA | [xara-streisand](xara-streisand/README.md) | with the other VARA kits | Yes |
| VARA | [XaraNext](xaranext/README.md) | with the other VARA kits | Yes |

Not every platform supports every modem; each kit's README gives its platforms.

The bench checks session delivery and table agreement, and compares application
throughput under the same channel conditions. Every run keeps the inputs, traces
and checks behind its verdicts. A pass shows agreement for the versions,
settings and cases recorded in the result. A mismatch is a finding about the
implementations, not a failure of the bench.

Throughput support in the table means support in the common comparison. Pairing
support describes test coverage, not a claim that every case passes. The [signum
conformance guide](signum/README.md) explains the experimental PACTOR 2
interface and retained findings. [Kits and pins](docs/KITS.md#kits-and-pins)
lists the default source selections.

Use hfinterop to check a new or changed implementation before it goes on the
air, compare implementations under identical channel conditions, or add an
implementation of your own and run it through the same checks.

## Install

hfinterop needs Python 3.13. Create a virtual environment, activate it and
install:

```sh
python3.13 -m venv /tmp/hfinterop-venv
. /tmp/hfinterop-venv/bin/activate
python -m pip install hfinterop
hfinterop --help
```

The commands below assume this environment is active. Installing hfinterop does
not prepare any external implementation; each kit's setup does that, fetching
pinned sources unless the kit's README describes a verified offline cache. Every
kit takes the same arguments through `hfinterop --kit KIT` and through its
`check.sh` script. Add `--help` to any command to see its options without
starting an implementation. [Environment](docs/ENVIRONMENT.md) covers the
selftests, thread and priority limits, and running from a source checkout.

## First run

Choose a protocol and implementation from the table above, then follow its kit
README to install prerequisites and prepare the pinned source version. A kit is
the setup, adapter and test commands for an implementation; the adapter connects
it to the bench. Run any required fidelity checks, which compare the adapter
with the implementation's native behavior, before running sessions or throughput
comparisons.

Start with one short session using the kit's guide. A pair connects two
implementations of the same protocol; a self-pair connects two instances of one
implementation. The task sections below include setup and session examples and
links to the protocol guides. Choose a fresh output directory and keep the whole
directory, including any prerequisite check results.

## Reading results

A result is only meaningful together with its recorded versions, settings, case
inventory and coverage. Results read the same for every kit.

`summary.txt` or `summary.md` has the summary, and `result.json` the structured
results and provenance. Per-case results, traces, events and logs explain
individual checks and failures. Answer JSON and NPZ files keep the selected
tables and required coverage; derived tables and analyzer diagnostics keep the
analyzer output, assumptions and differences. When a command records audio, it
goes in directional WAV files. Receipts are records that link selections, inputs
and evidence by hash. A receipt does not certify a verdict on its own. Keep the
whole output directory together with any input pins you supplied.

Exit code 0 means the command's required checks succeeded, and 1 means the run
did not meet its success conditions. Where a command handles them, invalid
arguments, missing prerequisites and input or setup errors exit with 2. Any
other nonzero code comes from an interrupted or failed process, so check the
logs.

[Reading results](docs/RESULTS.md) defines the terms, case statuses, session
outcomes, host checks, reported fields, table verdicts and coverage, and each
command's success condition.

## Tasks

The shared tasks configure channel conditions and compare application
throughput. Session setup and commands follow by protocol family.

### Staged sessions and propagation

Staged sessions advance the modems and channel together on a shared audio sample
clock. These guides cover setup and propagation settings:

- [Run staged sessions](docs/STAGED.md), including Kestrel and VerityRF.
- [Prepare M0LTE on macOS and run staged sessions](docs/M0LTE-STAGED.md).
- [Configure path delay, long paths, echo and station clocks](docs/PROPAGATION.md).

### Channel sweeps

Sweeps pass ARDOP or VARA sessions, or synthetic test tones, through a common
simulated channel in both audio directions, under conditions you choose, and
record local measurements for each cell. `hfinterop channel-selftest -q` checks
the simulator. [Channels and sweeps](CHANNELS.md) walks through a first run and
covers plans, channel models, measurements and the adapter interface. [Path
timing and station clocks](docs/PROPAGATION.md) covers short/long paths,
independent echoes, sample-clock offsets, validation and optional throughput
axes.

### Application throughput

`hfinterop throughput` measures verified application throughput over fixed
observation budgets across the throughput-capable kits, including FreeDATA, Ion
HF and Mercury, in one comparison under the same channel conditions. Each
selected endpoint needs current evidence of timing, queue limits and calibrated
output. Reports include measured occupied bandwidth and a theoretical capacity
reference (Shannon capacity for additive white Gaussian noise). Every kit uses
the same 16,384-byte host limit, topped up at every host-input (`HOST`) stage.
The [Throughput bench](docs/THROUGHPUT.md) covers workload profiles, required
checks, paired comparisons, precision targets and local reports.

### ARDOP 1 sessions

`--kit ardop` selects the ARDOP kit family, and its own `--kits` option picks
ardopcf, ardopb, M0LTE.Ardop or Besra, each built from pinned sources. These
kits exchange PCM and host commands on a sample clock. `hfinterop --kit ardop
pair --kits KIT [KIT]` runs one pair, and `hfinterop --kit ardop matrix` runs
the full matrix. The [ARDOP guide](ardop/README.md) covers setup, fidelity
checks, scenarios and profiles, and the ARDOP result records.

#### First session

The C kits need only a C compiler; the [ARDOP
guide](ardop/README.md#prerequisites) lists the rest. Prepare ardopcf and
ardopb, run their fidelity checks, and pair them at 500 Hz with A calling:

```sh
export HFINTEROP_ARDOP_CACHE=/absolute/path/to/ardop-cache
hfinterop --kit ardop setup ardopcf
hfinterop --kit ardop setup ardopb
hfinterop --kit ardop fidelity ardopcf --out /tmp/ardopcf-fidelity
hfinterop --kit ardop fidelity ardopb --out /tmp/ardopb-fidelity
hfinterop --kit ardop pair --kits ardopcf ardopb --bandwidths 500 --callers A \
  --out /tmp/hfinterop-first-ardop
hfinterop --kit ardop results /tmp/hfinterop-first-ardop/result.json
```

Fidelity checks compare each adapter with its native reference, and pair runs
require that evidence, so keep those directories.

### FreeDATA, Ion HF and Mercury self-pairs

[FreeDATA, Ion HF and Mercury](docs/SINGLE-IMPLEMENTATION.md) provide isolated
PCM self-pairs on Linux ARM64; macOS is not yet qualified. Interoperability with
a second implementation is reported as not applicable; connection and delivery
outcomes are still reported. Their sample-clock endpoints, which advance by
audio sample count, require current timing, storage and waveform checks to enter
the common throughput bench. Mercury and FreeDATA also retain diagnostic pairs
paced by elapsed time; Ion HF has only a sample-clock interface. The guide
covers pinned setup, comparison with native behavior and the checks required for
throughput runs.

### PACTOR sessions

The [shrike guide](shrike/README.md) and [signum conformance
guide](signum/README.md) cover PACTOR 1, 2 and 3 pair checks, including the
experimental PACTOR 2 interface. The [hf build
instructions](signum/README.md#build) cover the PACTOR 1 peer. The modem table
above lists pairing and throughput support for each kit.

### VARA sessions

`hfinterop pair --a X --b Y` runs sessions between two prepared VARA station
kits, at each bandwidth and with each caller unless you narrow the selection.
`hfinterop matrix-v02 --out RUN` runs the station table matrix: matching and
deliberately mismatched tables across callers and bandwidths. [VARA
sessions](docs/VARA.md) covers both commands, their settings and their output.

#### First session

Complete the [Kestrel prerequisites](kestrel/README.md#prerequisites), point
`HFMODEM_TREE` at that pinned checkout by absolute path, and complete the
[opennmsmodem prerequisites](opennms/README.md#prerequisites). Then prepare both
kits and run one pair case:

```sh
export HFMODEM_TREE=/absolute/path/to/pinned-hfmodem
hfinterop --kit kestrel setup
hfinterop --kit opennms setup
hfinterop pair --a kestrel --b opennms --bw 500 --caller kestrel \
  --out /tmp/hfinterop-first-pair
```

Kestrel calls at 500 Hz bandwidth, and each station sends 256 bytes before
disconnecting. If the output directory already exists, choose a fresh path.
`/tmp/hfinterop-first-pair/summary.txt` gives the outcome of each selected case,
and `result.json` holds the checks and settings behind it. If an adapter exposes
a host interface, the [host checks](docs/RESULTS.md#host-checks) apply as well.
Exit code 0 means every selected pair case passed.

#### Table checks and round trips

A VARA station builds each frame from a set of tables for every bandwidth and
level, including reference signals (pilots), frequency hopping patterns, frame
markers and data scrambling (whitening). The built-in tables are the default,
and a keying name selects a different generated set. Two stations work together
only when their tables match, and hfinterop compares tables directly as well as
through sessions.

A table check has two sides. A producer kit generates audio and exports the
tables it selected for that audio, which form the answer key. An analyzer then
derives tables from the audio alone, and the comparison reports which entries
agree and how much of each table the audio covered.

- `receipts` runs one producer and both analyzers over generated audio.
- `roundtrip` picks random keying names, runs sessions between stations built
  from each name, and has both analyzers derive the tables from the session
  audio, knowing only the space the names were drawn from. A complete-key pass
  shows that an analyzer arrived at the tables the stations used.
- `defaults` derives the default tables from audio produced by each
  implementation.
- `tables` compares tables derived from a corpus of recorded audio with those
  of hfmodem's generator.

To run a basic round trip, prepare Kestrel, XaraNext and vara-by-ear with their
setup commands and run five random keyings:

```sh
hfinterop roundtrip --seeds 5 --out /tmp/hfinterop-roundtrip
```

[Table checks](docs/TABLES.md) covers each command, the receipts and external
inputs, and the comparison API.

## Adding an implementation

Each implementation lives in a kit directory beside the shared harness. A kit
can fill one or more adapter roles: a VARA or ARDOP session station, a table
producer, a table analyzer, or a staged sweep station. [Writing a
kit](docs/KITS.md#writing-a-kit) lists the roles, the steps for a new VARA
session kit, the adapter contract and the isolation rules.

## Limits

Agreement applies to the versions, settings and cases in each result, so repeat
cases after an implementation changes. Shared pairs need no radio hardware, and
they do not test radio-frequency hardware, audio devices, computer control of
radios (CAT), real-time processor deadlines, frequency modulation (FM), the KISS
packet interface or encryption. [Shared sweeps](CHANNELS.md) cover the common
channel models.

The two channels set levels differently. The [Xara kit
channel](xara/README.md#existing-kit-channel) fixes the root-mean-square noise
level and varies signal level for finite signal-to-noise ratios, while the
common channel fixes reference signal power and varies noise power. Record the
channel interface and level policy. [Receipt
integrity](docs/TABLES.md#integrity) describes the evidence trust boundary.

## Origin

hfinterop grew out of the compatibility tests in hfmodem's own test framework.
[hfmodem](https://hfmodem.ssj.lol) is a software HF data modem supporting ARDOP,
PACTOR 1 to 4 and VARA, among other modes.
