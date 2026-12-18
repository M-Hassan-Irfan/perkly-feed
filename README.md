# Perkly deals feed

A daily GitHub Actions job that builds the deals feed for the Perkly Android app.

- **Source:** restaurant card discounts from [konsacard.pk](https://konsacard.pk) bank pages, used with the site owner's written permission. Standard Chartered and BankIslami are read by the app directly from the banks' own pages.
- **How:** `pipeline/build_feed.py` fetches each bank page once a day (1.5 s apart, respecting robots.txt) and parses its offer tables. If a page stops parsing, Claude reads the page text instead. If both fail, yesterday's entries for that bank are kept.
- **Output:** `https://m-hassan-irfan.github.io/perkly-feed/deals.json`, which the app reads as its curated feed.

## Setup
1. Settings → Pages → Source: **GitHub Actions**.
2. Settings → Secrets and variables → Actions → add `ANTHROPIC_API_KEY` (used only when parsing fails).
3. Actions → Daily deals feed → **Run workflow** for the first build.

GitHub pauses scheduled workflows in a repository with no activity for 60 days. If the feed stops updating, re-enable the workflow from the Actions tab.

## Local run
```
pip install -r pipeline/requirements.txt
python pipeline/build_feed.py --out site/deals.json --no-ai
python -m unittest discover pipeline
```
