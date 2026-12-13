"""Process a snapshot in a staging directory before publishing any files."""

import argparse
import csv
import hashlib
import json
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .compiler import compile_rules
from .dashboard import render
from .engine import Engine
from .ledger import load
from .mis import bridge, report
from .rules import HEADER, execute, store_records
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


def publish(stage, output, compiled):
    """Publish only complete snapshots. Retain an old bonus export on a core-only run."""

    def digest(path):
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()

    manifest = {
        "plan": compiled[0] if compiled else None,
        "sha256": {p.name: digest(p) for p in sorted(stage.iterdir())},
    }
    write_json(stage / "manifest.json", manifest)
    old = output / "standard_records.csv"
    if not compiled and old.is_file() and (output / "reconmis.sqlite3").is_file():
        history = output / "history"
        history.mkdir(exist_ok=True)
        archive = history / f"standard_records-{digest(old)}.csv"
        old.replace(archive)
        print(f"Previous bonus export moved to {archive}.")
    # A reader can verify all hashes against the manifest, replaced last.
    for name in [*manifest["sha256"], "manifest.json"]:
        (stage / name).replace(output / name)


def run(folder: Path, output: Path, compiled=None):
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
        render(stage / "dashboard.html", books, result, summary, checks)
        persist(stage / "reconmis.sqlite3", books, result, summary)
        if compiled:
            version, plan = compiled
            rows = list(execute(books, result, plan))
            write_csv(stage / "standard_records.csv", HEADER, (row for row, _ in rows))
            store_records(stage / "reconmis.sqlite3", version, plan, rows)
            print(f"Standardized {len(rows)} records under plan {version[:12]}.")
        publish(stage, output, compiled)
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
    parser.add_argument(
        "--rules", type=Path, help="English policy to compile and apply"
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Disable the model and use the limited local grammar",
    )
    parser.add_argument(
        "--compile-only",
        action="store_true",
        help="Save a rule plan for review and stop",
    )
    parser.add_argument(
        "--plan", type=Path, help="Use a reviewed plan matching --rules"
    )
    args = parser.parse_args()
    if (args.compile_only or args.plan) and not args.rules:
        parser.error("--compile-only and --plan require --rules")
    try:
        compiled = (
            compile_rules(args.rules, args.output, args.offline, args.plan)
            if args.rules
            else None
        )
        if not args.compile_only:
            run(args.input, args.output, compiled)
    except (OSError, ValueError, KeyError, csv.Error, sqlite3.Error) as exc:
        parser.exit(1, f"ReconMIS: {exc}\n")
