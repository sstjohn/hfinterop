#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Check hfmodem's 2G ALE transmissions with LinuxALE.

Commands: setup, run, tables, selftest.
Use selftest -k peer_free without a prepared LinuxALE."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(1, str(HERE.parent))
from interop_kit import command_line

if __name__ == '__main__':
    raise SystemExit(command_line(__doc__, HERE, ('run', 'tables')))
