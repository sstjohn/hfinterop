# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Compile the bridge limit from the pinned native payload catalog."""
import re
from pathlib import Path


def payload_limit(source):
    root = Path(source)/'src/common'
    tables = re.findall(r'\bFrameSize\[256\]\s*=\s*\{([^}]+)\}', (root/'ARDOPC.c').read_text())
    if len(tables) != 1:
        raise ValueError('native FrameSize declaration differs')
    sizes = [int(v.strip(), 0) for v in re.sub(r'//[^\n]*', '', tables[0]).split(',') if v.strip()]
    buffers = re.findall(r'unsigned char data\[(\d+)\];', (root/'txframe.c').read_text())
    if len(sizes) != 256 or len(buffers) != 1 or not 0 < max(sizes) <= int(buffers[0]):
        raise ValueError('native TXFRAME payload bound differs')
    return max(sizes)
