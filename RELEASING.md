# Releasing hfinterop

Development history stays private. The public repository contains one snapshot
commit per version, named `hfinterop VERSION`. Only the release checkout has an `origin`.

## Prepare a snapshot

1. Select the release version. Reconcile the changelog with the last public release.
2. Align package metadata with that version when preparing the actual release.
3. Review [publish/manifest.toml](publish/manifest.toml). Add each new public file explicitly.
4. Commit reviewed development changes. Check `git status --short` for a clean worktree.
5. Keep the private denylist outside both repositories.
6. Set the [verification environment](#verification-environment).
7. Run the export checks:

   ```sh
   nice -n 19 python -m pytest -q tests/test_export.py tests/test_private_denylist.py
   ```

8. Create a fresh snapshot outside the checkout:

   ```sh
   nice -n 19 python publish/export.py --out /tmp/hfinterop-public
   ```

The exporter copies current files. Export reviewed files only.
Never merge or push development history into the public repository.

## Prepare the release checkout

### First release

Initialize a separate `hfinterop_release` Git repository. Export into that repository;
the destination can contain only `.git`. Set its `origin` to
`https://github.com/sstjohn/hfinterop.git`.

### Later release

Export into a fresh directory. Synchronize that snapshot into the existing release
checkout. Remove obsolete files. Keep `.git` and previous snapshot commits.

Continue with artifact verification before creating the snapshot commit.

## Verification environment

Use a separate environment with `build`, `twine` and `pytest` installed.
Run heavy checks serially. Set these limits before raw Python or pytest commands:

```sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 BLIS_NUM_THREADS=1
export NUMBA_NUM_THREADS=1 RAYON_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
```

## Verify candidate artifacts

1. In the release checkout, build an sdist and a wheel from that sdist:

   ```sh
   nice -n 19 python -m build
   nice -n 19 python -m twine check dist/*
   nice -n 19 python -m pytest -q tests
   ```

2. Create a fresh external Python 3.13 virtual environment.
3. Install the built wheel's `[ardop,test]` extra at nice 19.
4. Clear `PYTHONPATH`, `HFMODEM_TREE`, `HFMODEM_INTEROP_ROOT`, interpreter overrides and cache overrides.
5. Run `python -m pip check` at nice 19.
6. Run `hfinterop --help` at nice 19.
7. Outside both checkouts, run the installed selftests:

   ```sh
   for kit in shared ardop kestrel opennms xara speedbird xara-streisand xaranext verityrf vara-by-ear; do
     nice -n 19 /path/to/fresh-venv/bin/hfinterop --kit "$kit" selftest -q -k peer_free || exit
   done
   nice -n 19 /path/to/fresh-venv/bin/hfinterop channel-selftest -q
   nice -n 19 /path/to/fresh-venv/bin/hfinterop channel-validate --extended --out /absolute/private/channel-validation.json
   ```

8. Qualify prepared adapters separately: run fresh fidelity checks, the supported
   ARDOP baseline matrix, one selected VARA smoke sweep and one ARDOP smoke sweep.
   Keep their evidence outside the snapshot. Kestrel needs its pinned checkout
   and explicit `HFMODEM_TREE` selection.
9. Check installed commands and documentation links from outside the checkout.

A failed candidate returns to development. Replace the candidate snapshot and
repeat affected verification before creating its release commit.

## Create the release commit

1. Stage explicit paths in the verified release checkout.
2. Write `hfinterop VERSION` to a message file outside both repositories.
3. Set both Git commit identities to `Saul St John <saul.stjohn@gmail.com>`.
4. Create the snapshot commit through the development checkout's gate:

   ```sh
   nice -n 19 python /path/to/hfinterop/publish/private_denylist.py \
     --tree /path/to/hfinterop_release --message-file /tmp/release-message --commit
   ```

Each version adds exactly one snapshot commit.

### Commit gate

The gate checks the export tree and freezes the index with `git write-tree`.
It scans that immutable tree and the exact message bytes. It uses `git commit-tree`
and compare-and-swap `git update-ref` with hooks disabled. It verifies the created
tree and message byte for byte. Verification failure restores the previous ref and fails.

### Private denylist

Exports require `~/.config/hfmodem/export-denylist` unless `HF_EXPORT_DENYLIST`
selects another path. Never print, commit or copy the rules into a public tree.
Tests use temporary neutral rules.

The file contains one case-insensitive Python regular expression per line.
Each expression matches whole words or identifiers. Letters, digits and underscore
are word characters; dots, hyphens and spaces separate words. Boundaries cover each
entire expression, including alternatives. The scanner also checks encoded payload
lines. It ignores blank lines and lines starting with `#`. Missing, empty, unreadable
or invalid rules block export.

The exporter scans paths, file bytes, ZIP members and the release message.
The default message is `hfinterop VERSION`. `--message-file` selects another message.

## Publish

Publishing is a separate operator step after local verification and the commit gate.

1. Configure the repository's `pypi` environment.
2. Configure the [PyPI trusted publisher](https://docs.pypi.org/trusted-publishers/using-a-publisher/) for `release.yml`.
3. Push only the release checkout's tested snapshot commit and matching `vVERSION` tag.
4. Make the tag match `pyproject.toml`.
5. To repeat a release, start the `release` workflow manually from the `vVERSION` tag.

The workflow builds and tests on Ubuntu/macOS. It publishes the wheel and sdist to PyPI.
Local export and verification do not push, tag or publish artifacts.
