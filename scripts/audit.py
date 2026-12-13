"""Independent post-run checks on published exports. No input data or key required."""

import argparse
import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

# Sum each side independently. Joining the two ledgers before aggregation
# would multiply the money for batched deposits and journal entries.
CHECKS = {
    "Broken foreign keys": "SELECT * FROM pragma_foreign_key_check",
    "Unexplained bank lines": """
        SELECT b.id FROM bank_lines b
        WHERE NOT EXISTS (SELECT 1 FROM links WHERE right_source='bank' AND right_id=b.id)
          AND NOT EXISTS (SELECT 1 FROM exceptions WHERE source='bank' AND record_id=b.id)""",
    "Unexplained vouchers": """
        SELECT v.id FROM vouchers v
        WHERE NOT EXISTS (SELECT 1 FROM links WHERE left_source='tally' AND left_id=v.id)
          AND NOT EXISTS (SELECT 1 FROM exceptions WHERE source='tally' AND record_id=v.id)""",
    "Invoice overallocation": """
        SELECT i.id FROM invoices i JOIN links l ON l.left_source='sap' AND l.left_id=i.id
        GROUP BY i.id HAVING SUM(l.allocated)>i.expected OR MIN(l.allocated)<=0""",
    "Unflagged voucher allocation difference": """
        SELECT v.id FROM vouchers v JOIN links l ON l.right_source='tally' AND l.right_id=v.id
        WHERE NOT EXISTS (SELECT 1 FROM exceptions e WHERE e.source='tally' AND e.record_id=v.id)
        GROUP BY v.id HAVING SUM(l.allocated)<>ABS(v.cash)""",
    "Unflagged difference within settlement": """
        WITH pairs AS (SELECT match_id,left_id,right_id FROM links WHERE left_source='tally'),
        booked AS (
            SELECT match_id,SUM(cash) amount FROM
            (SELECT DISTINCT match_id,left_id,cash FROM pairs JOIN vouchers ON id=left_id)
            GROUP BY match_id),
        cleared AS (
            SELECT match_id,SUM(cash) amount FROM
            (SELECT DISTINCT match_id,right_id,cash FROM pairs JOIN bank_lines ON id=right_id)
            GROUP BY match_id)
        SELECT match_id FROM booked JOIN cleared USING(match_id)
        WHERE booked.amount<>cleared.amount AND NOT EXISTS (
            SELECT 1 FROM pairs p JOIN exceptions e ON e.source='tally' AND e.record_id=p.left_id
            WHERE p.match_id=booked.match_id)""",
}


def audit(output):
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    required = {
        "matches.csv",
        "exceptions.csv",
        "mis_summary.json",
        "reconmis.sqlite3",
        "bank_bridge.json",
        "dashboard.html",
    }
    if manifest["plan"]:
        required.add("standard_records.csv")
    if set(manifest["sha256"]) != required:
        raise ValueError("Unexpected export manifest")
    for name, digest in manifest["sha256"].items():
        with (output / name).open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise ValueError(f"Checksum failed for {name}")
    print(f"Verified {len(required)} file hashes.")
    with closing(
        sqlite3.connect(
            (output / "reconmis.sqlite3").resolve().as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError("SQLite integrity check failed")
        for name, query in CHECKS.items():
            failures = db.execute(query).fetchmany(5)
            if failures:
                raise ValueError(f"{name} (examples) {failures}")
        print("Verified database integrity, cash coverage and allocation controls.")
        for table in ["matches", "exceptions"] + (
            ["standard_records"] if manifest["plan"] else []
        ):
            source = "links" if table == "matches" else table
            with (output / (table + ".csv")).open(encoding="utf-8", newline="") as f:
                count = sum(1 for _ in csv.DictReader(f))
            if count != db.execute(f"SELECT count(*) FROM {source}").fetchone()[0]:
                raise ValueError(f"Row count differs for {table}")
            if (
                table == "standard_records"
                and count != db.execute("SELECT count(*) FROM raw").fetchone()[0]
            ):
                raise ValueError("Incomplete standard records")
        summaries = json.loads(
            (output / "mis_summary.json").read_text(encoding="utf-8"),
            parse_float=Decimal,
        )
        checks = json.loads(
            (output / "bank_bridge.json").read_text(encoding="utf-8"),
            parse_float=Decimal,
        )
        previous = db.execute("SELECT bank FROM opening").fetchone()[0]
        for month, report in summaries.items():
            sales, purchases = db.execute(
                """
                SELECT COALESCE(SUM(net) FILTER (WHERE kind='Sales'),0),
                       COALESCE(SUM(net) FILTER (WHERE kind='Purchase'),0)
                FROM invoices WHERE substr(posted,1,7)=? AND posted >= (SELECT as_of FROM opening)""",
                (month,),
            ).fetchone()
            flow = db.execute(
                "SELECT COALESCE(SUM(cash),0) FROM bank_lines WHERE substr(day,1,7)=?",
                (month,),
            ).fetchone()[0]
            for field, amount in {
                "revenue": sales,
                "expenses": purchases,
                "net_cash_flow": flow,
                "closing_bank_balance": previous + flow,
            }.items():
                if report[field] * 100 != amount:
                    raise ValueError(f"{month} {field} differs from ledger")
            previous += flow
            check = checks[month]
            if (
                check["unexplained"]
                or check["book"] + sum(a["amount"] for a in check["adjustments"])
                != check["bank"]
                or check["bank"] * 100 != previous
            ):
                raise ValueError(f"Unexplained cash residual in {month}")
            print(f"{month} passed accrual, cash flow and book-to-bank controls.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    try:
        audit(parser.parse_args().output)
    except (OSError, KeyError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"Audit failed. {exc}\n")
