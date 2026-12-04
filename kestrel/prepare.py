# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Prepare the HFMODEM_TREE checkout at the verified source commit."""
import argparse
import json
import subprocess
import sys

from interop_kit import ROOT, source_identity, write_receipt
from paths import CACHE, HERE, PACKAGES, RECEIPT, verify_checkout


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    try:
        verify_checkout()
        source_identity(ROOT)
        requirements = tuple(str(ROOT / 'packages' / name) for name in PACKAGES)
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                        *requirements], check=True, timeout=3600)
        # pip may have replaced installed modules; inspect them in a fresh interpreter.
        script = ('import sys; sys.path[:0] = sys.argv[1:]; '
                  'import json; from paths import current; print(json.dumps(current()))')
        chosen = json.loads(subprocess.check_output(
            [sys.executable, '-I', '-B', '-c', script, str(HERE), str(HERE.parent)], text=True, timeout=120))
        CACHE.mkdir(parents=True, exist_ok=True)
        write_receipt(RECEIPT, chosen)
        print(f'Ready: Kestrel at {chosen["source_url"]}, environment {sys.executable}')
        return 0
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f'setup failed: {error}')
        return 1
