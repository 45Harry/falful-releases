#!/usr/bin/env python3
"""Builds prices.json from today's Kalimati Market wholesale price table.

Usage: python3 prices/kalimati.py OUT.json [saved_page.html]
With no saved page it fetches https://kalimatimarket.gov.np/price in English.
Overnight the page already shows the new date with an empty table, until the
market posts that day's prices. That is normal: OUT.json is left as it is.
Exits non-zero when the page does not look right, or when nothing new was
posted for STALE_DAYS, so the workflow fails and GitHub emails the repo owner
instead of publishing bad prices.
"""
import datetime
import html
import http.cookiejar
import json
import re
import sys
import urllib.request
from pathlib import Path

BASE = "https://kalimatimarket.gov.np"
MAP = Path(__file__).with_name("kalimati_map.txt")
HISTORY_DAYS = 30
STALE_DAYS = 4  # longer than a normal market holiday
UNITS = {"kg": "kg", "doz": "dozen", "dozen": "dozen", "perdozen": "dozen", "1pc": "piece", "pc": "piece", "piece": "piece"}


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def fetch():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", "FalFul price bot (+https://github.com/45Harry/falful-releases)")]
    opener.open(f"{BASE}/lang/en", timeout=60).read()  # the site keeps the language in the session
    return opener.open(f"{BASE}/price", timeout=60).read().decode("utf-8")


def rupees(cell):
    m = re.fullmatch(r"Rs\s*([\d,]+(?:\.\d+)?)", cell)
    if not m:
        raise ValueError(f"not a price: {cell!r}")
    return float(m.group(1).replace(",", ""))


def parse(page):
    date_m = re.search(r"-\s*([A-Z][a-z]+ \d{1,2}, \d{4}) A\.D\.", page)
    if not date_m:
        sys.exit("No A.D. date on the page: is it still in English?")
    date = datetime.datetime.strptime(date_m.group(1), "%B %d, %Y").date()
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)]
        if len(cells) == 5:
            rows.append(cells)
    if not rows and re.search(r"<th>\s*Commodity\s*</th>.*?<tbody[^>]*>\s*</tbody>", page, re.S):
        return date, []  # the usual table, not filled in yet
    if len(rows) < 30:
        sys.exit(f"Only {len(rows)} price rows: the page layout may have changed.")
    return date, rows


def add_history(old, date, items):
    """Rolls the last HISTORY_DAYS days of mid prices forward from the old file.

    history is {"dates": [...], "items": {id: [mid or null per date]}}, oldest
    first. The old file's own day is added first, so history starts with the
    first run that has this code even when the old file had none.
    """
    days = {}  # date -> {item: mid}
    h = old.get("history") or {}
    for i, d in enumerate(h.get("dates", [])):
        days[d] = {k: v[i] for k, v in h.get("items", {}).items() if i < len(v) and v[i] is not None}
    if old.get("date") and old.get("items"):
        days.setdefault(old["date"], {k: round((v["min"] + v["max"]) / 2) for k, v in old["items"].items()})
    days[date.isoformat()] = {k: round((v["min"] + v["max"]) / 2) for k, v in items.items()}
    keep = sorted(days)[-HISTORY_DAYS:]
    ids = sorted({k for d in keep for k in days[d]})
    return {"dates": keep, "items": {k: [days[d].get(k) for d in keep] for k in ids}}


def main():
    out = Path(sys.argv[1])
    page = Path(sys.argv[2]).read_text(encoding="utf-8") if len(sys.argv) > 2 else fetch()
    date, rows = parse(page)
    try:
        old = json.loads(out.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    if not rows:
        last = old.get("date")
        if not last or (date - datetime.date.fromisoformat(last)).days > STALE_DAYS:
            sys.exit(f"No prices for {date} and the last published day is {last}.")
        print(f"{date}: not posted yet, keeping the prices of {last}")
        return
    mapping = {}
    for line in MAP.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            name, item = line.split("|")
            mapping[norm(name)] = item.strip()

    items, unmapped = {}, []
    for name, unit, lo, hi, _avg in rows:
        item = mapping.get(norm(name))
        if not item:
            unmapped.append(name)
            continue
        u = UNITS.get(norm(unit))
        if not u:
            print(f"Skipping {name}: unknown unit {unit!r}")
            continue
        lo, hi = rupees(lo), rupees(hi)
        cur = items.get(item)
        if cur and cur["unit"] != u:
            print(f"Skipping {name}: unit {u} differs from {cur['unit']} for {item}")
            continue
        if cur:
            cur["min"], cur["max"] = min(cur["min"], lo), max(cur["max"], hi)
        else:
            items[item] = {"min": lo, "max": hi, "unit": u}
    for v in items.values():
        v["min"], v["max"] = round(v["min"]), round(v["max"])

    if len(items) < 20:
        sys.exit(f"Only {len(items)} items matched: check kalimati_map.txt.")
    data = {
        "market": "Kalimati",
        "city": "Kathmandu",
        "country": "NP",
        "kind": "wholesale",
        "currency": "NPR",
        "date": date.isoformat(),
        "items": dict(sorted(items.items())),
    }
    data["history"] = add_history(old, date, items)
    text = json.dumps({k: v for k, v in data.items() if k != "history"}, ensure_ascii=False, indent=1)
    # One line per item keeps the history small and readable.
    hist = data["history"]
    lines = [f' "dates": {json.dumps(hist["dates"])},', ' "items": {']
    lines += [f'  {json.dumps(k)}: {json.dumps(v)},' for k, v in hist["items"].items()]
    if hist["items"]:
        lines[-1] = lines[-1].rstrip(",")
    lines.append(" }")
    text = text[:-2] + ',\n "history": {\n' + "\n".join(" " + l for l in lines) + "\n }\n}"
    json.loads(text)  # never publish a broken file
    out.write_text(text + "\n", encoding="utf-8")
    print(f"{date}: {len(items)} items from {len(rows)} rows")
    if unmapped:
        print("Not in kalimati_map.txt (add them if FalFul has the item):", ", ".join(unmapped))


if __name__ == "__main__":
    main()
