#!/usr/bin/env python3
"""Refresh the AWM M&A dashboard.

Pulls headlines from public news RSS feeds (Google News, Bing News) using
queries focused on asset-management, wealth-management/RIA and wealthtech
M&A, classifies each item (stage, segment, region) with keyword heuristics,
merges new items into data/deals.json, and regenerates index.html from
template.html.

Usage:
    python3 refresh.py             # fetch feeds, merge, regenerate index.html
    python3 refresh.py --no-fetch  # regenerate index.html from data only
    python3 refresh.py --verbose   # show per-feed and per-item detail

Stdlib only — no dependencies. Requires outbound HTTPS to news.google.com
and www.bing.com; run it from a machine with open internet access.
"""

import argparse
import datetime as dt
import email.utils
import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA_PATH = HERE / "data" / "deals.json"
TEMPLATE_PATH = HERE / "template.html"
OUTPUT_PATH = HERE / "index.html"

USER_AGENT = "Mozilla/5.0 (compatible; awm-ma-dashboard/1.0)"
TIMEOUT = 30
MAX_ITEMS = 600  # cap the stored feed items (curated entries are never dropped)

QUERIES = [
    '"asset management" acquisition OR merger',
    '"asset manager" "to acquire" OR "agrees to acquire" OR takeover',
    '"wealth management" acquisition OR merger',
    'RIA acquisition "wealth"',
    '"wealth manager" OR "private bank" acquisition',
    '"asset manager" "in talks" OR "explores sale" OR "weighs sale"',
    'wealthtech OR "turnkey asset management" acquisition',
    'custodian OR "fund administration" acquisition "wealth" OR "asset management"',
]


def feed_urls(query: str) -> list[str]:
    q = urllib.parse.quote(query)
    return [
        f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en",
        f"https://www.bing.com/news/search?q={q}&format=rss",
    ]


# --- classification -----------------------------------------------------

# Checked in order: the first stage whose pattern matches wins. Discussion
# and rumor phrasing must win over deal verbs ("X in talks to acquire Y"
# is a discussion, not an announcement).
STAGE_PATTERNS = [
    ("in_discussion", re.compile(
        r"in (?:advanced |exclusive |early )?(?:talks|discussions|negotiations)"
        r"|nears? (?:a )?deal|close to (?:a )?deal|negotiating", re.I)),
    ("rumored", re.compile(
        r"reportedly|said to|weigh(?:s|ing)?|explor(?:es|ing)|considering"
        r"|mull(?:s|ing)?|eye(?:s|ing)|rumou?r|potential (?:sale|merger|deal)"
        r"|could (?:sell|merge|acquire)|sounding out|takeover target", re.I)),
    ("completed", re.compile(
        r"complet(?:es|ed|ion)|closes? (?:its |the )?(?:acquisition|deal|merger)"
        r"|closed (?:its |the )?(?:acquisition|deal|merger)|finaliz(?:es|ed)", re.I)),
    ("announced", re.compile(
        r"acquir|buys?\b|bought|to buy|merger|merges?\b|takeover|snaps up"
        r"|agrees|agreed|definitive agreement|purchas|takes? (?:a )?(?:majority|minority|controlling)? ?stake"
        r"|signs? (?:a )?deal", re.I)),
]

RELEVANCE = re.compile(
    r"asset manage|wealth manage|fund manager|investment manager|\bRIA\b"
    r"|registered investment advis|advisory firm|advisor firm|private bank"
    r"|family office|broker[- ]dealer|wealthtech|turnkey asset|custodian"
    r"|fund administrat|\bAUM\b|asset & wealth|asset and wealth", re.I)

DEAL_WORDS = re.compile(
    r"acquir|merger|merges?\b|M&A|takeover|buys?\b|bought|to buy|stake"
    r"|\bsale\b|\bsell\b|deal|talks|snaps up|purchas", re.I)

SEGMENT_PATTERNS = [
    ("fintech_platform", re.compile(
        r"wealthtech|fintech|custodian|turnkey asset|\bTAMP\b|platform provider"
        r"|software|technology (?:firm|company|provider)|fund administrat", re.I)),
    ("wealth_ria", re.compile(
        r"wealth manage|\bRIA\b|registered investment advis|advisory firm"
        r"|advisor|adviser|private bank|family office|broker[- ]dealer", re.I)),
    ("asset_management", re.compile(
        r"asset manage|fund manager|investment manager|private (?:markets|credit|equity)"
        r"|alternatives|hedge fund|\bAUM\b", re.I)),
]

REGION_PATTERNS = [
    ("Europe", re.compile(
        r"\bUK\b|Britain|British|London|Europe|European|Swiss|Switzerland|Germany"
        r"|German|France|French|Paris|Italy|Italian|Spain|Spanish|Netherlands"
        r"|Nordic|Ireland|Luxembourg", re.I)),
    ("APAC", re.compile(
        r"Australia|Asia|Singapore|Hong Kong|Japan|Japanese|India|Indian|China"
        r"|Chinese|Korea|New Zealand", re.I)),
    ("Middle East", re.compile(r"Middle East|\bUAE\b|Saudi|Qatar|Dubai|Abu Dhabi", re.I)),
    ("North America", re.compile(
        r"\bU\.?S\.?\b|United States|America|Canada|Canadian|New York|Florida"
        r"|California|Texas|Boston|Chicago", re.I)),
]


