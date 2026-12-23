# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Opt-in frozen setting gains, bound to fresh maximum-payload fixtures."""
import json
import os
from pathlib import Path

from interop_kit import sha256
from throughput_admission import LEVEL_POLICY, setting_level_errors


def selected(record, kit):
    path = os.environ.get('HFINTEROP_ARDOP_PEP_FIXTURES')
    if not path:
        return None
    path = Path(path).resolve()
    value = json.loads(path.read_text())
    if value['kit'] != kit or value['binding'] != record['binding']:
        raise ValueError('setting gain source/kit differs')
    modes = value['inventories'][str(value['setting_hz'])]
    if (value['missing_modes'] or value['level_errors'] or
            any(f['adapter_equal'] is not True for f in value['fixtures']) or
            setting_level_errors(value['calibration'], modes, value['fixtures'], value['setting_hz'])):
        raise ValueError('setting gain fixtures are incomplete or stale')
    return value['calibration'] | dict(fixture_receipt=dict(path=str(path), sha256=sha256(path)))


def is_pep(levels):
    return levels is not None and levels.get('policy') == LEVEL_POLICY
