# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Setup, preflight and capabilities for hfmodem's hfmodem-aether kit."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from single_impl.hfmodem import main

if __name__ == '__main__':
    raise SystemExit(main('hfmodem-aether'))
