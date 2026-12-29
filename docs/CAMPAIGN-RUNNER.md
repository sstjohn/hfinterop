<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# One-box campaigns

`throughput campaign` owns a local process tree because matrix cells have no
cross-machine dependency. The JSON plan declares settings, stochastic conditions,
callers, directions, independent seeds, batch size, PCM retention and receive
headroom. Every setting × condition gets its own frozen `characterize-campaign/1`
invocation, including the two clean controls. Edit `campaign-plan.json` to select
the intended experiment; the runner has no built-in channel or SNR matrix.

```sh
hfinterop throughput campaign --plan campaign-plan.json \
  --validation evidence/channel-validation.json --admissions evidence/admissions.json \
  --out results/campaign --plan-only
hfinterop throughput campaign --out results/campaign --resume
```

Plan-only freezes the complete matrix and refuses missing admission evidence before
any measurement starts. Omit `--plan-only` to freeze and run in one invocation.
Admission and validation receipts must belong to the executing build and platform;
receipts copied from another machine do not qualify a new instance.

`--seeds`, `--batch-cells` and `--headroom-profile` override the input declaration
only when creating a campaign. Resume checks the saved matrix and receipts and
runs the same experiment. `--plan` on resume, if supplied, must match it.
A cell's directory can exist before its measurements finish.

The defaults use two session workers per matrix cell and as many concurrent cells
as fit the available CPU count (Linux affinity when available). One CPU uses one
worker. On 96 CPUs this is 48 cells × 2 workers. `--concurrent-cells` and
`--workers-per-cell` override either side; the unspecified side uses the remaining
CPUs. Their product cannot exceed available CPUs because these sessions advance
sample clocks as fast as computation permits. Numerical thread pools are
limited to one. Kit commands run at nice 19.

`--disk-budget-bytes` defaults to 20,000,000,000 per matrix cell;
`--free-floor-bytes` defaults to 10 GiB. Admission reserves the remaining budgets
of every active matrix cell plus the next one above that floor. Each child also
checks its session reservations and total directory budget. Completed cells keep
their logs and reports, so required disk grows throughout the campaign. These
bounds govern admission; other writers on the filesystem also consume disk.
When a cell cannot fit, active cells drain; resume after providing capacity.

`--cell-wall-budget-seconds` defaults to 3600, including the cell's 1800-second
report allowance. An optional `--wall-budget-seconds` bounds the whole invocation;
new cells stop launching early enough to reserve their full wall budget and
`--report-budget-seconds` (default 1800) for the final report. Resume grants another
invocation budget. A cell that exhausts its measurement budget remains incomplete.

Resume verifies retained attempts, skips fully reported matrix cells, and uses
`throughput report-only` for finalized batches whose reports were interrupted.
Unfinished measurements resume as `hfinterop throughput --resume` does, and a
partial cell may retry failed sessions under that policy. Finalized
infrastructure failures stay in the results and give a nonzero exit.

`summary-NNNNNN/summary.txt`, CSV, JSON and plots use the throughput renderer.
Repeated clean controls share the same condition and seed, so the summary counts
the first declared observation once. Missing observations are listed. `complete.json` distinguishes
a finished summary from a successful campaign. Exit 0 requires every planned cell
to finish with valid observations and clean teardown; blocked preflight returns 2,
and incomplete or failed observations return 1. Cell logs are beside their directories.

## Linux preparation

The ARDOP target declarations and pinned managed SDK cover Linux ARM64.
Use a clean Debian 13 ARM64 instance and a clean bench checkout:

```sh
bash campaign-linux-setup.sh campaign-state
source campaign-state/environment.sh
source campaign-state/venv/bin/activate
```

The script installs Python 3.13, the numeric lock, native compiler prerequisites,
Shrike on hfmodem v0.10.3 (commit `a80508fd987b25018a6fad008cbd956df489d784`), the
pinned hf, and the ardopcf, m0lte and Besra builds. Source archives, managed packages
and the SDK are checked against their pinned digests. The state directory must be
new because build receipts bind paths and inputs. System packages come from
Debian's configured repositories, so the OS image is not reproducible.

Admission follows setup. On that instance, run channel validation,
ARDOP fidelity and the qualification and admission procedures for each
selected setting, then collect their receipts into the `protocol:kit:Hz` admission
map. See [throughput admission](THROUGHPUT.md), [Shrike qualification](../shrike/README.md)
and [ARDOP preparation](../ardop/README.md). For example:

```sh
hfinterop channel-validate --extended --out evidence/channel-validation.json
hfinterop --kit ardop fidelity ardopcf --out evidence/ardopcf-fidelity
```

Before the campaign, verify package availability, compiler and native builds, P4
C2 prewarming, the ARDOP fidelity gates and fresh admission receipts. Then measure
peak RSS and disk on a small selected matrix before filling the machine; receipts
record CPU and artifacts but no process-tree memory peak. Preflight refuses an
unsupported architecture or a setting without qualification.
