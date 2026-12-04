# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Test Kestrel/Kestrel controls with generated PCM."""
import paths
import interop_sessions as s

KINDS = {'control': ('a', 'b')}


def parse_args(argv=None):
    return s.checked(s.parser(__doc__, KINDS, ('a', 'b')), KINDS, argv)


def main():
    args = parse_args()
    s.start(args, [paths])
    return 0 if s.session_cases(args, 'control', s.KESTREL, s.KESTREL) else 1
