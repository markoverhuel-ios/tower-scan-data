import unittest

from ham_data import call_format, call_group, fnv1a32, iso, vanity_date, vanity_row, zip_clubs


class HamDataTests(unittest.TestCase):
    def test_formats_and_groups(self):
        self.assertEqual(call_format("W8XY"), "1x2")
        self.assertEqual(call_group("W8XY"), "A")
        self.assertEqual(call_group("KA8X"), "A")
        self.assertEqual(call_group("AC1PT"), "A")
        self.assertEqual(call_group("KI7OL"), "B")
        self.assertEqual(call_group("K1LOK"), "C")
        self.assertEqual(call_group("KI7HYE"), "D")
        self.assertEqual(call_group("W8XY/P"), "")

    def test_iso(self):
        self.assertEqual(iso("07/14/1994"), "1994-07-14")
        self.assertIsNone(iso(""))

    def test_vanity_dates(self):
        # 97.19(c)(1): expired (ULS shows A in grace, E after) -> 2 years after expiration
        self.assertEqual(vanity_date({"s": "A", "ed": "2026-03-01"}, False), "2028-03-01")
        self.assertEqual(vanity_date({"s": "E", "ed": "2024-07-14"}, False), "2026-07-14")
        # (c)(2): cancelled -> 2 years after cancellation
        self.assertEqual(vanity_date({"s": "C", "ed": "2030-01-01", "cd": "2026-05-01"}, False), "2028-05-01")
        # (c)(3): death -> sooner of 2 years after death (cancellation stands in) or after expiration
        self.assertEqual(vanity_date({"s": "C", "ed": "2026-01-01", "cd": "2026-05-01"}, True), "2028-01-01")
        self.assertEqual(vanity_date({"s": "A", "ed": "2026-02-29"[:8] + "28"}, False), "2028-02-28")

    def test_hash_matches_app(self):
        # Shard.swift must give the same values.
        self.assertEqual(fnv1a32(""), 0x811C9DC5)
        self.assertEqual(fnv1a32("a"), 0xE40C292C)

    def test_zip_clubs(self):
        rows = [{"c": "W8ZZ", "z": "49503", "t": "B", "tr": "K8AA"}, {"c": "K8AA", "z": "49503", "t": "I"},
                {"c": "W8AB", "z": "49503", "t": "B"}, {"c": "W8NZ", "t": "B"}, {"c": "W8NT", "z": "49503"}]
        # Clubs only, sorted by call; no ZIP or no applicant type means not listed.
        self.assertEqual(zip_clubs(rows), {"49503": [["W8AB", ""], ["W8ZZ", "K8AA"]]})

    def test_vanity_row(self):
        self.assertEqual(vanity_row("W8XY", "2027-03-01", {"s": "A", "rs": "HV"}), ["W8XY", "2027-03-01", "G", 0, 1])
        self.assertEqual(vanity_row("KL7ABC", "2027-03-01", {"s": "C", "rs": "HA"}), ["KL7ABC", "2027-03-01", "C", 1, 0])


if __name__ == "__main__":
    unittest.main()
