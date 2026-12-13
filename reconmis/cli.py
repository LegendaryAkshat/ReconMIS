"""Process a snapshot in a staging directory before publishing any files."""

import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .engine import Engine
from .ledger import load
from .mis import bridge, report
from .storage import persist

MATCHES = (
    "match_id,left_source,left_id,right_source,right_id,match_type,confidence,reason"
)
EXCEPTIONS = "source,record_id,exception_type,note"


def write_csv(path, header, rows):
    with path.open("w", encoding="utf8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=header.split(","), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def write_json(path, obj):
    path.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf8",
        newline="\n",
    )


def run(folder: Path, output: Path):
    started = perf_counter()
    books = load(folder)
    print(
        f"Loaded {len(books.sap)} SAP invoices, {len(books.tally)} vouchers, {len(books.bank)} bank lines.",
        flush=True,
    )
    result = Engine(books).run()
    summary = report(books, result)
    checks = bridge(books, result, summary)
    output.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=output) as temp:
        stage = Path(temp)
        write_csv(stage / "matches.csv", MATCHES, result.links)
        write_csv(stage / "exceptions.csv", EXCEPTIONS, result.exceptions)
        write_json(stage / "mis_summary.json", summary)
        write_json(stage / "bank_bridge.json", checks)
        persist(stage / "reconmis.sqlite3", books, result, summary)
        for p in sorted(stage.iterdir()):
            p.replace(output / p.name)
    for w in books.warnings:
        print(f"Warning: {w}", file=sys.stderr)
    print(
        f"{len(result.links)} links, {len(result.exceptions)} exceptions, {len(summary)} months."
    )
    for m, check in checks.items():
        print(
            f"{m}   Closing INR {check['bank']:,.2f}   Unexplained INR {check['unexplained']:,.2f}"
        )
    print(f"Saved {output} in {perf_counter() - started:.2f}s.")


def main():
    parser = argparse.ArgumentParser(
        prog="run",
        description="Reconcile a complete snapshot of SAP, Tally and bank records.",
    )
    parser.add_argument(
        "--input",
        type=Path,
        required=True,
        help="Folder containing the source files and opening balances",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Directory for generated reports and audit database",
    )
    args = parser.parse_args()
    try:
        run(args.input, args.output)
    except (OSError, ValueError, KeyError, csv.Error, sqlite3.Error) as exc:
        parser.exit(1, f"ReconMIS: {exc}\n")
