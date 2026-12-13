import unittest
from datetime import date

from reconmis.ledger import paise, parse_date


class Parsing(unittest.TestCase):
    def test_money(self):
        self.assertEqual(paise("12,34,567.89"), 123456789)
        self.assertEqual(paise("-1,234.50"), -123450)
        for value in ("1,23.40", "10.001", "NaN", "1e6", ""):
            with self.assertRaises(ValueError):
                paise(value)

    def test_dates(self):
        for text in ("4-Dec-26", "04.12.2026", "04/12/2026", "2026-12-04"):
            self.assertEqual(parse_date(text), date(2026, 12, 4))
