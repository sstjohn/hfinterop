# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""ARDOP full-admission evidence shared by every kit.

Lives outside ardop/ on purpose: files there are bound into adapter and
demand identities, and fixture tooling must not stale existing builds.
"""
import json
from pathlib import Path

import numpy as np
from interop_kit import sha256

HERE = Path(__file__).resolve().parent


def bus(native, gain):
    """The worker's pull path: frozen frame-family gain, then the shared 12-to-48 kHz FIR.

    Native-rate zero padding flushes the whole converter tail into the burst.
    """
    from ardop.audio import Convert, COEFFICIENTS
    tail = -(-(len(COEFFICIENTS)-1)//4)
    return Convert().up(np.pad(np.asarray(native, float)*gain, (0, tail)))


def files(*paths):
    return {str(p): sha256(p) for p in paths}


def read(path):
    return json.loads(Path(path).read_text())
