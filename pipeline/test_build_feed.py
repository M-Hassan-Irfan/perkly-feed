import unittest

from build_feed import parse_bank_page, parse_days, row_to_entry

# Synthetic page with the same table structure as a konsacard bank page; restaurant names are made up.
PAGE = """
<html><body>
<h2>Full list of Example card discounts</h2>
<h3>Example card discounts in Karachi (3)</h3>
<table class="offer-table offer-table--list">
  <thead><tr><th>Restaurant</th><th>Discount</th><th>Best card</th><th>Days</th><th>Cap</th></tr></thead>
  <tbody>
    <tr>
      <td data-label="Restaurant"><a href="/restaurants/test-grill/">Test Grill</a></td>
      <td data-label="Discount" class="oc-discount">40%</td>
      <td data-label="Best card">Example Visa Infinite CreditCard</td>
      <td data-label="Days">All Days</td>
      <td data-label="Cap">PKR 30,000</td>
    </tr>
    <tr>
      <td data-label="Restaurant"><a href="/restaurants/sample-cafe/">Sample Cafe</a></td>
      <td data-label="Discount" class="oc-discount">15%</td>
      <td data-label="Best card">Example Mastercard DebitCard</td>
      <td data-label="Days">Mon - Thu</td>
      <td data-label="Cap">PKR 2,000</td>
    </tr>
    <tr>
      <td data-label="Restaurant"><a href="/restaurants/demo-pizza/">Demo Pizza</a></td>
      <td data-label="Discount" class="oc-discount">20%</td>
      <td data-label="Best card">Example Visa Platinum CreditCard</td>
      <td data-label="Days">Fri, Sat</td>
      <td data-label="Cap"></td>
    </tr>
  </tbody>
</table>
<h3>Example card discounts in Lahore (1)</h3>
<table class="offer-table offer-table--list">
  <thead><tr><th>Restaurant</th><th>Discount</th><th>Best card</th><th>Days</th><th>Cap</th></tr></thead>
  <tbody>
    <tr>
      <td data-label="Restaurant"><a href="/restaurants/test-grill/">Test Grill</a></td>
      <td data-label="Discount" class="oc-discount">40%</td>
      <td data-label="Best card">Example Visa Infinite CreditCard</td>
      <td data-label="Days">All Days</td>
      <td data-label="Cap">PKR 30,000</td>
    </tr>
  </tbody>
</table>
<table class="offer-table offer-table--bank"><thead><tr><th>Card</th></tr></thead><tbody><tr><td>ignored</td></tr></tbody></table>
</body></html>
"""


class ParseBankPageTest(unittest.TestCase):
    def setUp(self):
        self.rows = {row.slug: row for row in parse_bank_page(PAGE)}

    def test_merges_the_same_offer_across_cities(self):
        self.assertEqual(len(self.rows), 3)
        self.assertEqual(self.rows["test-grill"].cities, {"Karachi", "Lahore"})

    def test_reads_each_column(self):
        grill = self.rows["test-grill"]
        self.assertEqual(grill.percent, 40)
        self.assertEqual(grill.cap, "PKR 30,000")
        self.assertEqual(grill.days, [])
        self.assertIn("Visa Infinite", grill.best_card)
        self.assertEqual(self.rows["sample-cafe"].days, ["mon", "tue", "wed", "thu"])
        self.assertIsNone(self.rows["demo-pizza"].cap)

    def test_entry_matches_app_feed_shape(self):
        entry = row_to_entry("hbl", "https://konsacard.pk/banks/habib-bank-limited/", self.rows["sample-cafe"])
        self.assertEqual(entry["bank"], "hbl")
        self.assertEqual(entry["deal"]["category"], "cafe")
        self.assertEqual(entry["deal"]["headline"], "Up to 15% off")
        self.assertEqual(
            set(entry["deal"]),
            {"merchant", "headline", "discount_percent", "category", "cities", "days", "valid_from", "valid_until",
             "card_kinds", "card_networks", "card_tiers", "cap", "terms"},
        )


class ParseDaysTest(unittest.TestCase):
    def test_phrases(self):
        self.assertEqual(parse_days("All Days"), [])
        self.assertEqual(parse_days("Mon - Thu"), ["mon", "tue", "wed", "thu"])
        self.assertEqual(parse_days("Fri, Sat"), ["fri", "sat"])
        self.assertEqual(parse_days("Weekends"), ["sat", "sun"])


if __name__ == "__main__":
    unittest.main()
