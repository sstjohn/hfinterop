#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run offline compatibility tests.

Commands: pair, tables, receipts, roundtrip, matrix-v02, sweep, throughput, report,
channel-validate, channel-sound, channel-selftest, winlink, weak-signal, fuzz, emissions,
audio-mer, voice, channel-access, contact-steps, multi-station, monitor,
modem-report, defaults, selftest.
Use selftest -k peer_free to check the harness without prepared implementations."""
from pathlib import Path

from interop_kit import command_line

if __name__ == '__main__':
    raise SystemExit(command_line(__doc__, Path(__file__).resolve().parent, ('pair', 'tables')))
