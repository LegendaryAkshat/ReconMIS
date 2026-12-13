import io
import json
import os
import tempfile
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch

from test_engine import books, sale

from reconmis.compiler import (
    compile_condition,
    compile_rules,
    local_conditions,
    offline,
)
from reconmis.engine import Engine
from reconmis.rules import execute, validate


def plan():
    return dict(
        sap_amount="net",
        customer="AR/{number}",
        vendor="{raw}",
        separator="|",
        categories=[dict(label="Trading", when=[["activity", "=", "sale"]])],
        flags=[
            dict(
                label="signoff",
                when=[["amount", ">=", 1000], ["category", "=", "Trading"]],
            ),
            dict(label="close", when=[["month_end", "=", True]]),
        ],
        issues=[],
    )


class Policies(unittest.TestCase):
    def test_calendar_phrases_and_leap_year(self):
        p = plan()
        p["flags"] = [
            dict(
                label="close",
                when=[compile_condition("txn_date", "contains", "last day of month")],
            )
        ]
        self.assertEqual(p["flags"][0]["when"], [["month_end", "=", True]])
        for day, expected in (
            ("2027-02-28", "close"),
            ("2028-02-28", ""),
            ("2028-02-29", "close"),
            ("2026-09-30", "close"),
            ("2026-10-30", ""),
            ("2026-10-31", "close"),
        ):
            with self.subTest(day=day):
                invoice = replace(sale("1", 250000), day=date.fromisoformat(day))
                data = books([invoice], [], [])
                row, _ = next(execute(data, Engine(data).run(), validate(p)))
                self.assertEqual(row["flags"], expected)
        p["flags"][0]["when"] = [["txn_date", "contains", "final business day"]]
        with self.assertRaisesRegex(ValueError, "calendar condition"):
            validate(p)

    def test_compound_thresholds_and_units(self):
        self.assertEqual(
            local_conditions(
                "on a bank debit when amount is greater than or equal to 1.25 lakh"
            ),
            [
                ["amount", ">=", 125000],
                ["source", "=", "bank"],
                ["direction", "=", "out"],
            ],
        )
        self.assertEqual(
            local_conditions("for tally debits if the amount is under 2 crores"),
            [
                ["amount", "<", 20000000],
                ["source", "=", "tally"],
                ["direction", "=", "in"],
            ],
        )
        self.assertEqual(
            local_conditions("for weekend cheque payments"),
            [["cheque", "=", True], ["direction", "=", "out"], ["weekend", "=", True]],
        )
        self.assertFalse(local_conditions("if amount is above 50 or on a weekend"))
        self.assertFalse(local_conditions("if amount is at least 10 and below 20"))

    def test_local_policy_edit(self):
        text = """1. One record each. Use the posting or transaction date.
2. Direction. Use cash direction.
3. Amount. Use the net amount.
4. Party. Use the master.
5. Category. Sales invoices are "Project billings".
6. Reference. Customer invoices: AR# followed by the number.
Vendor bills: prefix-number. Separate them with "|".
7. Flags.
- "review" when the amount is at least 1,000.
"""
        data = books([sale("82", 100000)], [], [])
        result = Engine(data).run()
        policy = validate(offline(text))
        row, _ = next(execute(data, result, policy))
        self.assertEqual(
            (row["category"], row["reference"], row["flags"]),
            ("Project billings", "AR#82", "review"),
        )
        changed = validate(offline(text.replace("1,000", "1,100")))
        self.assertFalse(next(execute(data, result, changed))[0]["flags"])

    def test_declared_threshold_and_templates(self):
        data = books([sale("812", 100000)], [], [])
        r = Engine(data).run()
        p = plan()
        row, trace = next(execute(data, r, validate(p)))
        self.assertEqual(row["reference"], "AR/812")
        self.assertEqual(row["flags"], "close;signoff")
        self.assertEqual(trace["flags"], [0, 1])
        p["flags"][0]["when"][0][2] = 1000.01
        self.assertEqual(next(execute(data, r, p))[0]["flags"], "close")

    def test_review_conflicts(self):
        p = plan()
        p["categories"].append(dict(label="Other", when=[["activity", "=", "sale"]]))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            validate(p)
        for bad in (
            {"issues": ["unclear rate"]},
            {"customer": "{raw.__class__}"},
            {"flags": [{"label": "x", "when": [["invalid", "=", True]]}]},
        ):
            with self.assertRaises(ValueError):
                validate(plan() | bad)

    @patch.dict(os.environ, {"OPENAI_API_KEY": "unused-test-key"})
    @patch("urllib.request.urlopen")
    def test_single_compile_and_invalidation(self, http):
        transport = plan()
        for rule in transport["categories"] + transport["flags"]:
            rule["when"] = [
                dict(field=f, operator=op, value=value) for f, op, value in rule["when"]
            ]
        transport["flags"][1]["when"] = [
            dict(
                field="txn_date",
                operator="contains",
                value="last calendar day of the month",
            )
        ]
        response = json.dumps(
            {"choices": [{"message": {"content": json.dumps(transport)}}]}
        ).encode()
        http.side_effect = lambda *a, **kw: io.BytesIO(response)
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            path = d / "policy.md"
            path.write_text("Classify all sales as Trading")
            first = compile_rules(path, d)
            self.assertEqual(first[1], plan())
            request = json.loads(http.call_args.args[0].data)
            self.assertTrue(request["response_format"]["json_schema"]["strict"])
            reviewed = next((d / "plans").glob("*.json"))
            self.assertEqual(first, compile_rules(path, d))
            self.assertEqual(http.call_count, 1)
            path.write_text("Classify all sales as Trading and mark month end")
            with self.assertRaisesRegex(ValueError, "does not match"):
                compile_rules(path, d, reviewed=reviewed)
            self.assertNotEqual(first, compile_rules(path, d))
            self.assertEqual(http.call_count, 2)
            self.assertNotIn("unused-test-key", reviewed.read_text())
