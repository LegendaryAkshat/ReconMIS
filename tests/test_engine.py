import unittest
from datetime import date, timedelta

from reconmis.engine import Engine
from reconmis.ledger import Books, Invoice, Movement
from reconmis.settlement import expected, subsets

D = date(2032, 10, 31)


def sale(k, net, party="C", name="Acorn"):
    return Invoice(k, D, "Sales", party, name, "INV-" + k, net, 0, net, D)


def receipt(k, cash, text="", ledger="Acorn"):
    return Movement(k, D, "Receipt", ledger, text, cash)


def credit(k, cash, name="Acorn"):
    return Movement(k, D, "Bank", "", name, cash)


def books(invoices, vouchers, bank):
    return Books(
        D, 0, 0, *({r.id: r for r in rows} for rows in (invoices, vouchers, bank))
    )


class Reconciliation(unittest.TestCase):
    def test_ambiguous_batches_do_not_consume_records(self):
        data = books(
            [sale("1", 100000)],
            [receipt(str(k), n) for k, n in enumerate([11000, 49000, 20000, 40000])],
            [credit("b", 60000)],
        )
        result = Engine(data).run()
        self.assertEqual(len(result.exceptions), 5)
        self.assertTrue(
            all(e["exception_type"] == "needs_review" for e in result.exceptions)
        )
        self.assertFalse(result.links)

    def test_half_even(self):
        self.assertEqual(expected(sale("1", 12500), 200), 12300)
        self.assertEqual(expected(sale("2", 17500), 200), 17100)

    def test_subset_search_is_bounded(self):
        with self.assertRaises(OverflowError):
            list(subsets([(str(n), n) for n in range(1, 25)], 27, budget=2))

    def test_party_collision_and_batch(self):
        data = books(
            [sale("1", 100000), sale("2", 200000), sale("3", 300000, "B", "Birch")],
            [
                receipt("a", 98000),
                receipt("b", 196000),
                receipt("c", 294000, ledger="Birch"),
            ],
            [credit("u", 294000, "Birch"), credit("v", 294000)],
        )
        r = Engine(data).run()
        self.assertFalse(r.exceptions)
        self.assertEqual(
            {
                (link["left_id"], link["right_id"])
                for link in r.links
                if link["left_source"] == "tally"
            },
            {("a", "v"), ("b", "v"), ("c", "u")},
        )
        self.assertEqual(len({link["match_id"] for link in r.links}), 2)

    def test_equal_candidates_remain_open(self):
        data = books(
            [sale("1", 100000), sale("2", 100000)],
            [receipt("v", 98000)],
            [credit("b", 98000)],
        )
        r = Engine(data).run()
        self.assertFalse(r.allocations)
        self.assertEqual(r.exceptions[0]["exception_type"], "needs_review")

    def test_duplicate_after_original(self):
        copy = receipt("copy", 98000, "INV 1")
        copy.day += timedelta(days=1)
        data = books(
            [sale("1", 100000)],
            [receipt("a", 98000, "INV 1"), copy],
            [credit("b", 98000)],
        )
        r = Engine(data).run()
        self.assertEqual(r.allocations, {("1", "a"): 98000})
        self.assertEqual(r.exceptions[0]["record_id"], "copy")
        self.assertEqual(r.exceptions[0]["exception_type"], "duplicate")

    def test_partial_across_months(self):
        second = receipt("b", 31000)
        second.day += timedelta(days=12)
        data = books(
            [sale("123", 100000)], [receipt("a", 67000, "part payment"), second], []
        )
        r = Engine(data).run()
        self.assertEqual(r.allocations, {("123", "a"): 67000, ("123", "b"): 31000})
        self.assertEqual(len({link["match_id"] for link in r.links}), 1)
