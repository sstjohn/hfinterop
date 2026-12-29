# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run opennmsmodem controls and host server comparisons with generated PCM.

A pass shows agreement for the tested case."""
import paths
import interop_sessions as s
from interop_pair import host_args, station

OPENNMS = s.peer_station('opennmsmodem', 'opennms', paths)


def parse_args(argv=None):
    return host_args(__doc__, 'opennms', argv)


def main():
    args = parse_args()
    partners = [station(label) for label in args.partners]
    s.start(args, [paths, *(kit for kit, _ in partners)])
    if args.kind == 'host':
        return 0 if s.host_cases(args, [OPENNMS, *(peer for _, peer in partners)]) else 1
    return 0 if s.session_cases(args, 'control', OPENNMS, OPENNMS) else 1
