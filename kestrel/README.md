<!-- SPDX-License-Identifier: AGPL-3.0-only -->
<!-- SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ) -->

# Offline Kestrel compatibility tests

This kit supports ongoing compatibility testing of
[Kestrel](https://github.com/sstjohn/hfmodem) with other open implementations of
the VARA protocol. It exchanges generated PCM through the shared runner and
provides a Kestrel↔Kestrel control. A pass shows agreement for the tested versions
and cases. Runs need no radio, sound device or CAT.

Run the kit from hfinterop or from `tools/interop` in hfmodem. Setup and test
commands run only when requested. Normal installation, builds, pytest and
release qualification do not prepare peers or run these cases.

## Start in a clean environment

Use the [shared Python environment](../README.md#first-pair) with Python 3.13 or
later. Commands below run from the interop root. First setup needs network
access to the Python Package Index.

```sh
bash kestrel/check.sh setup
bash kestrel/check.sh control --bw 500 --caller a \
  --out /tmp/hfmodem-kestrel-first
```

The shell entry uses `HFMODEM_INTEROP_PYTHON` when set, otherwise `python3` on
PATH, with the shared entry's checkout environment selection. Setup itself uses
only the Python standard library. Pytest is needed only for explicit harness
selftests; those named `peer_free` need no setup:

```sh
bash kestrel/check.sh selftest -q
bash kestrel/check.sh selftest -q -k peer_free
```

## Select the peer explicitly

Setup defaults to [hfmodem 0.7.1 on PyPI](https://pypi.org/project/hfmodem/0.7.1/),
with `hfhost==0.7.1` and `creance==0.7.1`. It installs these exact releases into
the selected Python environment and records their versions, source hashes and
interpreter in a receipt. Use a dedicated virtual environment.

Set `HFMODEM_TREE=/absolute/path/to/hfmodem` for an explicit checkout. Setup
installs that tree's three runtime packages and runs import directly from their
source trees through the existing selector. Missing or inconsistent package
trees fail. Keep the same selector for setup and runs; unset it and run setup
again to restore the default release. Runs validate the receipt and refuse a
changed source or environment. Pairing never fetches or installs packages.

Kestrel retains its upstream license in its distribution. No peer source is
bundled with this kit; the harness is AGPL-3.0-only.

## Checks and evidence

Use a fresh `--out` directory. Controls default to BW500, BW2300 and BW2750 with
both stations calling: six cases. A and B are Kestrel; callers are `a` or `b`.
Each case checks exact payloads both ways, both host interfaces and orderly
disconnect. The shared channel is clean 48 kHz PCM with 50 ms delay each way.

```sh
bash kestrel/check.sh control --keep-going --out /tmp/kestrel-control
bash kestrel/check.sh control --registered --bytes 4096 --compression TEXT \
  --keep-going --out /tmp/kestrel-control-text
```

Commands request nice 19 and set all six numerical thread caps to 1. Failure
returns nonzero; `--keep-going` retains failure status while completing cases.
Results include JSON, summaries, traces, source identity and harness hashes.
See the [shared checks and scope](../README.md#passes-and-results).

## Cache and source paths

The receipt lives under
`${XDG_CACHE_HOME:-$HOME/.cache}/hfmodem/kestrel-interop/<source-id>`, namespaced
by the selected checkout or kit path. `HFMODEM_INTEROP_CACHE` selects a parent
cache; this kit adds its own `kestrel` subdirectory. Moving the kit or changing
its selected runtime requires setup again.

## Any modem pair

`pair` delegates to the [shared entry](../README.md). A defaults to Kestrel,
B is `--with`, and either station may call. Prepare both selected peers with
their own kit's setup first. All three HF bandwidths and both callers run by
default.

```sh
bash opennms/check.sh setup
bash kestrel/check.sh pair --with opennms --bw 500 \
  --keep-going --out /tmp/kestrel-opennms-pair
```
