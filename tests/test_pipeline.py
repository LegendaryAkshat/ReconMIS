"""Exercise the installed interface with a small, independent October snapshot."""

import csv
import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from reconmis.ledger import HEADERS

ROOT = Path(__file__).resolve().parents[1]


def fixture(folder):
    folder.mkdir(exist_ok=True)
    (folder / "opening_balances.json").write_text(
        json.dumps(
            dict(
                as_of="2031-10-01",
                bank_statement_opening_balance=100,
                tally_bank_ledger_opening_balance=100,
            )
        )
    )
    inputs = {
        "sap": [
            [
                "30.09.2031",
                "01",
                "Sales",
                "A",
                "Maple Studios",
                "INV-101",
                "2000",
                "360",
                "2360",
                "30.10.2031",
            ],
            [
                "05.10.2031",
                "02",
                "Purchase",
                "V",
                "Sunrise Steel",
                "SS/111/31-32",
                "1000",
                "180",
                "1180",
                "05.11.2031",
            ],
        ],
        "tally": [
            [
                "1-Oct-31",
                "Receipt",
                "R1",
                "Maple Studios",
                "Inv 101 </script><script>alert(1)</script>",
                "2,320.00",
                "",
            ],
            ["2031-10-07", "Payment", "P1", "Sunrise Steel", "SS111", "", "1,179.00"],
        ],
        "bank": [
            [
                "02/10/2031",
                "02/10/2031",
                "NEFT CR-ABC-Maple Studios",
                "ABC",
                "",
                "2320",
                "2420",
                "B1",
            ],
            [
                "08/10/2031",
                "08/10/2031",
                "NEFT DR-DEF-Sunrise Steel",
                "DEF",
                "1179",
                "",
                "1241",
                "B2",
            ],
        ],
    }
    for table, rows in inputs.items():
        with (folder / (table + " export.csv")).open(
            "w", encoding="utf-8-sig", newline=""
        ) as f:
            writer = csv.writer(f)
            writer.writerow(HEADERS[table].split(","))
            writer.writerows(rows + [rows[0]])


class Pipeline(unittest.TestCase):
    def test_rerun_and_invalid_update(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "input folder"
            output = Path(temp) / "out"
            fixture(folder)
            command = [
                sys.executable,
                str(ROOT / "run"),
                "--input",
                str(folder),
                "--output",
                str(output),
            ]

            def run():
                return subprocess.run(command, capture_output=True, text=True, cwd=temp)

            def snapshot():
                return {
                    p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in output.iterdir()
                    if p.suffix in (".csv", ".json", ".html")
                }

            first = run()
            self.assertEqual(first.returncode, 0, first.stderr)
            state = snapshot()
            self.assertEqual(run().returncode, 0)
            self.assertEqual(state, snapshot())
            audit = [
                sys.executable,
                str(ROOT / "scripts/audit.py"),
                "--output",
                str(output),
            ]
            checked = subprocess.run(audit, capture_output=True, text=True)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            report = json.loads((output / "mis_summary.json").read_text())["2031-10"]
            self.assertEqual(report["revenue"], 0)
            self.assertEqual(report["expenses"], 1000)
            self.assertEqual(report["closing_bank_balance"], 1241)
            self.assertEqual(report["payables_outstanding"], 0)
            self.assertEqual(report["receivables_outstanding"], 0)
            self.assertNotIn(
                "<script>alert(1)",
                (output / "dashboard.html").read_text(encoding="utf8"),
            )
            with closing(sqlite3.connect(output / "reconmis.sqlite3")) as db:
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
                self.assertEqual(
                    db.execute("SELECT count(*) FROM raw").fetchone()[0], 6
                )
                self.assertEqual(
                    db.execute("SELECT count(*) FROM links").fetchone()[0], 4
                )
            with (folder / "bank export.csv").open("a", encoding="utf8") as f:
                f.write("02/10/2031,02/10/2031,Conflict,,250,,0,B1\n")
            bad = run()
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("Conflicting rows for B1", bad.stderr)
            self.assertEqual(state, snapshot())
            (output / "matches.csv").write_text("incomplete")
            corrupt = subprocess.run(audit, capture_output=True, text=True)
            self.assertNotEqual(corrupt.returncode, 0)
            self.assertIn("Checksum failed for matches.csv", corrupt.stderr)
