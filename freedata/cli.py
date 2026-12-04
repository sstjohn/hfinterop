# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from single_impl.cli import main
if __name__=='__main__':raise SystemExit(main('freedata',sys.argv[1:]))
