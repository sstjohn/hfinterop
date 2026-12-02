# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Install the pinned PyPI runtime or the explicitly selected HFMODEM_TREE packages."""
import argparse
import json
import subprocess
import sys

from interop_kit import ROOT, source_identity, write_receipt
from paths import CACHE, HERE, PACKAGES, RECEIPT, REQUIREMENTS


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    try:
        if ROOT is not None:
            source_identity(ROOT)  # Refuse an incomplete tree before installing anything.
        requirements = REQUIREMENTS if ROOT is None else tuple(str(ROOT / 'packages' / name) for name in PACKAGES)
        options = [] if ROOT is not None else ['--index-url', 'https://pypi.org/simple', '--force-reinstall']
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                        *options, *requirements], check=True, timeout=3600)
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
