# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run SPEEDBIRD controls and host server comparisons with generated PCM.

A pass shows agreement for the tested case."""
import paths
import interop_sessions as s
from interop_pair import host_args, station

# The first numba compilation happens inside a STEP; allow it.
SPEEDBIRD = s.peer_station('SPEEDBIRD', 'speedbird', paths, env=paths.station_env, timeout=600)


def parse_args(argv=None):
    return host_args(__doc__, 'speedbird', argv)


def main():
    args = parse_args()
    partners = [station(label) for label in args.partners]
    s.start(args, [paths, *(kit for kit, _ in partners)])
    if args.kind == 'host':
        return 0 if s.host_cases(args, [SPEEDBIRD, *(peer for _, peer in partners)]) else 1
    return 0 if s.session_cases(args, 'control', SPEEDBIRD, SPEEDBIRD) else 1
