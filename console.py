# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Installed entry point for the unchanged check.sh command implementations."""
import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(
        description="Ongoing compatibility tests between open VARA implementations. Selftests can run peer-free.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Commands (options after COMMAND are passed unchanged to the kit):
  shared:    pair, tables, selftest
  vara-by-ear: tables, setup, selftest
  kestrel:   pair, control, setup, selftest
  opennms:   pair, session, control, host, setup, selftest
  speedbird: pair, session, control, host, setup, selftest
  xara:      pair, phy, session, control, ladder, setup, selftest
  xara-streisand: pair, setup, selftest

Examples:
  hfinterop pair --help
  hfinterop --kit opennms session --help
  hfinterop --kit xara selftest -q -k peer_free
Selftests require: pip install 'hfinterop[test]'""",
    )
    parser.add_argument("--kit", choices=("shared", "kestrel", "opennms", "speedbird", "xara", "xara-streisand", "vara-by-ear"),
                        default="shared", help="kit to invoke (default: shared); put before COMMAND")
    parser.add_argument("command", nargs="?", metavar="COMMAND")
    parser.add_argument("arguments", nargs=argparse.REMAINDER, metavar="ARG")
    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        return 2
    here = Path(__file__).resolve().parent
    script = (here if args.kit == "shared" else here / args.kit) / "cli.py"
    # A fresh interpreter gives each kit its original script-local imports,
    # argument parsing, nice/thread settings, exit status and signal behavior.
    os.execv(sys.executable, [sys.executable, str(script), args.command, *args.arguments])
