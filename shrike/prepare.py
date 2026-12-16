# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Build only the explicitly selected checkout; setup never fetches a fallback."""
import argparse
import json
import os
import subprocess
import sys
from interop_kit import write_receipt, ROOT, CAPS
from shrike import paths


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    paths.verify_checkout()
    env = os.environ | {k: '1' for k in (*CAPS, 'CARGO_BUILD_JOBS', 'RUST_TEST_THREADS', 'RAYON_NUM_THREADS', 'NUMBA_NUM_THREADS')}
    env['HFMODEM_NATIVE'] = '1'
    # Build log is retained beside the receipt, including rustc optimization flags.
    paths.CACHE.mkdir(parents=True, exist_ok=True)
    log_path = paths.CACHE / 'native-build.log'
    with log_path.open('x') as log:
        subprocess.run([sys.executable, 'setup.py', 'build_rust', '--inplace', '--release', '-v'],
                       cwd=ROOT / 'packages/hfmodem', env=env, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=3600)
    prewarm_cache(env)
    # Fresh imports cannot retain an extension loaded before setup.
    script = ('import json; from shrike.paths import current; print(json.dumps(current()))')
    raw = subprocess.check_output([sys.executable, '-c', script], cwd=paths.HERE.parent, env=env, text=True)
    write_receipt(paths.RECEIPT, json.loads(raw))
    return 0


def prewarm_cache(env):
    script = ('from shrike.paths import imports; imports(); '
              'from shrike.p4 import capability; '
              'import sys; sys.exit(0 if capability()["status"] == "ready" else 3)')
    probe = subprocess.run([sys.executable, '-c', script], cwd=paths.HERE.parent, env=env)
    if probe.returncode == 3:
        return
    probe.check_returncode()
    with (paths.CACHE / 'c2-prewarm.log').open('x') as log:
        subprocess.run([sys.executable, '-m', 'hfmodem.shrike.p4c2generated'],
                       cwd=paths.HERE.parent, env=env, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=1800)
        subprocess.run([sys.executable, '-m', 'hfmodem.shrike.p4c2generated', '--check'],
                       cwd=paths.HERE.parent, env=env, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=180)
