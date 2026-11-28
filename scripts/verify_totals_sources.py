#!/usr/bin/env python3
"""Verify the two breakthrough totals sources.

A) theoddsgap.com CSV - free, no key. Does it have NBA TOTALS with opening+closing?
B) ESPN core API odds - does ESPN BET provide over/under lines?
"""
import csv
import io
import json
import sys
from collections import Counter, defaultdict

from curl_cffi import requests

H_BROWSER = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
}
ESPN_CORE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"


def check_oddsgap():
    print("########## A. theoddsgap.com CSV ##########")
    r = requests.get("https://theoddsgap.com/api/odds-history.csv",
                     params={"sport": "basketball_nba"},
                     headers=H_BROWSER, impersonate="chrome", timeout=60)
    print(f"  HTTP {r.status_code} bytes={len(r.content)}")
    if r.status_code != 200:
        print("  ", r.text[:200])
        return

    rows = list(csv.DictReader(io.StringIO(r.text)))
    print(f"  rows: {len(rows)}")
    print("  columns:", list(rows[0].keys()))

    markets = Counter(r.get("market") for r in rows)
    print("  markets:", dict(markets))

    # Focus on totals
    totals = [r for r in rows if r.get("market") == "total"]
    print(f"\n  --- TOTALS rows: {len(totals)} ---")
    if totals:
        print("  sample totals row:")
        for k, v in totals[0].items():
            print(f"    {k} = {v}")

        games = {r.get("game_id") for r in totals}
        print(f"  distinct games with totals: {len(games)}")
        books = Counter(r.get("book") for r in totals)
        print(f"  books: {dict(list(books.most_common(10)))}")

        # how many totals rows have BOTH earliest and close?
        both = [r for r in totals if r.get("earliest_american_odds") and r.get("close_american_odds")]
        print(f"  totals rows with BOTH earliest+close: {len(both)}")
        if both:
            print("  example:", {k: both[0][k] for k in
                                 ("away", "home", "market", "side", "line", "book",
                                  "earliest_american_odds", "close_american_odds",
                                  "movement_pp", "game_id") if k in both[0]})

        # date range
        times = sorted(r.get("commence_time") or "" for r in totals if r.get("commence_time"))
        if times:
            print(f"  commence_time range: {times[0]} .. {times[-1]}")

        # line movement distribution
        movs = [float(r["movement_pp"]) for r in totals
                if r.get("movement_pp") not in (None, "", "-")]
        if movs:
            movs.sort()
            print(f"  movement_pp: n={len(movs)} min={movs[0]} p50={movs[len(movs)//2]} max={movs[-1]}")

        # one full game
        gid = totals[0].get("game_id")
        one = [r for r in totals if r.get("game_id") == gid]
        print(f"\n  --- all rows for game {gid} ({one[0].get('away')} @ {one[0].get('home')}) ---")
        for row in one[:12]:
            print(f"    {row.get('market'):6} {row.get('side'):6} line={row.get('line')!s:6} "
                  f"book={row.get('book'):14} open={row.get('earliest_american_odds')!s:7} "
                  f"close={row.get('close_american_odds')!s:7} mov={row.get('movement_pp')}")


def check_espn_core():
    print("\n########## B. ESPN core API odds ##########")
    # first get today's events from core API
    r = requests.get(f"{ESPN_CORE}/events",
                     params={"limit": 30, "dates": "20261128"},
                     headers=H_BROWSER, impersonate="chrome", timeout=30)
    print(f"  core events HTTP {r.status_code} bytes={len(r.content)}")
    if r.status_code != 200:
        print("  ", r.text[:200])
        return
    d = r.json()
    items = d.get("items", [])
    print(f"  events: {len(items)}")
    if not items:
        print("  (no events today; trying without date filter)")
        r = requests.get(f"{ESPN_CORE}/events", params={"limit": 10},
                         headers=H_BROWSER, impersonate="chrome", timeout=30)
        items = r.json().get("items", [])
        print(f"  fallback events: {len(items)}")
    if not items:
        return

    for it in items[:2]:
        eid = it.get("id")
        comps = it.get("competitions", [])
        print(f"\n  event {eid}: {it.get('name')} | competitors? {len(comps)}")
        if not comps:
            continue
        cid = comps[0].get("id")
        # fetch odds for this competition
        r2 = requests.get(f"{ESPN_CORE}/events/{eid}/competitions/{cid}/odds",
                          headers=H_BROWSER, impersonate="chrome", timeout=30)
        print(f"    odds HTTP {r2.status_code} bytes={len(r2.content)}")
        if r2.status_code == 200:
            od = r2.json()
            print("    provider:", od.get("provider", {}).get("name"), "| id", od.get("provider", {}).get("id"))
            print("    details:", json.dumps(od.get("details"), ensure_ascii=False)[:700])
            for o in (od.get("items") or [])[:2]:
                print("    item:", json.dumps(o, ensure_ascii=False)[:400])


if __name__ == "__main__":
    check_oddsgap()
    check_espn_core()
    sys.exit(0)
