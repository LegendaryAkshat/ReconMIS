"""Optional external regression check. The application never imports this module."""

import argparse
import csv
import json
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def score(label, expected, actual):
    hits = len(expected & actual)
    f1 = 2 * hits / (len(expected) + len(actual)) if expected or actual else 1
    print(
        f"{label}: {hits}/{len(expected)} correct, {len(actual - expected)} extra, F1 {f1:.5f}"
    )
    if expected != actual:
        print(
            "Missing",
            sorted(expected - actual)[:10],
            "Extra",
            sorted(actual - expected)[:10],
        )
    return expected == actual


def evaluate(key, output, bonus=None):
    gold = json.loads((key / "mis_summary.json").read_text(encoding="utf-8-sig"))
    actual = json.loads((output / "mis_summary.json").read_text(encoding="utf8"))
    if not (output / "reconmis.sqlite3").exists():
        raise ValueError("Missing audit database")
    with closing(sqlite3.connect(output / "reconmis.sqlite3")) as db:
        dates = {
            (src, k): d[:7]
            for src, table, col in [
                ("sap", "invoices", "posted"),
                ("tally", "vouchers", "day"),
                ("bank", "bank_lines", "day"),
            ]
            for k, d in db.execute(f"SELECT id,{col} FROM {table}")
        }

    def links(directory, filter_month):
        result = set()
        for row in rows(directory / "matches.csv"):
            pair = tuple(
                sorted(
                    (row[f"{side}_source"], row[f"{side}_id"])
                    for side in ("left", "right")
                )
            )
            if not filter_month or any(
                k[0] != "sap" and dates[k] in gold for k in pair
            ):
                if pair in result:
                    raise ValueError(f"Repeated pair {pair}")
                result.add(pair)
        return result

    def issues(directory, filter_month):
        return {
            (r["source"], r["record_id"], r["exception_type"])
            for r in rows(directory / "exceptions.csv")
            if not filter_month or dates[r["source"], r["record_id"]] in gold
        }

    passed = score("Links", links(key, False), links(output, True))
    passed &= score("Exceptions", issues(key, False), issues(output, True))
    for month, values in gold.items():
        same = actual.get(month) == values
        print(f"MIS {month}: {'exact' if same else 'DIFFERENT'}")
        passed &= same
        for field, value in values.items():
            if actual.get(month, {}).get(field) != value:
                print(
                    field, "expected", value, "actual", actual.get(month, {}).get(field)
                )
    if bonus:

        def records(path):
            data = rows(path)
            index = {(r["source"], r["source_id"]): r for r in data}
            if len(index) != len(data):
                raise ValueError("Duplicate standard record")
            return index

        expected = records(bonus)
        emitted = records(output / "standard_records.csv")
        actual = {k: r for k, r in emitted.items() if dates[k] in gold}
        diffs = Counter(
            field
            for key, r in expected.items()
            for field in r
            if r[field] != actual.get(key, {}).get(field)
        )
        complete = sum(row == actual.get(k) for k, row in expected.items())
        print(
            f"Standard records: {complete}/{len(expected)} exact. Field errors {dict(diffs)}"
        )
        passed &= actual == expected and set(emitted) == set(dates)
    return passed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bonus", type=Path)
    args = parser.parse_args()
    raise SystemExit(0 if evaluate(args.key, args.output, args.bonus) else 1)