def classify_stage(text: str):
    for stage, pattern in STAGE_PATTERNS:
        if pattern.search(text):
            return stage
    return None


def classify_segment(text: str) -> str:
    for segment, pattern in SEGMENT_PATTERNS:
        if pattern.search(text):
            return segment
    return "asset_management"


def classify_region(text: str) -> str:
    for region, pattern in REGION_PATTERNS:
        if pattern.search(text):
            return region
    return "Global"


def is_relevant(text: str) -> bool:
    return bool(RELEVANCE.search(text)) and bool(DEAL_WORDS.search(text))


# --- fetching -----------------------------------------------------------

def fetch(url: str, verbose: bool = False) -> bytes | None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.read()
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        if verbose:
            print(f"  ! fetch failed: {url} ({exc})", file=sys.stderr)
        return None


def strip_source_suffix(title: str) -> tuple[str, str]:
    """Google News titles look like 'Headline - Source'. Split them."""
    if " - " in title:
        head, _, src = title.rpartition(" - ")
        if head and len(src) < 60:
            return head.strip(), src.strip()
    return title.strip(), ""


def parse_feed(raw: bytes, verbose: bool = False) -> list[dict]:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        if verbose:
            print(f"  ! XML parse failed ({exc})", file=sys.stderr)
        return []
    out = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        source = (item.findtext("source") or "").strip()
        if not title or not link:
            continue
        headline, title_source = strip_source_suffix(title)
        date = ""
        if pub:
            try:
                date = email.utils.parsedate_to_datetime(pub).date().isoformat()
            except (TypeError, ValueError):
                pass
        if not date:
            date = dt.date.today().isoformat()
        out.append({
            "headline": headline,
            "url": link,
            "date": date,
            "source": source or title_source or urllib.parse.urlsplit(link).hostname or "",
        })
    return out


def norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def to_item(entry: dict) -> dict | None:
    text = entry["headline"]
    if not is_relevant(text):
        return None
    stage = classify_stage(text)
    if stage is None:
        return None
    ident = "feed-" + hashlib.sha1(norm_title(text).encode()).hexdigest()[:12]
    return {
        "id": ident,
        "target": "—",
        "acquirer": "—",
        "stage": stage,
        "segment": classify_segment(text),
        "region": classify_region(text),
        "dealValue": "—",
        "targetAUM": "—",
        "date": entry["date"],
        "dateApprox": False,
        "headline": entry["headline"],
        "summary": "",
        "url": entry["url"],
        "source": entry["source"],
        "curated": False,
    }


def refresh_items(existing: list[dict], verbose: bool = False) -> tuple[list[dict], int]:
    seen_urls = {it["url"] for it in existing if it.get("url")}
    seen_titles = {norm_title(it["headline"]) for it in existing}
    added = 0
    feeds_ok = 0
    for query in QUERIES:
        for url in feed_urls(query):
            raw = fetch(url, verbose)
            if raw is None:
                continue
            feeds_ok += 1
            entries = parse_feed(raw, verbose)
            if verbose:
                print(f"  {len(entries):3d} entries  {url}")
            for entry in entries:
                key = norm_title(entry["headline"])
                if entry["url"] in seen_urls or key in seen_titles:
                    continue
                item = to_item(entry)
                if item is None:
                    continue
                existing.append(item)
                seen_urls.add(entry["url"])
                seen_titles.add(key)
                added += 1
                if verbose:
                    print(f"    + [{item['stage']}/{item['segment']}] {item['headline'][:90]}")
    if feeds_ok == 0:
        print("warning: no feeds were reachable — is outbound HTTPS available?",
              file=sys.stderr)
    # Trim oldest non-curated feed items past the cap.
    feed_items = sorted(
        (it for it in existing if not it.get("curated")),
        key=lambda it: it["date"], reverse=True)
    keep = {id(it) for it in feed_items[:MAX_ITEMS]}
    trimmed = [it for it in existing if it.get("curated") or id(it) in keep]
    return trimmed, added


# --- rendering ----------------------------------------------------------

def render(data: dict) -> None:
    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    if "__DATA_JSON__" not in template:
        sys.exit("template.html is missing the __DATA_JSON__ placeholder")
    payload = json.dumps(data, ensure_ascii=False)
    payload = payload.replace("</", "<\\/")  # keep </script> out of the inline block
    OUTPUT_PATH.write_text(template.replace("__DATA_JSON__", payload), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-fetch", action="store_true",
                    help="skip feed fetching; just regenerate index.html")
    ap.add_argument("--verbose", action="store_true", help="per-feed detail")
    args = ap.parse_args()

    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    items = data.get("items", [])

    if not args.no_fetch:
        items, added = refresh_items(items, args.verbose)
        print(f"added {added} new item(s); {len(items)} total")
    else:
        print(f"skipping fetch; {len(items)} item(s) in store")

    items.sort(key=lambda it: it["date"], reverse=True)
    data["items"] = items
    data["generatedAt"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    DATA_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    render(data)
    print(f"wrote {OUTPUT_PATH.relative_to(HERE)} and {DATA_PATH.relative_to(HERE)}")


if __name__ == "__main__":
    main()
