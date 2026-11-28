"""ESPN 采集器 —— 赛程 + 交叉校验 + **实时盘口备源**。

## 三个端点，注意 Host 不同

| 用途 | Host | 路径 |
|---|---|---|
| 赛程/比分 | `site.api.espn.com` | `/apis/site/v2/sports/basketball/nba/scoreboard` |
| 球队赛程 | `site.api.espn.com` | `/apis/site/v2/sports/basketball/nba/teams/{tricode}/schedule` |
| **实时盘口** | `sports.core.api.espn.com` | `/v2/sports/basketball/leagues/nba/events/{id}/competitions/{cid}/odds` |

**关键**：`site.api.espn.com` 的 scoreboard **完全没有 odds 字段**（实测确认，
`competitions` 的 keys 里没有 `odds`）。盘口只在 **core API** 上。

## core API 的盘口结构（实测）

```jsonc
{
  "items": [{
    "provider": {"id": "100", "name": "Draft Kings"},
    "overUnder": 221.5,        // 当前总分线
    "overOdds": -110.0,        // 当前大侧赔率（美式）
    "underOdds": -110.0,
    "open": {
      "over":   {"decimal": 1.9, "american": "-110"},
      "under":  {"decimal": 1.9, "american": "-110"},
      "total":  {"american": "232.5"}     // 开盘总分线
    },
    "close": { ... 同结构 ... },
    "current": { ... 同结构 ... }
  }]
}
```

**这是 ESPN 独有的价值**：`open.total` 给出**开盘总分线**，`close.total` 给出
**收盘总分线** —— 不用像 theoddsgap 那样去猜哪一列是「真开盘」。

## 赔率口径

`overOdds` / `underOdds` 是**美式**（-110），`open.over.decimal` 是**十进制**（1.9）。
本项目内部统一用**十进制**，所以优先取 `decimal`，没有再从 `american` 换算。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from backend.collectors.http import HttpClient
from backend.core.logging import get_logger
from backend.core.timeutil import optional_parse_iso

logger = get_logger(__name__)

SITE_BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
CORE_BASE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"


@dataclass(frozen=True)
class EspnGame:
    """一场比赛（ESPN 视角）。

    `espn_event_id` 是 ESPN 的 event id（形如 `401909326`），
    **不是** NBA 官方的 game_id（形如 `0022600064`）。
    两者的映射在 `collectors/backfill.py`（TASK 8）通过「日期 + 主队」完成。
    """

    espn_event_id: str
    competition_id: str
    name: str
    home_tricode: str
    away_tricode: str
    home_score: Optional[int]
    away_score: Optional[int]
    status: str
    commence_time: Optional[datetime]


@dataclass(frozen=True)
class EspnTotalLine:
    """core API 的一条大小分盘口（含 open / current / close 三态）。"""

    espn_event_id: str
    competition_id: str
    book: str
    # 当前
    line: Optional[float]
    over_odds: Optional[float]  # 十进制
    under_odds: Optional[float]  # 十进制
    # 开盘
    open_line: Optional[float]
    open_over_odds: Optional[float]
    open_under_odds: Optional[float]
    # 收盘
    close_line: Optional[float]
    close_over_odds: Optional[float]
    close_under_odds: Optional[float]


def _american_to_decimal(american: Any) -> Optional[float]:
    """美式赔率 -> 十进制。`-110` -> 1.909；`+130` -> 1.769。"""
    if american is None:
        return None
    try:
        value = float(american)
    except (TypeError, ValueError):
        return None
    if value == 0:
        return None
    if value > 0:
        return 1.0 + 100.0 / value
    return 1.0 + 100.0 / abs(value)


def _to_decimal(node: Any) -> Optional[float]:
    """从 ESPN 的赔率节点取十进制赔率。

    节点形如 `{"decimal": 1.9, "american": "-110"}`。
    优先用 `decimal`（已是十进制），没有再从 `american` 换算。
    """
    if not isinstance(node, dict):
        return None
    if node.get("decimal") is not None:
        try:
            return float(node["decimal"])
        except (TypeError, ValueError):
            pass
    return _american_to_decimal(node.get("american"))


def _to_line(node: Any) -> Optional[float]:
    """从 ESPN 的 total 节点取总分线。

    节点形如 `{"american": "232.5"}` —— 注意这里是**字符串**。
    """
    if not isinstance(node, dict):
        return None
    for key in ("american", "alternateDisplayValue", "displayValue"):
        value = node.get(key)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _int_or_none(value: Any) -> Optional[int]:
    try:
        if value is None or value == "":
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


class EspnCollector:
    """ESPN 采集器。"""

    name = "espn"

    def __init__(self, http: Optional[HttpClient] = None):
        self.http = http or HttpClient()

    # ── 赛程（site API）──────────────────────────────────

    def fetch_scoreboard(self, date: Optional[str] = None, limit: int = 100) -> list[dict[str, Any]]:
        """指定日期的赛程。date 格式 `YYYYMMDD`，None = 今天。"""
        params: dict[str, Any] = {"limit": limit}
        if date:
            params["dates"] = date
        payload = self.http.get_json(f"{SITE_BASE}/scoreboard", params=params)
        return list(payload.get("events") or [])

    def fetch_team_schedule(self, tricode: str, season: Optional[int] = None) -> list[dict[str, Any]]:
        """球队整个赛季的赛程。"""
        params: dict[str, Any] = {}
        if season:
            params["season"] = season
        url = f"{SITE_BASE}/teams/{tricode}/schedule"
        payload = self.http.get_json(url, params=params)
        return list(payload.get("events") or [])

    def parse_games(self, events: list[dict[str, Any]]) -> list[EspnGame]:
        """site API 的 events -> EspnGame 列表。"""
        games = []
        for event in events:
            competitions = event.get("competitions") or []
            if not competitions:
                continue
            comp = competitions[0]

            home = away = None
            for competitor in comp.get("competitors") or []:
                abbr = (
                    competitor.get("team", {}).get("abbreviation")
                    or competitor.get("team", {}).get("shortDisplayName")
                    or ""
                )
                score = competitor.get("score")
                if competitor.get("homeAway") == "home":
                    home = (abbr, score)
                else:
                    away = (abbr, score)

            if home is None or away is None:
                continue

            games.append(
                EspnGame(
                    espn_event_id=str(event.get("id")),
                    competition_id=str(comp.get("id") or event.get("id")),
                    name=event.get("name") or "",
                    home_tricode=home[0],
                    away_tricode=away[0],
                    home_score=_int_or_none(home[1]),
                    away_score=_int_or_none(away[1]),
                    status=((comp.get("status") or {}).get("type") or {}).get(
                        "state", "unknown"
                    ),
                    commence_time=optional_parse_iso(
                        comp.get("date") or event.get("date")
                    ),
                )
            )
        return games

    # ── 实时盘口（core API）──────────────────────────────

    def fetch_core_odds(self, event_id: str, competition_id: str) -> Optional[dict[str, Any]]:
        """core API 的盘口原始 JSON。没有盘口时返回 None。"""
        url = f"{CORE_BASE}/events/{event_id}/competitions/{competition_id}/odds"
        try:
            payload = self.http.get_json(url)
        except Exception as exc:  # noqa: BLE001
            logger.debug("core odds fetch failed for %s: %s", event_id, exc)
            return None
        return payload

    def parse_core_odds(
        self, event_id: str, competition_id: str, payload: dict[str, Any]
    ) -> list[EspnTotalLine]:
        """core API 盘口 JSON -> EspnTotalLine 列表（只保留有 total 的）。"""
        results = []
        for item in payload.get("items") or []:
            provider = item.get("provider") or {}
            book = provider.get("name") or provider.get("id") or ""

            open_node = item.get("open") or {}
            close_node = item.get("close") or {}
            current_node = item.get("current") or {}

            line = item.get("overUnder")
            if line is None:
                line = _to_line(current_node.get("total"))

            open_line = _to_line(open_node.get("total"))
            close_line = _to_line(close_node.get("total"))

            over_odds = _to_decimal(current_node.get("over")) or _to_decimal(
                open_node.get("over")
            )
            under_odds = _to_decimal(current_node.get("under")) or _to_decimal(
                open_node.get("under")
            )
            if over_odds is None and item.get("overOdds") is not None:
                over_odds = _american_to_decimal(item["overOdds"])
            if under_odds is None and item.get("underOdds") is not None:
                under_odds = _american_to_decimal(item["underOdds"])

            # 没有任何 total 信息 -> 不是大小分盘口，跳过
            if line is None and open_line is None and close_line is None:
                continue

            results.append(
                EspnTotalLine(
                    espn_event_id=str(event_id),
                    competition_id=str(competition_id),
                    book=book,
                    line=line,
                    over_odds=over_odds,
                    under_odds=under_odds,
                    open_line=open_line,
                    open_over_odds=_to_decimal(open_node.get("over")),
                    open_under_odds=_to_decimal(open_node.get("under")),
                    close_line=close_line,
                    close_over_odds=_to_decimal(close_node.get("over")),
                    close_under_odds=_to_decimal(close_node.get("under")),
                )
            )
        return results

    def fetch_totals(self, event_id: str, competition_id: str) -> list[EspnTotalLine]:
        """抓取并解析一场比赛的实时大小分盘口。"""
        payload = self.fetch_core_odds(event_id, competition_id)
        if not payload:
            return []
        return self.parse_core_odds(event_id, competition_id, payload)

    # ── 调度接口 ──────────────────────────────────────────

    def poll(self) -> dict[str, int]:
        """调度器接口：抓今日所有比赛的实时盘口。"""
        games = self.parse_games(self.fetch_scoreboard())
        lines = 0
        for game in games:
            try:
                lines += len(
                    self.fetch_totals(game.espn_event_id, game.competition_id)
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("espn odds failed for %s: %s", game.espn_event_id, exc)
        return {"games": len(games), "total_lines": lines}
