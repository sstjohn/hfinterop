# Releasing hfinterop

Development history stays private. The public repository has one snapshot commit
per version, named `hfinterop VERSION`, following hfmodem's release convention.
Export reviewed files from the development checkout; never merge or push its
history into the public repository. Only the release checkout has an `origin`.

1. Update `pyproject.toml` in the development checkout, review the exact allowlist
   in [publish/manifest.toml](publish/manifest.toml), and commit the changes.
   New files require an explicit allowlist entry. The exporter copies the current
   files, so start with a clean worktree (`git status --short`).
2. Run the export checks and create a fresh snapshot outside the checkout:

   ```sh
   python3.13 -m pytest -q tests/test_export.py
   python3.13 publish/export.py --out /tmp/hfinterop-public
   ```

   Exports require a private denylist at `~/.config/hfmodem/export-denylist`,
   overridden by `HF_EXPORT_DENYLIST`. Keep it outside both repositories.
   It contains one case-insensitive Python regular expression per line. Each
   expression matches whole words/identifiers: letters, digits and underscore
   are word characters; dots, hyphens and spaces separate words. Boundaries
   cover the entire expression, including alternatives. Encoded payload lines
   are still scanned. Blank lines and lines starting with `#` are ignored. Missing, empty, unreadable or
   invalid rules block export. Rules and their contents must never be committed
   or copied into a public tree. Tests use temporary neutral rules.
   The exporter checks paths, file bytes, ZIP members and the release message
   (default `hfinterop VERSION`; override with `--message-file`).

3. For the first release, initialize a separate `hfinterop_release` Git repository
   and export into it (the destination may contain only `.git`). Set its `origin`
   to `https://github.com/sstjohn/hfinterop.git`. For later versions, export into
   a fresh directory and synchronize it into the existing release checkout,
   removing obsolete files while preserving `.git`. Preserve earlier release
   commits; each new version adds exactly one snapshot commit. Use explicit
   paths when staging. Write `hfinterop VERSION` to a message file outside the
   repositories, then create the commit through the development checkout's gate:

   ```sh
   python3.13 /path/to/hfinterop/publish/private_denylist.py \
     --tree /path/to/hfinterop_release --message-file /tmp/release-message --commit
   ```

   This checks the export tree, freezes the index with `git write-tree`, and scans
   that immutable tree and the exact message bytes. It uses `git commit-tree` and
   a compare-and-swap `git update-ref` with all hooks disabled, then verifies the
   created tree and message byte for byte. Verification failure rolls back the
   ref and fails.
   Use both author and committer `Saul St John <saul.stjohn@gmail.com>`.
4. In the release checkout, build with `python -m build` (sdist, then wheel from
   that sdist), run `python -m twine check dist/*`, and run
   `python -m pytest -q tests`. Use a separate build environment with `build`,
   `twine` and `pytest` installed.
5. In a fresh external Python 3.13+ venv, install the built wheel's `[test]`
   extra alongside the **published PyPI** `hfmodem==0.7.1`, `hfhost==0.7.1` and
   `creance==0.7.1` for version 0.1.1. Run installation and verification at nice
   19. Clear `PYTHONPATH`, `HFMODEM_TREE`, `HFMODEM_INTEROP_ROOT`, interpreter and
   cache overrides. Run `python -m pip check`, `hfinterop --help`, and, outside
   both checkouts:

   ```sh
   for kit in shared kestrel opennms xara speedbird xara-streisand vara-by-ear; do
     nice -n 19 /path/to/fresh-venv/bin/hfinterop --kit "$kit" selftest -q -k peer_free || exit
   done
   ```

   No peer setup is needed. Report any need for an unreleased runtime version;
   do not substitute a development checkout for the published packages.

Public publishing is a separate operator step after local verification: configure
the repository's `pypi` environment and
[PyPI trusted publisher](https://docs.pypi.org/trusted-publishers/using-a-publisher/)
for `release.yml`. Push only the release checkout's tested snapshot commits and
the matching `vVERSION` tag. The tag must match `pyproject.toml`; the existing
workflow builds, tests on Ubuntu/macOS, and publishes the wheel and sdist to PyPI.
To rerun a release, start the `release` workflow by hand from the `vVERSION` tag.
Local export and verification do not push, tag, or publish anything.
