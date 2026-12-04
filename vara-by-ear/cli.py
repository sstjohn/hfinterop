#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Test vara-by-ear table agreement.

Commands: setup, tables, selftest.
Use selftest -k peer_free without prepared implementations."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(1, str(HERE.parent))
from interop_kit import command_line

if __name__ == '__main__':
    raise SystemExit(command_line(__doc__, HERE, ('tables',)))
