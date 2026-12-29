#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Saul St John (W9SSJ)
"""Prepare and exercise ARDOP kits through the clean PCM bench."""

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from interop_kit import CAPS, lower_priority
from ardop.contracts import (ARDOP2_KITS, KITS, BANDWIDTHS, SCENARIOS, SURFACES, matrix, PREPARED, BURST_KITS, BURST_WIDTHS,
                             BURST_CALLS, burst_matrix)


def main(argv=None):
    for cap in CAPS:
        os.environ[cap] = "1"
    lower_priority()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "selftest":
        import pytest

        return pytest.main(
            [
                "--noconftest",
                "-p",
                "no:cacheprovider",
                str(Path(__file__).with_name("checks.py")),
                *argv[1:],
            ]
        )
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("setup", help="Fetch, verify and build one kit.")
    s.add_argument("kit", choices=PREPARED)
    s.add_argument("--from", dest="sources", type=Path, nargs="+", default=(), metavar="PATH",
                   help="ARDOP 2 kits: a copy you downloaded, as an archive, folder or files.")
    h = sub.add_parser("record", help="Print the hashes of a downloaded ARDOP 2 build, for pinning.")
    h.add_argument("kit", choices=ARDOP2_KITS)
    h.add_argument("path", type=Path)
    f = sub.add_parser("fidelity", help="Compare a built kit with its native reference.")
    f.add_argument("kit", choices=PREPARED)
    f.add_argument("--out", type=Path, required=True)
    for name in ("pair", "matrix"):
        p = sub.add_parser(name, help="Run one kit pair on the clean cable." if name == "pair" else "Run every selected kit pair on the clean cable.")
        p.add_argument(
            "--kits",
            nargs="+",
            choices=PREPARED,
            required=name == "pair",
            default=None,
            metavar="KIT",
            help="Select one or two kits for pair; matrix defaults to every kit.",
        )
        p.add_argument("--protocol", choices=("ardop1", "ardop-burst"), default="ardop1",
                       help="ardop-burst runs the Burst kits and requires a Burst stream. Default: ardop1.")
        p.add_argument("--calls", nargs="+", choices=BURST_CALLS, default=None,
                       help="ardop-burst: connect as ARDOP and upgrade, or open with a Burst call. Default: both, or ARQCALL with --profile negotiation.")
        p.add_argument(
            "--bandwidths",
            type=int,
            nargs="+",
            choices=sorted({*BANDWIDTHS, *BURST_WIDTHS}),
            default=None,
        )
        p.add_argument("--callers", nargs="+", choices=("A", "B"), default=["A", "B"])
        p.add_argument(
            "--scenarios",
            nargs="+",
            choices=SCENARIOS,
            default=["baseline-bidi"],
            help="Select traffic cases; default: baseline-bidi.",
        )
        p.add_argument(
            "--profile",
            choices=("forced-both", "max-both", "negotiation"),
            default=None,
            help="Select forced matching widths, maximum widths, or all negotiation policies.",
        )
        p.add_argument(
            "--surface",
            choices=SURFACES,
            default="native-host-parser",
            help="Select the tested interface; only native-host-parser is currently supported.",
        )
        p.add_argument("--out", type=Path)
        p.add_argument(
            "--list",
            action="store_true",
            help="Write the expanded cells without launching workers.",
        )
    c = sub.add_parser("scenarios", help="Run a Burst scenario plan over the simulated channel and print a pass/fail table.")
    c.add_argument("plan", type=Path)
    c.add_argument("--out", type=Path, required=True)
    c.add_argument("--only", nargs="+", default=(), metavar="CASE", help="Run only the named cases, or CASE:A / CASE:B for one caller.")
    c.add_argument("--list", action="store_true", help="Print the sessions without starting stations.")
    k = sub.add_parser("contacts", help="Run a Burst contact matrix plan in shards.")
    k.add_argument("plan", type=Path)
    k.add_argument("--out", type=Path, required=True)
    k.add_argument("--set", choices=("short", "seeds", "releases", "extra", "full", "optional"), default="short",
                   help="Shards to run or list: the short set, more seeds of chosen contacts, the short cells and scenarios for the [releases] kits, the extra cells, everything but the [optional] self-pairs, or those. Default: short.")
    k.add_argument("--shard", help="Run this one shard here, in order.")
    k.add_argument("--jobs", type=int, default=4, help="Shards at once. Default: 4.")
    k.add_argument("--list", action="store_true", help="Print the shards and size estimates without starting stations.")
    m = sub.add_parser("contacts-table", help="Merge contact shards into one table with each cross result beside both self-pairs.")
    m.add_argument("out", type=Path)
    d = sub.add_parser("contacts-diff", help="Set each entry of two contacts or scenarios result directories beside the other's and list what differs.")
    d.add_argument("runs", type=Path, nargs=2, metavar="OUT")
    d.add_argument("--as", dest="kits", action="append", default=[], metavar="KIT=KIT",
                   help="Match a kit of the first run with a kit of the second, such as ardop2-tnc=ardop2-tnc-alpha2. Repeatable.")
    d.add_argument("--json", action="store_true", help="Print the diff as JSON.")
    r = sub.add_parser("results", help="Summarize a result.json.")
    r.add_argument("path", type=Path)
    t = sub.add_parser("selftest", help="Run the ARDOP checks with pytest.")
    t.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.command == "setup":
            from ardop.build import build

            build(args.kit, args.sources)
            print(
                "Build ready. Run fidelity checks before using this kit; execution requires a current matching receipt."
            )
            return 0
        if args.command == "record":
            from ardop.retrieve import record

            print(json.dumps(record(args.path), indent=2))
            return 0
        if args.command == "fidelity":
            from ardop.fidelity import main as fidelity

            checks = fidelity(args.kit, args.out)
            failed = [
                name for name, check in checks.items() if not check.get("pass_check")
            ]
            if failed:
                print(
                    f"fidelity failed for {args.kit}: {', '.join(failed)}; see {args.out / 'assessment.json'}"
                )
            else:
                print(
                    f"fidelity passed for {args.kit}; see {args.out / 'fidelity.json'}"
                )
            return int(bool(failed))
        if args.command == "scenarios":
            from ardop.scenarios import chosen, run, sessions
            import tomllib

            if args.list:
                for row in sessions(tomllib.loads(args.plan.read_text())):
                    if chosen(row, args.only):
                        print(f"{row['case']['name']:<34} {row['a']}+{row['b']} caller {row['caller']}")
                return 0
            table = run(args.plan, args.out, args.only)
            print(f"{sum(e['outcome'] == 'pass' for e in table)} of {len(table)} sessions passed; see {args.out / 'table.json'}")
            return int(any(e["outcome"] != "pass" for e in table))
        if args.command == "contacts":
            import tomllib
            from ardop import contacts

            if args.shard:
                table = contacts.run_shard(args.plan, args.out, args.shard)
                return int(any(e["outcome"] in ("error", "violation") for e in table))
            found = contacts.shards(tomllib.loads(args.plan.read_text()), args.plan.parent)
            names = [n for n in found if n.startswith(args.set + "-")]
            if args.list:
                for name in names:
                    print(f"{name}: {len(found[name])} items, {sum(i['seconds'] for i in found[name]) / 3600:.1f} h")
                print(json.dumps(contacts.size(found, args.set, args.jobs), indent=1))
                return 0
            return int(not contacts.launch(args.plan.resolve(), args.out.resolve(), names, args.jobs))
        if args.command == "contacts-table":
            from ardop import contacts

            merged = contacts.merge(args.out)
            (args.out / "merged.json").write_text(json.dumps(merged, indent=2) + "\n")
            print(contacts.table(merged))
            return 0
        if args.command == "contacts-diff":
            from ardop import contacts

            if bad := [k for k in args.kits if k.count("=") != 1]: raise ValueError(f"--as takes KIT=KIT, not {' '.join(bad)}")
            found = contacts.diff(*args.runs, [k.split("=") for k in args.kits])
            print(json.dumps(found, indent=2) if args.json else contacts.diff_table(found))
            return int(bool(found["rows"] or any(found["only"])))
        if args.command == "results":
            from ardop.results import read

            print(json.dumps(read(args.path), indent=2))
            return 0
        if args.command == "selftest":
            import pytest

            return pytest.main(
                [
                    "--noconftest",
                    "-p",
                    "no:cacheprovider",
                    str(Path(__file__).with_name("checks.py")),
                    *args.pytest_args,
                ]
            )
        if args.protocol == "ardop-burst":
            args.kits = args.kits or list(BURST_KITS)
            profile = {None: "matched", "max-both": "matched"}.get(args.profile, args.profile)
            calls = args.calls or (["ARQCALL"] if profile == "negotiation" else list(BURST_CALLS))
            rows = burst_matrix(args.kits, args.bandwidths or BURST_WIDTHS, args.callers, calls,
                                args.scenarios, profile, args.surface)
        else:
            if args.calls: raise ValueError("--calls applies to --protocol ardop-burst")
            args.kits = args.kits or list(KITS)
            rows = matrix(
                args.kits,
                args.bandwidths or list(BANDWIDTHS),
                args.callers,
                args.scenarios,
                args.profile or "forced-both",
                args.surface,
            )
        if args.command == "pair" and len(args.kits) > 2:
            raise ValueError(
                "pair requires --kits KIT [KIT]; use matrix for more than two kits"
            )
        if args.command == "pair" and len(args.kits) == 2:
            rows = [r for r in rows if r["a"] != r["b"]]
        if args.list:
            blob = (
                json.dumps(
                    dict(
                        schema="hfinterop.ardop-matrix/1", cells=rows, count=len(rows)
                    ),
                    indent=2,
                )
                + "\n"
            )
            if args.out:
                with args.out.open("x") as out:
                    out.write(blob)
            else:
                print(blob, end="")
            return 0
        if not args.out:
            raise ValueError("execution requires a fresh operator --out directory")
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "cells.json").write_text(json.dumps(rows, indent=2) + "\n")
        from ardop.pair import run_cell
        from ardop.results import summarize, result

        results = [
            dict(
                result(row["id"], "not-run", reason="selected cell has not executed"),
                cell=row,
            )
            for row in rows
        ]

        def save():
            report = dict(
                schema="hfinterop.ardop-matrix-result/1",
                results=results,
                summary=summarize(results),
            )
            temp = args.out / "result.tmp"
            temp.write_text(json.dumps(report, indent=2) + "\n")
            temp.replace(args.out / "result.json")
            return report

        save()
        for index, row in enumerate(rows):
            results[index] = run_cell(row, args.out / f"{index:04d}-{row['id'][:12]}")
            report = save()
            if results[index].get("cancelled"):
                return 130
        print(json.dumps(report["summary"], indent=2))
        return int(not report["summary"]["successful"])
    except (RuntimeError, ValueError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
