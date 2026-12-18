import unittest
from dataclasses import asdict

from build_feed import (
    offers_to_entries, parse_bank_page, parse_card_table, parse_days, parse_restaurant_page, row_to_entry, tier_for,
)

CARD_TABLE = """
<table class="offer-table offer-table--bank">
  <thead><tr><th>Card</th><th>Type</th><th>Restaurants</th><th>Best discount</th><th>Highest cap</th>
  <th>Annual fee</th><th>Eligibility</th><th></th></tr></thead>
  <tbody>
    <tr><td><a href="/banks/habib-bank-limited/example-gold-debitcard/">Example Gold DebitCard</a></td><td>Debit</td>
        <td>202</td><td>25%</td><td>PKR 20,000</td><td>PKR 3,800</td><td>Average balance PKR 40,000</td><td>Compare</td></tr>
    <tr><td><a href="/banks/habib-bank-limited/example-world-elite-debitcard/">Example World Elite DebitCard</a></td>
        <td>Debit</td><td>282</td><td>40%</td><td>PKR 30,000</td><td>Free</td><td>Relationship balance</td><td>Compare</td></tr>
    <tr><td><a href="/banks/habib-bank-limited/example-platinum-creditcard/">Example Platinum Visa CreditCard</a></td>
        <td>Credit</td><td>280</td><td>40%</td><td>PKR 30,000</td><td>PKR 22,000</td><td>Salary</td><td>Compare</td></tr>
  </tbody>
</table>
"""

RESTAURANT_PAGE = """
<html><head><script type="application/ld+json">{"@type": "Restaurant", "servesCuisine": ["Cafe", "Desserts"]}</script></head>
<body><table class="offer-table">
  <tbody>
    <tr>
      <td data-label="Bank"><a href="/banks/habib-bank-limited/">HBL</a></td>
      <td data-label="Card"><a href="/banks/habib-bank-limited/example-world-elite-debitcard/">Example World Elite DebitCard</a></td>
      <td data-label="Type">Debit</td><td data-label="Offer Details">40% off Everyday</td><td data-label="Discount">40%</td>
      <td data-label="Cap">PKR 30,000</td><td data-label="Days">All Days</td><td data-label="Order">Dine-In</td>
    </tr>
    <tr>
      <td data-label="Bank"><a href="/banks/habib-bank-limited/">HBL</a></td>
      <td data-label="Card"><a href="/banks/habib-bank-limited/example-platinum-creditcard/">Example Platinum Visa CreditCard</a></td>
      <td data-label="Type">Credit</td><td data-label="Offer Details">40% off Everyday</td><td data-label="Discount">40%</td>
      <td data-label="Cap">PKR 30,000</td><td data-label="Days">All Days</td><td data-label="Order">Dine-In</td>
    </tr>
    <tr>
      <td data-label="Bank"><a href="/banks/habib-bank-limited/">HBL</a></td>
      <td data-label="Card"><a href="/banks/habib-bank-limited/example-gold-debitcard/">Example Gold DebitCard</a></td>
      <td data-label="Type">Debit</td><td data-label="Offer Details">15% off</td><td data-label="Discount">15%</td>
      <td data-label="Cap">PKR 5,000</td><td data-label="Days">Mon - Thu</td><td data-label="Order">Dine-In</td>
    </tr>
    <tr>
      <td data-label="Bank"><a href="/banks/meezan-bank/">Meezan</a></td>
      <td data-label="Card"><a href="/banks/meezan-bank/example-titanium/">Example Titanium Debit</a></td>
      <td data-label="Type">Debit</td><td data-label="Offer Details">20% off</td><td data-label="Discount">20%</td>
      <td data-label="Cap"></td><td data-label="Days">Fri, Sat</td><td data-label="Order">Delivery</td>
    </tr>
  </tbody>
</table></body></html>
"""


class CardTableTest(unittest.TestCase):
    def test_reads_catalogue_and_ranks_by_coverage(self):
        cards = {card.id: card for card in parse_card_table(CARD_TABLE, "hbl")}
        elite = cards["hbl/example-world-elite-debitcard"]
        self.assertEqual((elite.rank, elite.rank_of), (1, 3))
        self.assertEqual(elite.tier, "signature")
        self.assertEqual(elite.restaurants, 282)
        self.assertEqual(elite.annual_fee, "Free")
        platinum = cards["hbl/example-platinum-creditcard"]
        self.assertEqual((platinum.kind, platinum.network, platinum.tier, platinum.rank), ("credit", "visa", "platinum", 2))
        self.assertEqual(cards["hbl/example-gold-debitcard"].rank, 3)

    def test_tier_words(self):
        self.assertEqual(tier_for("HBL Titanium DebitCard"), "gold")
        self.assertEqual(tier_for("HBL DebitCard"), "classic")
        self.assertEqual(tier_for("Visa Infinite CreditCard"), "signature")


class RestaurantPageTest(unittest.TestCase):
    def test_groups_identical_offers_into_one_deal_with_exact_cards(self):
        cuisine, offers = parse_restaurant_page(RESTAURANT_PAGE)
        self.assertEqual(cuisine, ["Cafe", "Desserts"])
        self.assertEqual(len(offers), 4)
        catalogue = {card.id: card for card in parse_card_table(CARD_TABLE, "hbl")}
        restaurant = {"name": "Sample Cafe", "cuisine": cuisine, "offers": [asdict(o) for o in offers]}
        entries = offers_to_entries("habib-bank-limited", restaurant, "https://konsacard.pk/restaurants/sample-cafe/",
                                    {"Karachi"}, catalogue)
        self.assertEqual(len(entries), 2, "Meezan offer is excluded; two HBL 40% offers merge")
        top = next(e for e in entries if e["deal"]["discount_percent"] == 40)
        self.assertEqual(top["card_ids"], ["hbl/example-platinum-creditcard", "hbl/example-world-elite-debitcard"])
        self.assertEqual(top["deal"]["headline"], "40% off Everyday")
        self.assertEqual(top["deal"]["category"], "cafe")
        self.assertEqual(top["deal"]["cities"], ["Karachi"])
        self.assertEqual(top["deal"]["card_kinds"], ["credit", "debit"])
        gold = next(e for e in entries if e["deal"]["discount_percent"] == 15)
        self.assertEqual(gold["deal"]["days"], ["mon", "tue", "wed", "thu"])
        self.assertEqual(gold["card_ids"], ["hbl/example-gold-debitcard"])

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
        self.assertEqual(entry["card_ids"], [])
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
