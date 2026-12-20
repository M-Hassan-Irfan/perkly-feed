"""Builds Perkly's daily deals feed from konsacard.pk (used with the owner's written permission) and
Bank of Khyber's public discounts table.

Each run:
1. Fetches every bank page: offer tables (restaurant -> cities, best card) and the bank's card table (catalogue).
2. Fetches restaurant pages in a weekly rotation (plus any never seen) for exact per-card offers, cached in
   restaurants.json between runs so each restaurant is read about once a week.
3. Writes deals.json: the card catalogue with ranks, and deals carrying the exact card ids they apply to.
   Restaurants without per-card data yet fall back to "best card" entries.

If a bank page stops parsing, Claude reads its text instead; if that fails too, yesterday's entries are kept.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import zlib
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://konsacard.pk"
USER_AGENT = "PerklyFeedBot/1.0 (+https://github.com/M-Hassan-Irfan/perkly-feed)"
REQUEST_GAP_SECONDS = 1.5
TIMEOUT_SECONDS = 30
ROTATION_DAYS = 7
DEFAULT_MAX_RESTAURANT_FETCHES = 450
FEED_VERSION = 2
CLAUDE_MODEL = "claude-opus-5-5"
CLAUDE_MAX_TOKENS = 64_000
MAX_PAGE_CHARS = 400_000
MAX_HEADLINE_CHARS = 28

# konsacard bank slug -> Perkly Bank token. Standard Chartered and BankIslami are also read by the app from the
# banks' own sites (which add non-dining offers); the app drops the bank-site copy where this feed has the restaurant.
BANK_SLUGS: dict[str, str] = {
    "standard-chartered-bank": "scb",
    "bankislami": "bankislami",
    "easypaisa": "easypaisa",
    "mobilink-microfinance-bank-limited": "mmbl",
    "jubilee-life-insurance": "jubilee",
    "habib-bank-limited": "hbl",
    "hbl-islamic-bank-limited": "hblislamic",
    "meezan-bank": "meezan",
    "united-bank-limited-ubl": "ubl",
    "mcb-bank-limited": "mcb",
    "mcb-islamic-bank-ltd": "mcbislamic",
    "bank-alfalah": "alfalah",
    "faysal-bank-limited": "faysal",
    "askari-bank-limited": "askari",
    "allied-bank": "abl",
    "bank-al-habib": "bahl",
    "js-bank": "js",
    "national-bank-of-pakistan": "nbp",
    "habib-metro-bank": "habibmetro",
    "soneri-bank-limited": "soneri",
    "bank-of-punjab": "bop",
    "al-baraka-bank": "albaraka",
}

DAY_TOKENS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
CAFE_WORDS = ("cafe", "café", "coffee", "bakery", "bakers", "dessert", "ice cream", "tea", "chai", "donut", "creamery")
# Ordered most specific first; the first match decides the tier.
TIER_WORDS: list[tuple[str, str]] = [
    ("world elite", "signature"), ("infinite", "signature"), ("signature", "signature"), ("world", "signature"),
    ("platinum", "platinum"), ("titanium", "gold"), ("gold", "gold"),
]
NETWORK_WORDS = {"visa": "visa", "mastercard": "mastercard", "master card": "mastercard", "unionpay": "unionpay",
                 "union pay": "unionpay", "paypak": "paypak"}


# ---------- small text helpers ----------

def parse_days(text: str) -> list[str]:
    lower = text.lower().strip()
    if not lower or "all" in lower or "every" in lower or "daily" in lower:
        return []
    found: list[str] = []
    for match in re.finditer(r"(mon|tue|wed|thu|fri|sat|sun)[a-z]*\s*(?:-|–|to)\s*(mon|tue|wed|thu|fri|sat|sun)[a-z]*", lower):
        start, end = DAY_TOKENS.index(match.group(1)), DAY_TOKENS.index(match.group(2))
        span = range(start, end + 1) if start <= end else [*range(start, 7), *range(0, end + 1)]
        found += [DAY_TOKENS[i] for i in span]
    found += re.findall(r"\b(mon|tue|wed|thu|fri|sat|sun)", lower)
    if "weekend" in lower:
        found += ["sat", "sun"]
    if "weekday" in lower:
        found += DAY_TOKENS[:5]
    return sorted(set(found), key=DAY_TOKENS.index)


def parse_percent(text: str) -> int | None:
    match = re.search(r"(\d{1,3})\s*%", text)
    value = int(match.group(1)) if match else None
    return value if value and 1 <= value <= 100 else None


def parse_int(text: str) -> int | None:
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def category_for(*texts: str) -> str:
    joined = " ".join(texts).lower()
    return "cafe" if any(word in joined for word in CAFE_WORDS) else "dining"


def tier_for(card_name: str) -> str:
    lower = card_name.lower()
    return next((tier for word, tier in TIER_WORDS if word in lower), "classic")


def network_for(card_name: str) -> str | None:
    lower = card_name.lower()
    return next((network for word, network in NETWORK_WORDS.items() if word in lower), None)


def kind_for(type_text: str, card_name: str) -> str:
    text = f"{type_text} {card_name}".lower()
    return "credit" if "credit" in text else "debit"


def last_path_part(href: str) -> str:
    return href.strip("/").split("/")[-1]


def cells_by_label(tr) -> dict:
    return {td.get("data-label", "").strip().lower(): td for td in tr.find_all("td")}


def text_of(cell) -> str:
    return cell.get_text(" ", strip=True) if cell is not None else ""


# ---------- bank pages ----------

@dataclass
class Row:
    merchant: str
    slug: str
    percent: int | None
    best_card: str
    days: list[str]
    cap: str | None
    cities: set[str] = field(default_factory=set)


@dataclass
class CardInfo:
    id: str
    bank: str
    name: str
    kind: str
    network: str | None
    tier: str
    restaurants: int | None
    best_discount: int | None
    highest_cap: str | None
    annual_fee: str | None
    eligibility: str | None
    url: str
    rank: int = 0
    rank_of: int = 0


def parse_bank_page(html: str) -> list[Row]:
    soup = BeautifulSoup(html, "html.parser")
    merged: dict[tuple, Row] = {}
    for table in soup.select("table.offer-table--list"):
        heading = table.find_previous(["h2", "h3"])
        city_match = re.search(r"\bin ([A-Za-z ]+?) \(\d+\)", heading.get_text(" ", strip=True) if heading else "")
        city = city_match.group(1).strip() if city_match else None
        for tr in table.select("tbody tr"):
            cells = cells_by_label(tr)
            restaurant = cells.get("restaurant")
            if restaurant is None:
                continue
            link = restaurant.find("a")
            name = text_of(restaurant)
            row = Row(
                merchant=name,
                slug=last_path_part(link.get("href", "")) if link else re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"),
                percent=parse_percent(text_of(cells.get("discount"))),
                best_card=text_of(cells.get("best card")),
                days=parse_days(text_of(cells.get("days"))),
                cap=text_of(cells.get("cap")) or None,
            )
            key = (row.slug, row.percent, tuple(row.days), row.cap, row.best_card)
            existing = merged.setdefault(key, row)
            if city:
                existing.cities.add(city)
    return list(merged.values())


def parse_card_table(html: str, bank: str) -> list[CardInfo]:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("table.offer-table--bank")
    if table is None:
        return []
    headers = [th.get_text(" ", strip=True).lower() for th in table.select("thead th")]
    cards = []
    for tr in table.select("tbody tr"):
        cells = dict(zip(headers, tr.find_all("td")))
        card_cell = cells.get("card")
        link = card_cell.find("a") if card_cell is not None else None
        if link is None:
            continue
        name = re.sub(r"\s*\(this card\)\s*$", "", text_of(card_cell))
        cards.append(
            CardInfo(
                id=f"{bank}/{last_path_part(link['href'])}",
                bank=bank,
                name=name,
                kind=kind_for(text_of(cells.get("type")), name),
                network=network_for(name),
                tier=tier_for(name),
                restaurants=parse_int(text_of(cells.get("restaurants"))),
                best_discount=parse_percent(text_of(cells.get("best discount"))),
                highest_cap=text_of(cells.get("highest cap")) or None,
                annual_fee=text_of(cells.get("annual fee")) or None,
                eligibility=text_of(cells.get("eligibility")) or None,
                url=f"{BASE_URL}{link['href']}",
            )
        )
    return rank_cards(cards)


def rank_cards(cards: list[CardInfo]) -> list[CardInfo]:
    ordered = sorted(cards, key=lambda c: (-(c.restaurants or 0), -(c.best_discount or 0), c.name))
    for position, card in enumerate(ordered, start=1):
        card.rank, card.rank_of = position, len(ordered)
    return ordered


# ---------- restaurant pages ----------

@dataclass
class Offer:
    bank_slug: str
    card_slug: str
    card_name: str
    kind: str
    details: str
    percent: int | None
    cap: str | None
    days: list[str]
    order: str | None


def parse_restaurant_page(html: str) -> tuple[list[str], list[Offer]]:
    soup = BeautifulSoup(html, "html.parser")
    offers: list[Offer] = []
    for table in soup.select("table"):
        for tr in table.select("tbody tr"):
            cells = cells_by_label(tr)
            bank_link = cells["bank"].find("a") if "bank" in cells else None
            card_link = cells["card"].find("a") if "card" in cells else None
            if bank_link is None or card_link is None or "discount" not in cells:
                continue
            card_name = text_of(cells["card"])
            offers.append(
                Offer(
                    bank_slug=last_path_part(bank_link["href"]),
                    card_slug=last_path_part(card_link["href"]),
                    card_name=card_name,
                    kind=kind_for(text_of(cells.get("type")), card_name),
                    details=text_of(cells.get("offer details")),
                    percent=parse_percent(text_of(cells["discount"])),
                    cap=text_of(cells.get("cap")) or None,
                    days=parse_days(text_of(cells.get("days"))),
                    order=text_of(cells.get("order")) or None,
                )
            )
        if offers:
            break
    return cuisines_in(soup), offers


def cuisines_in(soup) -> list[str]:
    found: list[str] = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            found += list(_find_key(json.loads(script.string or ""), "servesCuisine"))
        except ValueError:
            continue
    return sorted({c for c in found if isinstance(c, str)})


def _find_key(node, key):
    if isinstance(node, dict):
        for name, value in node.items():
            if name == key:
                yield from (value if isinstance(value, list) else [value])
            else:
                yield from _find_key(value, key)
    elif isinstance(node, list):
        for item in node:
            yield from _find_key(item, key)


def due_today(slug: str, today: dt.date) -> bool:
    return zlib.crc32(slug.encode()) % ROTATION_DAYS == today.toordinal() % ROTATION_DAYS


# ---------- feed entries ----------

def row_to_entry(bank: str, source_url: str, row: Row) -> dict:
    headline = f"Up to {row.percent}% off" if row.percent else "Card discount"
    terms = f"Best with {row.best_card}. Other {bank.upper()} cards may get a smaller discount." if row.best_card else None
    return _entry(bank, source_url, [], row.merchant, headline, row.percent, category_for(row.merchant), row.cities,
                  row.days, row.cap, terms, kinds=[], networks=[], tiers=[])


def offers_to_entries(bank_slug: str, restaurant: dict, url: str, cities: set[str], catalogue: dict[str, CardInfo]) -> list[dict]:
    bank = BANK_SLUGS[bank_slug]
    groups: dict[tuple, list[dict]] = {}
    for offer in restaurant["offers"]:
        if offer["bank_slug"] != bank_slug:
            continue
        key = (offer["percent"], offer["cap"], tuple(offer["days"]), offer["details"], offer["order"])
        groups.setdefault(key, []).append(offer)
    entries = []
    for (percent, cap, days, details, order), offers in groups.items():
        card_ids = sorted({f"{bank}/{o['card_slug']}" for o in offers})
        cards = [catalogue.get(card_id) for card_id in card_ids]
        networks = {c.network for c in cards if c and c.network}
        headline = details if details and len(details) <= MAX_HEADLINE_CHARS else (f"{percent}% off" if percent else "Card discount")
        terms = " · ".join(part for part in [order, details] if part) or None
        entries.append(
            _entry(
                bank, url, card_ids, restaurant["name"], headline, percent,
                category_for(restaurant["name"], *restaurant.get("cuisine", [])), cities, list(days), cap, terms,
                kinds=sorted({o["kind"] for o in offers}),
                networks=sorted(networks) if all(c and c.network for c in cards) else [],
                tiers=sorted({tier_for(o["card_name"]) for o in offers}),
            )
        )
    return entries


def _entry(bank, source_url, card_ids, merchant, headline, percent, category, cities, days, cap, terms, kinds, networks, tiers):
    return {
        "bank": bank,
        "source_url": source_url,
        "card_ids": card_ids,
        "deal": {
            "merchant": merchant,
            "headline": headline,
            "discount_percent": percent,
            "category": category,
            "cities": sorted(cities),
            "days": days,
            "valid_from": None,
            "valid_until": None,
            "card_kinds": kinds,
            "card_networks": networks,
            "card_tiers": tiers,
            "cap": cap,
            "terms": terms,
        },
    }


# ---------- Bank of Khyber: its own public discounts table (robots.txt allows it) ----------

BOK_URL = "https://www.bok.com.pk/mastercard-debitcard-discounts"
BOK_BANK = "bok"
# Table column -> (card id, card name, tier). Only these two columns carry discounts.
BOK_COLUMNS = [
    ("bok/mastercard-platinum-debit", "BOK Mastercard Platinum Debit Card", "platinum"),
    ("bok/mastercard-gold-debit", "BOK Mastercard Gold Debit Card", "gold"),
]
APP_CITIES = ["Karachi", "Lahore", "Islamabad", "Rawalpindi", "Faisalabad", "Multan", "Peshawar", "Hyderabad", "Quetta",
              "Sialkot"]
EVERYWHERE_WORDS = ("nationwide", "all branches", "online")
RETAIL_WORDS = ("in stores", "online")


def parse_bok_page(html: str) -> tuple[list[dict], list[CardInfo]]:
    """Each brand row becomes one deal per card column that has a discount; returns (entries, cards)."""
    soup = BeautifulSoup(html, "html.parser")
    entries: list[dict] = []
    per_card: dict[str, list[tuple[int, str | None]]] = {card_id: [] for card_id, _, _ in BOK_COLUMNS}
    for table in soup.find_all("table"):
        for tr in table.find_all("tr"):
            cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
            if len(cells) < 7 or parse_percent(cells[2]) is None:
                continue
            brand, platinum, gold, limit, days, valid = cells[1:7]
            merchant, _, where = brand.partition("(")
            merchant, where = merchant.strip(), where.rstrip(")").strip()
            lower = where.lower()
            if not where or any(w in lower for w in EVERYWHERE_WORDS):
                cities = []
            else:  # unknown towns are kept so the app can hide the deal instead of showing it everywhere
                cities = [c for c in APP_CITIES if c.lower() in lower] or [where]
            category = "retail" if any(w in lower for w in RETAIL_WORDS) else category_for(merchant)
            until = _bok_date(valid)
            for (card_id, _, tier), offer in zip(BOK_COLUMNS, (platinum, gold)):
                percent = parse_percent(offer)
                if percent is None:
                    continue
                cap_match = re.search(r"cap:?\s*(rs\.?\s*[\d,]+)", offer, re.IGNORECASE)
                cap = cap_match.group(1).replace("Rs.", "Rs. ").replace("  ", " ") if cap_match else None
                per_card[card_id].append((percent, cap))
                entry = _entry(BOK_BANK, BOK_URL, [card_id], merchant, f"{percent}% off", percent, category, set(cities),
                               parse_days(days), cap, " · ".join(p for p in [limit, where] if p) or None,
                               kinds=["debit"], networks=["mastercard"], tiers=[tier])
                entry["deal"]["valid_until"] = until
                entries.append(entry)
    cards = [
        CardInfo(id=card_id, bank=BOK_BANK, name=name, kind="debit", network="mastercard", tier=tier,
                 restaurants=len(per_card[card_id]) or None,
                 best_discount=max((p for p, _ in per_card[card_id]), default=None),
                 highest_cap=max((c for _, c in per_card[card_id] if c), key=lambda c: parse_int(c) or 0, default=None),
                 annual_fee=None, eligibility=None, url=BOK_URL)
        for card_id, name, tier in BOK_COLUMNS if per_card[card_id]
    ]
    return entries, rank_cards(cards)


def _bok_date(text: str) -> str | None:
    try:
        return dt.datetime.strptime(text.strip(), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None

# ---------- Claude fallback for bank pages ----------

EXTRACTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["deals"],
    "properties": {
        "deals": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["merchant", "discount_percent", "cities", "days", "best_card", "cap"],
                "properties": {
                    "merchant": {"type": "string"},
                    "discount_percent": {"type": ["integer", "null"]},
                    "cities": {"type": "array", "items": {"type": "string"}},
                    "days": {"type": "array", "items": {"type": "string", "enum": DAY_TOKENS}},
                    "best_card": {"type": "string"},
                    "cap": {"type": ["string", "null"]},
                },
            },
        }
    },
}

EXTRACTION_SYSTEM = (
    "You read the text of a konsacard.pk bank page listing restaurant card discounts in Pakistan and return every "
    "restaurant offer as structured data. One entry per restaurant and offer; list every city the page shows it in. "
    "days: weekdays the offer runs; empty when it runs every day. Use only facts on the page; use null when absent."
)


def extract_with_claude(page_text: str, bank_name: str) -> list[Row]:
    import anthropic

    if len(page_text) > MAX_PAGE_CHARS:
        raise ValueError(f"page text is {len(page_text)} chars, above the {MAX_PAGE_CHARS} limit")
    client = anthropic.Anthropic()
    with client.beta.messages.stream(
        model=CLAUDE_MODEL,
        max_tokens=CLAUDE_MAX_TOKENS,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA}},
        system=EXTRACTION_SYSTEM,
        messages=[{"role": "user", "content": f"Bank: {bank_name}\n\n<page_text>\n{page_text}\n</page_text>"}],
    ) as stream:
        message = stream.get_final_message()
    if message.stop_reason == "refusal":
        raise RuntimeError("Claude declined the extraction")
    if message.stop_reason == "max_tokens":
        raise RuntimeError("Claude output hit max_tokens; the page is too large for one call")
    raw = "".join(block.text for block in message.content if block.type == "text")
    return [
        Row(
            merchant=item["merchant"].strip(),
            slug=re.sub(r"[^a-z0-9]+", "-", item["merchant"].lower()).strip("-"),
            percent=item["discount_percent"],
            best_card=item["best_card"],
            days=[d for d in item["days"] if d in DAY_TOKENS],
            cap=item["cap"],
            cities=set(item["cities"]),
        )
        for item in json.loads(raw)["deals"]
    ]


def readable_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        tag.decompose()
    return "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())


# ---------- run ----------

def fetch_json(url: str | None) -> dict:
    if not url:
        return {}
    try:
        response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as error:
        print(f"previous data unavailable at {url}: {error}", file=sys.stderr)
        return {}


class PoliteSession:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.last_request = 0.0

    def get(self, url: str) -> str:
        wait = REQUEST_GAP_SECONDS - (time.monotonic() - self.last_request)
        if wait > 0:
            time.sleep(wait)
        self.last_request = time.monotonic()
        response = self.session.get(url, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        return response.text


def build(out_dir: Path, previous_base: str | None, only: set[str] | None, allow_ai: bool,
          force_ai: bool = False, max_restaurants: int = DEFAULT_MAX_RESTAURANT_FETCHES) -> int:
    http = PoliteSession()
    today = dt.date.today()
    previous_feed = fetch_json(f"{previous_base}/deals.json" if previous_base else None)
    restaurants: dict[str, dict] = fetch_json(f"{previous_base}/restaurants.json" if previous_base else None).get("restaurants", {})
    previous_by_bank: dict[str, list[dict]] = {}
    for entry in previous_feed.get("deals", []):
        previous_by_bank.setdefault(entry["bank"], []).append(entry)
    previous_cards = {c["id"]: c for c in previous_feed.get("cards", [])}

    report: list[str] = []
    bank_rows: dict[str, list[Row]] = {}
    catalogue: dict[str, CardInfo] = {}
    kept_cards: list[dict] = []
    for slug in [s for s in BANK_SLUGS if not only or s in only]:
        bank = BANK_SLUGS[slug]
        method = "parser"
        try:
            html = http.get(f"{BASE_URL}/banks/{slug}/")
            rows = [] if force_ai else parse_bank_page(html)
            if not rows and allow_ai and os.environ.get("ANTHROPIC_API_KEY"):
                method = "claude"
                rows = extract_with_claude(readable_text(html), slug)
            cards = parse_card_table(html, bank)
        except Exception as error:  # one bad bank must not sink the feed
            rows, cards, method = [], [], f"failed ({error})"
        bank_rows[slug] = rows
        catalogue.update({card.id: card for card in cards})
        if not cards:
            kept_cards += [c for c in previous_cards.values() if c["bank"] == bank]
        report.append(f"{slug:32} {len(rows):4} restaurants, {len(cards):2} cards via {method}")

    extra_entries: list[dict] = []
    if not only or BOK_BANK in only:
        try:
            bok_entries, bok_cards = parse_bok_page(http.get(BOK_URL))
        except Exception as error:  # keep yesterday's Bank of Khyber data
            bok_entries, bok_cards = [], []
            report.append(f"bank of khyber failed ({error})")
        if bok_entries:
            extra_entries += bok_entries
            catalogue.update({card.id: card for card in bok_cards})
        else:
            extra_entries += previous_by_bank.get(BOK_BANK, [])
            kept_cards += [c for c in previous_cards.values() if c["bank"] == BOK_BANK]
        report.append(f"{'bank-of-khyber (bok.com.pk)':32} {len(bok_entries):4} card offers, {len(bok_cards):2} cards")

    names = {row.slug: row.merchant for rows in bank_rows.values() for row in rows}
    stale = [s for s in names if s not in restaurants or due_today(s, today)]
    stale.sort(key=lambda s: s in restaurants)  # never-seen restaurants first
    fetched = failed = 0
    for slug in stale[:max_restaurants]:
        try:
            cuisine, offers = parse_restaurant_page(http.get(f"{BASE_URL}/restaurants/{slug}/"))
            if offers:
                restaurants[slug] = {"name": names[slug], "cuisine": cuisine, "offers": [asdict(o) for o in offers],
                                     "fetched": today.isoformat()}
                fetched += 1
        except Exception as error:  # keep the cached copy
            failed += 1
            print(f"restaurant {slug}: {error}", file=sys.stderr)
    report.append(f"restaurant pages: {fetched} refreshed, {failed} failed, "
                  f"{len(stale) - min(len(stale), max_restaurants)} deferred, {len(restaurants)} cached")

    entries: list[dict] = []
    exact = fallback = 0
    for slug, rows in bank_rows.items():
        bank = BANK_SLUGS[slug]
        if not rows:
            entries += previous_by_bank.get(bank, [])
            continue
        for row in rows:
            cached = restaurants.get(row.slug)
            per_card = offers_to_entries(slug, cached, f"{BASE_URL}/restaurants/{row.slug}/", row.cities, catalogue) if cached else []
            if per_card:
                entries += per_card
                exact += 1
            else:
                entries.append(row_to_entry(bank, f"{BASE_URL}/banks/{slug}/", row))
                fallback += 1
    report.append(f"bank x restaurant pairs: {exact} exact per-card, {fallback} best-card fallback")
    entries += extra_entries

    out_dir.mkdir(parents=True, exist_ok=True)
    generated_at = dt.datetime.now(dt.timezone.utc).isoformat()
    feed = {
        "version": FEED_VERSION,
        "generated_at": generated_at,
        "source": "konsacard.pk, bok.com.pk",
        "cards": [asdict(card) for card in catalogue.values()] + kept_cards,
        "deals": entries,
    }
    (out_dir / "deals.json").write_text(json.dumps(feed, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    (out_dir / "restaurants.json").write_text(
        json.dumps({"generated_at": generated_at, "restaurants": restaurants}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    print("\n".join(report))
    size_kb = (out_dir / "deals.json").stat().st_size / 1024
    print(f"wrote {len(entries)} deals and {len(feed['cards'])} cards, {size_kb:.0f} KB -> {out_dir / 'deals.json'}")
    return 0 if entries else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", type=Path, default=Path("site"))
    parser.add_argument("--previous-base", default=os.environ.get("PREVIOUS_FEED_BASE"),
                        help="URL of the published site, to reuse yesterday's cache")
    parser.add_argument("--only", nargs="*", help="konsacard bank slugs to fetch (default: all)")
    parser.add_argument("--max-restaurants", type=int, default=DEFAULT_MAX_RESTAURANT_FETCHES)
    parser.add_argument("--no-ai", action="store_true", help="never call Claude, even when parsing fails")
    parser.add_argument("--force-ai", action="store_true", help="skip the parser and use Claude (for testing the fallback)")
    args = parser.parse_args()
    return build(
        args.out_dir, args.previous_base, set(args.only) if args.only else None,
        allow_ai=not args.no_ai, force_ai=args.force_ai, max_restaurants=args.max_restaurants,
    )


if __name__ == "__main__":
    sys.exit(main())
