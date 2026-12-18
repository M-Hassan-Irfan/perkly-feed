# Perkly deals feed

A daily GitHub Actions job that builds the deals feed for the Perkly Android app.

- **Source:** restaurant card discounts from [konsacard.pk](https://konsacard.pk) bank pages, used with the site owner's written permission. Standard Chartered and BankIslami are read by the app directly from the banks' own pages.
- **How:** `pipeline/build_feed.py` fetches each bank page once a day (1.5 s apart, respecting robots.txt) for its offer tables and card table. Restaurant pages, which list every card's exact offer, are read in a weekly rotation (about 200 a day) and cached in `restaurants.json`. If a bank page stops parsing, Claude reads the page text instead. If both fail, yesterday's entries for that bank are kept.
- **Output:** `https://m-hassan-irfan.github.io/perkly-feed/deals.json` (version 2): `cards` is the catalogue, with each card ranked within its bank by restaurants covered, then best discount. `deals` carry `card_ids` naming the exact cards each offer applies to. Restaurants not read yet fall back to "best card" entries with empty `card_ids`.

## Setup
1. Settings → Pages → Source: **GitHub Actions**.
2. Settings → Secrets and variables → Actions → add `ANTHROPIC_API_KEY` (used only when parsing fails).
3. Actions → Daily deals feed → **Run workflow** for the first build.

GitHub pauses scheduled workflows in a repository with no activity for 60 days. If the feed stops updating, re-enable the workflow from the Actions tab.

## Local run
```
pip install -r pipeline/requirements.txt
python pipeline/build_feed.py --out-dir site --only habib-bank-limited --max-restaurants 10 --no-ai
python -m unittest discover pipeline
```
