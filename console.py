# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Run shared or kit commands through the installed hfinterop entry."""
import argparse
import os
from pathlib import Path
import sys


def main():
    parser = argparse.ArgumentParser(
        description="Run offline modem conformance kits. To run selftests without prepared implementations, select -k peer_free.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Commands by kit. Put command options after COMMAND:
  shared:    pair, tables, receipts, defaults, roundtrip, matrix-v02, selftest,
             sweep, throughput, report, channel-validate, channel-sound,
             channel-selftest, winlink, weak-signal, fuzz, emissions,
             audio-mer, voice, channel-access, contact-steps, multi-station,
             monitor, modem-report
  ardop:     setup, record, fidelity, pair, matrix, scenarios, contacts,
             contacts-table, contacts-diff, results, selftest
  mercury, freedata: setup, fidelity, preflight, capabilities, scenarios, pair, selftest
  ion, data2g: setup, preflight, capabilities, demand, flow, replay, tx, admit, campaign
  aether:    setup, preflight, capabilities, demand, flow, replay, tx, native, admit, campaign
  osprey, hobby, hfmodem-aether, hfmodem-ion: setup, preflight, capabilities, selftest
  vara-by-ear: tables, setup, selftest
  linuxale:  setup, run, tables, selftest
  shrike:    setup, fidelity, replay, compare, qualify, selftest
  hf:        setup, loopback, pair, compare, selftest
  signum:    setup, setup-hf, throughput-fixtures, pair, matrix, compare, selftest
  willt125:  setup, symbols, matrix, requirements, ber, selftest
  kestrel:   pair, control, setup, selftest
  opennms:   pair, control, host, setup, selftest
  speedbird: pair, control, host, setup, selftest
  xara:      pair, phy, session, control, ladder, setup, selftest
  xara-streisand: pair, setup, selftest
  xaranext: pair, keygen, setup, selftest
  verityrf: pair, control, setup, selftest

Examples:
  hfinterop pair --help
  hfinterop --kit opennms host --help
  hfinterop --kit xara selftest -q -k peer_free
Install selftest dependencies with: pip install 'hfinterop[test]'""",
    )
    parser.add_argument("--kit", choices=("shared", "ardop", "shrike", "mercury", "freedata", "ion", "data2g", "aether", "osprey", "hobby", "hfmodem-aether", "hfmodem-ion", "kestrel", "opennms", "speedbird", "xara", "xara-streisand", "xaranext", "verityrf", "vara-by-ear", "linuxale", "hf", "signum", "willt125"),
                        default="shared", help="Select a kit before COMMAND. Default: shared.")
    parser.add_argument("command", nargs="?", metavar="COMMAND")
    parser.add_argument("arguments", nargs=argparse.REMAINDER, metavar="ARG")
    args = parser.parse_args()
    if args.command is None:
        parser.print_help()
        return 2
    here = Path(__file__).resolve().parent
    script = (here if args.kit == "shared" else here / args.kit) / "cli.py"
    command = [sys.executable, str(script), args.command, *args.arguments]
    # A fresh interpreter gives each kit its original script-local imports,
    # argument parsing, nice/thread settings, exit status and signal behavior.
    if os.name != "nt":
        os.execv(sys.executable, command)
    # Windows execv spawns a detached process and exits at once.
    from . import portable
    return portable.call(command)
