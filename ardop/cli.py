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
from interop_kit import CAPS
from ardop.contracts import KITS, BANDWIDTHS, SCENARIOS, SURFACES, matrix


def main(argv=None):
    for cap in CAPS:
        os.environ[cap] = "1"
    if os.getpriority(os.PRIO_PROCESS, 0) < 19:
        os.nice(19 - os.getpriority(os.PRIO_PROCESS, 0))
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
    s = sub.add_parser("setup")
    s.add_argument("kit", choices=KITS)
    f = sub.add_parser("fidelity")
    f.add_argument("kit", choices=KITS)
    f.add_argument("--out", type=Path, required=True)
    for name in ("pair", "matrix"):
        p = sub.add_parser(name)
        p.add_argument(
            "--kits",
            nargs="+",
            choices=KITS,
            required=name == "pair",
            default=None if name == "pair" else list(KITS),
            metavar="KIT",
            help="Select one or two kits for pair; matrix defaults to every kit.",
        )
        p.add_argument(
            "--bandwidths",
            type=int,
            nargs="+",
            choices=BANDWIDTHS,
            default=list(BANDWIDTHS),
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
            default="forced-both",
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
    r = sub.add_parser("results")
    r.add_argument("path", type=Path)
    t = sub.add_parser("selftest")
    t.add_argument("pytest_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.command == "setup":
            from ardop.build import build

            build(args.kit)
            print(
                "Build ready. Run fidelity checks before using this kit; execution requires a current matching receipt."
            )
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
        rows = matrix(
            args.kits,
            args.bandwidths,
            args.callers,
            args.scenarios,
            args.profile,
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
