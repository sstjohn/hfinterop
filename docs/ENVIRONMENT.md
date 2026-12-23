<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Environment

This guide covers checking an installation, process priority and thread limits,
and running hfinterop from a source checkout.

## Selftests

Install the optional test dependencies, then run the selftests that need no
prepared implementations:

```sh
python -m pip install 'hfinterop[ardop,test,signum]'
for kit in shared ardop mercury freedata shrike hf signum kestrel opennms xara xara-streisand xaranext speedbird verityrf vara-by-ear linuxale willt125; do
  hfinterop --kit "$kit" selftest -q -k peer_free || exit
done
hfinterop channel-selftest -q
```

Pair and table runs do not need the `test` extra.

## Execution settings

Commands request nice 19 (low CPU scheduling priority) and limit these numerical
thread pools to 1:
`OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS`,
`VECLIB_MAXIMUM_THREADS`, `NUMEXPR_NUM_THREADS` and `BLIS_NUM_THREADS`.
Each process runs its numerical work single-threaded; `hfinterop throughput` can run several such processes at once (see `--workers`). For raw Python checks, also set `NUMBA_NUM_THREADS=1`
and `RAYON_NUM_THREADS=1`.

## Running from source

From a source checkout, install the harness with
`python -m pip install -e '.[ardop,test]'`. The `check.sh` wrappers also work
from the hfinterop root or from the older hfmodem `tools/interop` layout.

To run against a complete hfmodem runtime checkout, set:

```sh
export HFMODEM_INTEROP_PYTHON=/tmp/hfinterop-venv/bin/python
export HFMODEM_TREE=/absolute/path/to/hfmodem
```

`HFMODEM_TREE` selects all three runtime `packages/` trees from that checkout.
`HFMODEM_INTEROP_ROOT` is still accepted as an alias, but `HFMODEM_TREE` takes
precedence. The three runtime packages supply NumPy, SciPy and the other
dependencies, and only the selftests need pytest. Install dependencies before
selecting a checkout. Editable installations work too:

```sh
"$HFMODEM_INTEROP_PYTHON" -m pip install -e /path/to/hfmodem/packages/hfhost \
  -e /path/to/hfmodem/packages/creance -e /path/to/hfmodem/packages/hfmodem
```

The shell scripts use `HFMODEM_INTEROP_PYTHON` when it is set. Otherwise,
inside hfmodem they use the checkout's `.venv/bin/python` or the shared
worktree environment, and standalone they use `python3` from PATH.

Use absolute paths for overrides. Commands reject missing packages, incomplete
trees and modules loaded from another tree. The checkout's location alone does
not select Kestrel; the Kestrel kit verifies its own pinned commit.
