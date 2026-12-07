"""Normalisation rules that the validator, ledger and detector all rely on (supports FR-06, FR-11)."""
import unittest

from ledger.normalize import canonical_value, find_amounts, find_dates, norm_value, parse_amount, parse_date, supports


class DateTests(unittest.TestCase):
    def test_formats(self):
        for text in ("03/02/2026", "3/2/26", "March 2, 2026", "Mar 2 2026", "2 March 2026", "2026-03-02", "March 2nd, 2026"):
            self.assertEqual(parse_date(text), "2026-03-02", text)

    def test_invalid_dates_are_not_dates(self):
        self.assertEqual(find_dates("13/45/2026 and 2026-02-30"), [])

    def test_order_of_appearance(self):
        self.assertEqual(find_dates("seen 04/01/2026, follow-up March 30, 2026"), ["2026-04-01", "2026-03-30"])


class AmountTests(unittest.TestCase):
    def test_forms(self):
        for text in ("$1,250.00", "USD 1,250.00", "1,250.00", "$1250", "$1,250.5"):
            self.assertIn(parse_amount(text), ("1250.00", "1250.50"), text)
        self.assertEqual(parse_amount("$1,250.00"), "1250.00")

    def test_dedupes_repeated_amount(self):
        self.assertEqual(find_amounts("Amount Billed: USD 1,250.00"), ["1250.00"])

    def test_no_amount(self):
        self.assertIsNone(parse_amount("pending insurer review"))


class SupportTests(unittest.TestCase):
    def test_value_must_be_in_passage(self):
        self.assertTrue(supports("amount", "1520.00", "Total Charges: $1,520.00"))
        self.assertFalse(supports("amount", "1250.00", "Total Charges: $1,520.00"))
        self.assertTrue(supports("date", "2026-03-02", "Date of Service: 03/02/2026"))
        self.assertFalse(supports("date", "2026-03-04", "Date of Service: 03/02/2026"))
        self.assertTrue(supports("diagnosis", "Lumbar  Strain", "Diagnosis: lumbar strain; contusion"))
        self.assertFalse(supports("diagnosis", "fracture", "Diagnosis: lumbar strain"))

    def test_canonical_rejects_garbage(self):
        self.assertIsNone(canonical_value("date", "sometime in March"))
        self.assertIsNone(canonical_value("amount", "a lot"))
        self.assertIsNone(canonical_value("diagnosis", "   "))

    def test_norm_value_makes_equal_values_equal(self):
        self.assertEqual(norm_value("amount", "$1,250.00"), norm_value("amount", "1250"))
        self.assertEqual(norm_value("date", "03/02/2026"), norm_value("date", "March 2, 2026"))
        self.assertEqual(norm_value("diagnosis", " Lumbar Strain. "), norm_value("diagnosis", "lumbar strain"))


if __name__ == "__main__":
    unittest.main()
