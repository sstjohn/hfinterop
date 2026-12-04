# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Apply the same kernel restrictions before a standalone native reference."""
import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ardop.isolation import install_linux
install_linux()
os.execv(sys.argv[1],sys.argv[1:])
