#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Test XaraNext HF compatibility.

Commands: setup, keygen, pair, selftest.
Use selftest -k peer_free without prepared implementations."""
from pathlib import Path
import os
import subprocess
import sys

sys.path.insert(1, str(Path(__file__).resolve().parent.parent))
from interop_kit import CAPS, command_line

if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == 'keygen':
        for name in CAPS:
            os.environ[name] = '1'
        if os.getpriority(os.PRIO_PROCESS, 0) < 19:
            os.nice(19 - os.getpriority(os.PRIO_PROCESS, 0))
        import keygen
        try:
            raise SystemExit(keygen.main(sys.argv[2:]))
        except (RuntimeError, OSError, subprocess.SubprocessError) as error:
            print(f'keygen failed: {error}', file=sys.stderr)
            raise SystemExit(2)
    raise SystemExit(command_line(__doc__, Path(__file__).resolve().parent, ('pair',)))
