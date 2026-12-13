import unittest
from datetime import timedelta

from test_engine import books, credit, receipt, sale

from reconmis.engine import Engine
from reconmis.mis import bridge, report


class Statements(unittest.TestCase):
    def test_unbooked_at_cutoff_and_full_gross(self):
        v = receipt("a", 49000, "part payment")
        w = receipt("b", 49000, "part payment")
        w.day += timedelta(days=2)
        b = credit("bank", 98000)
        b.balance = 98000
        data = books([sale("123", 100000)], [v, w], [b])
        r = Engine(data).run()
        summary = report(data, r)
        self.assertEqual(summary["2032-10"]["receivables_outstanding"], 1000)
        self.assertEqual(summary["2032-11"]["receivables_outstanding"], 0)
        self.assertEqual(summary["2032-11"]["closing_bank_balance"], 980)
        self.assertEqual(bridge(data, r, summary)["2032-11"]["unexplained"], 0)

    def test_earlier_bank_date(self):
        v = receipt("v", 98000)
        v.day += timedelta(days=1)
        b = credit("b", 98000)
        b.balance = 98000
        data = books([sale("1", 100000)], [v], [b])
        result = Engine(data).run()
        summary = report(data, result)
        self.assertEqual(summary["2032-10"]["unreconciled_count"], 1)
        self.assertEqual(summary["2032-10"]["unreconciled_amount"], 980)
        self.assertEqual(summary["2032-11"]["unreconciled_count"], 0)
        self.assertEqual(
            bridge(data, result, summary)["2032-10"]["adjustments"][0]["amount"], 980
        )
