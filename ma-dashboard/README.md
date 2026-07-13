# AWM M&A Tracker

A self-contained dashboard tracking announced, in-discussion and rumored M&A
across **asset management, wealth management / RIAs, and adjacent fintech &
platforms**, globally.

Open **`index.html`** in any browser — no server, no dependencies. It ships
with the data baked in: filters (date range, stage, segment, region, search),
KPI tiles, a deal-flow-by-month chart, a by-segment chart, and the full deal
table with source links. Light and dark mode both supported.

## Refreshing the data

```
python3 refresh.py            # pull feeds, merge new items, regenerate index.html
python3 refresh.py --no-fetch # just regenerate index.html from data/deals.json
python3 refresh.py --verbose  # show per-feed and per-item detail
```

`refresh.py` is Python 3.10+ standard library only. It queries Google News
and Bing News RSS with a set of AWM M&A searches, keeps only headlines that
look like sector deal news, classifies each one by:

- **stage** — `announced`, `in_discussion`, `rumored`, `completed`
  (discussion/rumor phrasing wins over deal verbs, so "X in talks to acquire Y"
  lands in *in discussion*, not *announced*)
- **segment** — `asset_management`, `wealth_ria`, `fintech_platform`
- **region** — North America, Europe, APAC, Middle East, Global

then dedupes against `data/deals.json` (by URL and normalized title) and
appends. Curated entries are never overwritten or dropped; feed items are
capped at the newest 600.

> **Note:** it needs open outbound HTTPS to `news.google.com` and
> `www.bing.com` — run it from your own machine. Classification is keyword
> heuristics; verify a headline's stage at the source before relying on it.

To refresh on a schedule (macOS/Linux):

```
crontab -e
# every weekday at 8:00
0 8 * * 1-5 cd /path/to/ma-dashboard && python3 refresh.py
```

## Editing deals by hand

`data/deals.json` is the store. Curated entries (`"curated": true`) carry the
richer fields — acquirer, target, deal value, target AUM, summary. To add or
correct a deal, edit the JSON and run `python3 refresh.py --no-fetch`. Set
`"dateApprox": true` when only the month is known; the table then shows
"Feb 2026" instead of a fake day.

Item schema:

```json
{
  "id": "unique-slug",
  "target": "Target Co",
  "acquirer": "Buyer Co",
  "stage": "announced | in_discussion | rumored | completed",
  "segment": "asset_management | wealth_ria | fintech_platform",
  "region": "North America | Europe | APAC | Middle East | Global",
  "dealValue": "£9.9B",
  "targetAUM": "$1.1T",
  "date": "2026-02-16",
  "dateApprox": true,
  "headline": "…",
  "summary": "…",
  "url": "https://…",
  "source": "Publication",
  "curated": true
}
```

## Files

| File | Purpose |
|---|---|
| `index.html` | The dashboard (generated — don't edit directly) |
| `template.html` | Dashboard markup/CSS/JS; `__DATA_JSON__` is the injection point |
| `data/deals.json` | Deal store: curated entries + fetched feed items |
| `refresh.py` | Fetch → classify → merge → regenerate |
