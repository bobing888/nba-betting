#!/usr/bin/env python3
"""Final verification of every data-source claim in the design docs.

Re-runs the critical assertions so the docs' claims are backed by fresh evidence.
"""
import csv
import io
import json
import sys
from collections import Counter

from curl_cffi import requests

H = {
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}
CDN = "https://cdn.nba.com/static/json/liveData"

PASS, FAIL = [], []


def check(label, cond, detail=""):
    (PASS if cond else FAIL).append(label)
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""))


def main() -> int:
    print("########## A. theoddsgap: totals 主源 ##########")
    r = requests.get("https://theoddsgap.com/api/odds-history.csv",
                     params={"sport": "basketball_nba"},
                     impersonate="chrome", timeout=60,
                     headers={"User-Agent": H["User-Agent"]})
    check("theoddsgap HTTP 200", r.status_code == 200, f"HTTP {r.status_code}")
    rows = list(csv.DictReader(io.StringIO(r.text)))
    tot = [x for x in rows if x["market"] == "total"]
    check("totals 行存在", len(tot) > 0, f"{len(tot)} rows")
    check("totals 行数 > 5000", len(tot) > 5000, str(len(tot)))
    check("覆盖场次 > 30", len({x['game_id'] for x in tot}) > 30,
          f"{len({x['game_id'] for x in tot})} games")
    books = {x["book"] for x in tot}
    check("博彩公司 > 10 家", len(books) > 10, f"{len(books)} books")
    check("含 pinnacle", "pinnacle" in books)
    check("over/under 双侧", {"over", "under"} <= {x["side"] for x in tot})
    check("含 Pinnacle 开盘基准", all(x.get("pinn_open_line") for x in tot[:50]))
    check("open+close 齐全", all(x.get("earliest_american_odds") and x.get("close_american_odds")
                                for x in tot))
    # line movement actually varies
    movs = {x["movement_pp"] for x in tot}
    check("movement 有多种取值", len(movs) > 5, f"{len(movs)} distinct")
    # totals lines are plausible
    lines = [float(x["line"]) for x in tot if x.get("line")]
    check("总分线在合理区间 (180-280)", all(180 <= v <= 280 for v in lines),
          f"min={min(lines)} max={max(lines)}")

    print("\n########## B. NBA CDN: 比分 + boxscore ##########")
    for name, url in [
        ("scoreboard", f"{CDN}/scoreboard/todaysScoreboard_00.json"),
        ("boxscore (历史)", f"{CDN}/boxscore/boxscore_0022500001.json"),
        ("playbyplay (历史)", f"{CDN}/playbyplay/playbyplay_0022500001.json"),
    ]:
        rr = requests.get(url, headers=H, impersonate="chrome", timeout=30)
        check(f"CDN {name} HTTP 200", rr.status_code == 200, f"HTTP {rr.status_code}")

    rr = requests.get(f"{CDN}/boxscore/boxscore_0022500001.json", headers=H,
                      impersonate="chrome", timeout=30)
    g = rr.json()["game"]
    players = g.get("homeTeam", {}).get("players", [])
    check("boxscore 含球员级数据", len(players) > 10, f"{len(players)} players")
    stats = players[0].get("statistics", {})
    need = {"points", "fieldGoalsAttempted", "minutes", "assists",
            "reboundsTotal", "turnovers", "threePointersAttempted", "freeThrowsMade"}
    check("球员统计字段完整", need <= set(stats),
          f"缺 {sorted(need - set(stats))}" if not need <= set(stats) else f"{len(stats)} fields")
    # 额外确认：分节得分、二次进攻、快攻等剧本相关字段存在
    bonus = {"pointsInThePaint", "pointsSecondChance", "pointsFastBreak",
             "plusMinusPoints", "reboundsOffensive"}
    check("剧本相关字段存在", bonus <= set(stats),
          f"缺 {sorted(bonus - set(stats))}" if not bonus <= set(stats) else "5/5")

    print("\n########## C. CDN 盘口确实没有 totals（文档论断） ##########")
    rr = requests.get(f"{CDN}/odds/odds_todaysGames.json", headers=H,
                      impersonate="chrome", timeout=30)
    if rr.status_code == 200:
        names = {m.get("name") for gm in rr.json().get("games", []) for m in gm.get("markets", [])}
        check("CDN 盘口无 total 市场", "total" not in names and "totals" not in names,
              f"markets={names}")
        check("CDN 盘口有 spread（印证原判断）", "spread" in names)

    print("\n########## D. 普通 requests 被 403（文档论断） ##########")
    import urllib.request
    req = urllib.request.Request(
        f"{CDN}/scoreboard/todaysScoreboard_00.json",
        headers={"User-Agent": H["User-Agent"], "Referer": "https://www.nba.com/"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            check("普通 urllib 被拒（预期 403）", False, f"意外 HTTP {resp.status}")
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "code", None)
        check("普通 urllib 被拒（预期 403）", code == 403, f"{type(exc).__name__} code={code}")

    print("\n########## E. ESPN: 赛程 + 无 site 盘口 ##########")
    E = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
    rr = requests.get(f"{E}/teams/okc/schedule", params={"season": 2025},
                      headers=H, impersonate="chrome", timeout=30)
    check("ESPN 单队赛程 HTTP 200", rr.status_code == 200)
    if rr.status_code == 200:
        evs = rr.json().get("events", [])
        check("ESPN 单队 >= 70 场", len(evs) >= 70, f"{len(evs)} events")
    rr = requests.get(f"{E}/scoreboard", params={"dates": "20250115", "limit": 5},
                      headers=H, impersonate="chrome", timeout=30)
    if rr.status_code == 200:
        evs = rr.json().get("events", [])
        has_odds = any(e["competitions"][0].get("odds") for e in evs)
        check("ESPN site API 无盘口（文档论断）", not has_odds)

    print("\n########## F. stats.nba.com 不可用（文档论断） ##########")
    rr = requests.get("https://stats.nba.com/stats/boxscoretraditionalv3",
                      params={"GameID": "0022500001", "LeagueID": "00"},
                      headers={**H, "x-nba-stats-origin": "stats", "x-nba-stats-token": "true"},
                      impersonate="chrome", timeout=30)
    is_json = rr.text.strip().startswith("{")
    check("stats.nba.com 返回非 JSON", not is_json, f"HTTP {rr.status_code} "
          f"first={rr.text.strip()[:40]!r}")

    print("\n" + "=" * 60)
    print(f"RESULT: {len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("FAILED:")
        for f in FAIL:
            print(f"  - {f}")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
