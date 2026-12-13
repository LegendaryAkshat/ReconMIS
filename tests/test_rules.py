import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reconmis.compiler import compile_rules
from reconmis.engine import Engine
from reconmis.rules import execute, validate
from test_engine import books, sale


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
        response = json.dumps(
            {"choices": [{"message": {"content": json.dumps(plan())}}]}
        ).encode()
        http.side_effect = lambda *a, **kw: io.BytesIO(response)
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            path = d / "policy.md"
            path.write_text("Classify all sales as Trading")
            first = compile_rules(path, d)
            reviewed = next((d / "plans").glob("*.json"))
            self.assertEqual(first, compile_rules(path, d))
            self.assertEqual(http.call_count, 1)
            path.write_text("Classify all sales as Trading and mark month end")
            with self.assertRaisesRegex(ValueError, "does not match"):
                compile_rules(path, d, reviewed=reviewed)
            self.assertNotEqual(first, compile_rules(path, d))
            self.assertEqual(http.call_count, 2)
            self.assertNotIn("unused-test-key", reviewed.read_text())
