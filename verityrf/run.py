# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Test two VerityRF stations with generated PCM."""
import paths
import interop_sessions as s
from interop_pair import xara
KINDS = {'control': ('a', 'b')}
def main():
    args = s.checked(s.parser(__doc__, KINDS, ('a', 'b')), KINDS)
    s.start(args, [paths])
    _, peer = xara('verityrf')
    return 0 if s.session_cases(args, 'control', peer, peer) else 1
