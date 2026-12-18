"""Builds Perkly's daily deals feed from konsacard.pk bank pages (used with the owner's written permission).

Flow per bank page: fetch politely -> parse the per-city offer tables -> if nothing parses, let Claude read the
page text -> if that fails too, keep yesterday's entries for that bank. Output matches the app's curated-feed shape:
{"generated_at": ..., "deals": [{"bank": "<perkly token>", "source_url": ..., "deal": {ExtractedDeal fields}}]}
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://konsacard.pk"
USER_AGENT = "PerklyFeedBot/1.0 (+https://github.com/M-Hassan-Irfan/perkly-feed)"
REQUEST_GAP_SECONDS = 1.5
TIMEOUT_SECONDS = 30
CLAUDE_MODEL = "claude-opus-5-5"
CLAUDE_MAX_TOKENS = 64_000
MAX_PAGE_CHARS = 400_000

# konsacard bank slug -> Perkly Bank token. Standard Chartered and BankIslami are read directly by the app.
BANK_SLUGS: dict[str, str] = {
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


@dataclass
class Row:
    merchant: str
    slug: str
    percent: int | None
    best_card: str
    days: list[str]
    cap: str | None
    cities: set[str] = field(default_factory=set)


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


def category_for(name: str) -> str:
    return "cafe" if any(word in name.lower() for word in CAFE_WORDS) else "dining"


def parse_bank_page(html: str) -> list[Row]:
    soup = BeautifulSoup(html, "html.parser")
    merged: dict[tuple, Row] = {}
    for table in soup.select("table.offer-table--list"):
        heading = table.find_previous(["h2", "h3"])
        city_match = re.search(r"\bin ([A-Za-z ]+?) \(\d+\)", heading.get_text(" ", strip=True) if heading else "")
        city = city_match.group(1).strip() if city_match else None
        for tr in table.select("tbody tr"):
            cells = {td.get("data-label", "").lower(): td for td in tr.find_all("td")}
            restaurant = cells.get("restaurant")
            if restaurant is None:
                continue
            link = restaurant.find("a")
            name = restaurant.get_text(" ", strip=True)
            slug = (link.get("href", "") if link else name).strip("/").split("/")[-1]
            row = Row(
                merchant=name,
                slug=slug,
                percent=parse_percent(cells["discount"].get_text(strip=True)) if "discount" in cells else None,
                best_card=cells["best card"].get_text(" ", strip=True) if "best card" in cells else "",
                days=parse_days(cells["days"].get_text(" ", strip=True)) if "days" in cells else [],
                cap=(cells["cap"].get_text(" ", strip=True) or None) if "cap" in cells else None,
            )
            key = (row.slug, row.percent, tuple(row.days), row.cap, row.best_card)
            existing = merged.setdefault(key, row)
            if city:
                existing.cities.add(city)
    return list(merged.values())


def row_to_entry(bank: str, source_url: str, row: Row) -> dict:
    headline = f"Up to {row.percent}% off" if row.percent else "Card discount"
    terms = f"Best with {row.best_card}. Other {bank.upper()} cards may get a smaller discount." if row.best_card else None
    return {
        "bank": bank,
        "source_url": source_url,
        "deal": {
            "merchant": row.merchant,
            "headline": headline,
            "discount_percent": row.percent,
            "category": category_for(row.merchant),
            "cities": sorted(row.cities),
            "days": row.days,
            "valid_from": None,
            "valid_until": None,
            "card_kinds": [],
            "card_networks": [],
            "card_tiers": [],
            "cap": row.cap,
            "terms": terms,
        },
    }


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
    rows = []
    for item in json.loads(raw)["deals"]:
        rows.append(
            Row(
                merchant=item["merchant"].strip(),
                slug=re.sub(r"[^a-z0-9]+", "-", item["merchant"].lower()).strip("-"),
                percent=item["discount_percent"],
                best_card=item["best_card"],
                days=[d for d in item["days"] if d in DAY_TOKENS],
                cap=item["cap"],
                cities=set(item["cities"]),
            )
        )
    return rows


def readable_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        tag.decompose()
    return "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())


def load_previous(url: str | None) -> dict[str, list[dict]]:
    if not url:
        return {}
    try:
        response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT_SECONDS)
        response.raise_for_status()
        by_bank: dict[str, list[dict]] = {}
        for entry in response.json().get("deals", []):
            by_bank.setdefault(entry["bank"], []).append(entry)
        return by_bank
    except (requests.RequestException, ValueError) as error:
        print(f"previous feed unavailable: {error}", file=sys.stderr)
        return {}


def build(out: Path, previous_url: str | None, only: set[str] | None, allow_ai: bool, force_ai: bool = False) -> int:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    previous = load_previous(previous_url)
    entries: list[dict] = []
    report: list[str] = []
    slugs = [slug for slug in BANK_SLUGS if not only or slug in only]
    for index, slug in enumerate(slugs):
        bank = BANK_SLUGS[slug]
        url = f"{BASE_URL}/banks/{slug}/"
        if index:
            time.sleep(REQUEST_GAP_SECONDS)
        method = "parser"
        try:
            response = session.get(url, timeout=TIMEOUT_SECONDS)
            response.raise_for_status()
            rows = [] if force_ai else parse_bank_page(response.text)
            if not rows and allow_ai and os.environ.get("ANTHROPIC_API_KEY"):
                method = "claude"
                rows = extract_with_claude(readable_text(response.text), slug)
        except Exception as error:  # one bad bank must not sink the feed
            rows, method = [], f"failed ({error})"
        if rows:
            entries += [row_to_entry(bank, url, row) for row in rows]
        elif bank in previous:
            entries += previous[bank]
            method += ", kept yesterday's"
        report.append(f"{slug:32} {len(rows):5} offers via {method}")
    out.parent.mkdir(parents=True, exist_ok=True)
    feed = {"generated_at": dt.datetime.now(dt.timezone.utc).isoformat(), "source": "konsacard.pk", "deals": entries}
    out.write_text(json.dumps(feed, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print("\n".join(report))
    print(f"wrote {len(entries)} entries, {out.stat().st_size / 1024:.0f} KB -> {out}")
    return 0 if entries else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("site/deals.json"))
    parser.add_argument("--previous-url", default=os.environ.get("PREVIOUS_FEED_URL"))
    parser.add_argument("--only", nargs="*", help="konsacard bank slugs to fetch (default: all)")
    parser.add_argument("--no-ai", action="store_true", help="never call Claude, even when parsing fails")
    parser.add_argument("--force-ai", action="store_true", help="skip the parser and use Claude (for testing the fallback)")
    args = parser.parse_args()
    return build(
        args.out, args.previous_url, set(args.only) if args.only else None,
        allow_ai=not args.no_ai, force_ai=args.force_ai,
    )


if __name__ == "__main__":
    sys.exit(main())
