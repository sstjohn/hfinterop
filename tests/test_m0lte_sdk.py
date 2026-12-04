# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
import json
from pathlib import Path

from ardop import build


def test_platform_sdk_pins():
    assert build.managed_target('darwin') == ('11.0.100', 'net11.0')
    assert build.managed_target('linux') == ('10.0.107', 'net10.0')


def test_macos_declared():
    caps = json.loads((Path(build.HERE) / 'capabilities.json').read_text())
    assert 'darwin-arm64' in caps['kits']['m0lte']['targets']
