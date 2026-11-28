"""NBA CDN 采集器 —— 比分 / boxscore / playbyplay。

## 端点

```
{base}/scoreboard/todaysScoreboard_00.json     今日赛程 + 比分
{base}/boxscore/boxscore_{gameId}.json          单场 boxscore
{base}/playbyplay/playbyplay_{gameId}.json      单场逐回合
```

## 不做盘口

CDN 的 `odds/odds_todaysGames.json` 只有 `2way`（胜负）和 `spread`（让分），
**没有 totals**（已实测）。本项目只做大小分，所以盘口由 theoddsgap 负责，
CDN 的盘口端点**不使用**。

## boxscore 的 minutes 字段

CDN 给两个：
- `minutes` = `"PT45M15.10S"` —— 含小数秒（会超过 48 分钟，因为这是累加值）
- `minutesCalculated` = `"PT45M"` —— 规整过的，更适合算上场时间

**优先用 `minutesCalculated`**，缺失时回退到 `minutes`。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from backend.collectors.base import BoxScore, GameSummary, PlayerStat, TeamBoxScore
from backend.collectors.http import HttpClient
from backend.core.logging import get_logger
from backend.core.timeutil import optional_parse_iso

logger = get_logger(__name__)

CDN_BASE = "https://cdn.nba.com/static/json/liveData"

_ISO_DURATION = re.compile(
    r"^PT(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>[\d.]+)S)?$"
)

# gameStatus -> 我们的 status 词表
_STATUS_MAP = {
    1: "scheduled",
    2: "live",
    3: "final",
    4: "final",  # 已取消/超时 —— 当作已结束处理
}


def parse_iso_duration_seconds(value: Optional[str]) -> Optional[float]:
    """ISO8601 时长 -> 秒。

    `PT45M15.10S` -> 2715.1 秒

    None / 空串 / 非法格式都返回 None（不抛异常）——
    上游偶尔会给空字符串。
    """
    if not value:
        return None
    match = _ISO_DURATION.match(value.strip())
    if not match:
        return None
    hours = float(match.group("h") or 0)
    minutes = float(match.group("m") or 0)
    seconds = float(match.group("s") or 0)
    return hours * 3600 + minutes * 60 + seconds


def _int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _bool(value: Any) -> bool:
    """CDN 的布尔字段是**字符串** '1' / '0'，不是真正的 bool。

    ⚠️ `bool("0")` 是 **True**（非空字符串），直接用 bool() 会把所有球员
    都标成首发 —— 实测踩过这个坑。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip() in ("1", "true", "True")
    if isinstance(value, (int, float)):
        return value != 0
    return False


def _periods(team_data: dict[str, Any]) -> tuple[tuple[int, int], ...]:
    """分节比分 -> ((1, 27), (2, 24), ...)

    注意：**加时赛的 period 会继续往后数**。
    实测 2025-10-21 OKC@IND 是双加时 -> 6 个 period（后两个 periodType=OVERTIME）。
    所以这里保留全部 period，**不截断到 4 个** ——
    总分模型必须把加时算进去。
    """
    result = []
    for period in team_data.get("periods") or []:
        result.append((_int(period.get("period")), _int(period.get("score"))))
    return tuple(result)


class NbaCdnCollector:
    """NBA 官方 CDN 采集器。"""

    name = "nba_cdn"

    def __init__(self, http: Optional[HttpClient] = None):
        self.http = http or HttpClient()

    # ── 端点 ──────────────────────────────────────────────

    def fetch_scoreboard(self) -> list[dict[str, Any]]:
        """今日赛程 + 比分。返回原始 JSON 列表。"""
        url = f"{CDN_BASE}/scoreboard/todaysScoreboard_00.json"
        payload = self.http.get_json(url)
        games = payload.get("scoreboard", {}).get("games", [])
        return list(games)

    def fetch_boxscore_json(self, game_id: str) -> dict[str, Any]:
        """单场 boxscore 原始 JSON。"""
        url = f"{CDN_BASE}/boxscore/boxscore_{game_id}.json"
        return self.http.get_json(url)

    def fetch_playbyplay(self, game_id: str) -> list[dict[str, Any]]:
        """单场逐回合记录。"""
        url = f"{CDN_BASE}/playbyplay/playbyplay_{game_id}.json"
        payload = self.http.get_json(url)
        return list(payload.get("game", {}).get("actions") or [])

    # ── 解析 ──────────────────────────────────────────────

    def parse_scoreboard(self, games: list[dict[str, Any]]) -> list[GameSummary]:
        """scoreboard 原始数据 -> GameSummary 列表。"""
        summaries = []
        for game in games:
            home = game.get("homeTeam") or {}
            away = game.get("awayTeam") or {}
            summaries.append(
                GameSummary(
                    game_id=str(game.get("gameId")),
                    home_team_id=_int(home.get("teamId")),
                    away_team_id=_int(away.get("teamId")),
                    home_tricode=home.get("teamTricode") or "",
                    away_tricode=away.get("teamTricode") or "",
                    home_score=_int(home.get("score")) if home.get("score") is not None else None,
                    away_score=_int(away.get("score")) if away.get("score") is not None else None,
                    status=_STATUS_MAP.get(_int(game.get("gameStatus")), "unknown"),
                    commence_time=optional_parse_iso(game.get("gameTimeUTC")),
                    periods=tuple(
                        (_int(p.get("period")), _int(p.get("score")))
                        for p in (home.get("periods") or [])
                    ),
                )
            )
        return summaries

    def _parse_players(self, team_data: dict[str, Any]) -> tuple[PlayerStat, ...]:
        """一支球队的球员统计。"""
        team_id = _int(team_data.get("teamId"))
        players = []
        for entry in team_data.get("players") or []:
            stats = entry.get("statistics") or {}
            if not stats:
                # 没上场（DNP）的球员没有 statistics
                continue

            # 优先 minutesCalculated（规整值），回退 minutes
            seconds = parse_iso_duration_seconds(stats.get("minutesCalculated"))
            if seconds is None:
                seconds = parse_iso_duration_seconds(stats.get("minutes"))

            players.append(
                PlayerStat(
                    person_id=_int(entry.get("personId")),
                    team_id=team_id,
                    first_name=entry.get("firstName") or "",
                    last_name=entry.get("familyName") or "",
                    minutes=round((seconds or 0.0) / 60.0, 4),
                    points=_int(stats.get("points")),
                    field_goals_attempted=_int(stats.get("fieldGoalsAttempted")),
                    field_goals_made=_int(stats.get("fieldGoalsMade")),
                    three_pointers_attempted=_int(stats.get("threePointersAttempted")),
                    three_pointers_made=_int(stats.get("threePointersMade")),
                    free_throws_attempted=_int(stats.get("freeThrowsAttempted")),
                    free_throws_made=_int(stats.get("freeThrowsMade")),
                    assists=_int(stats.get("assists")),
                    rebounds_total=_int(stats.get("reboundsTotal")),
                    rebounds_offensive=_int(stats.get("reboundsOffensive")),
                    turnovers=_int(stats.get("turnovers")),
                    steals=_int(stats.get("steals")),
                    blocks=_int(stats.get("blocks")),
                    plus_minus=_float(stats.get("plusMinusPoints")),
                    starter=_bool(entry.get("starter")),
                    points_in_paint=_int(stats.get("pointsInThePaint")),
                    points_second_chance=_int(stats.get("pointsSecondChance")),
                    points_fast_break=_int(stats.get("pointsFastBreak")),
                )
            )
        return tuple(players)

    def parse_boxscore(self, payload: dict[str, Any]) -> BoxScore:
        """boxscore 原始 JSON -> BoxScore。"""
        game = payload.get("game") or {}
        home_data = game.get("homeTeam") or {}
        away_data = game.get("awayTeam") or {}

        return BoxScore(
            game_id=str(game.get("gameId")),
            home=TeamBoxScore(
                team_id=_int(home_data.get("teamId")),
                tricode=home_data.get("teamTricode") or "",
                score=_int(home_data.get("score")),
                periods=_periods(home_data),
            ),
            away=TeamBoxScore(
                team_id=_int(away_data.get("teamId")),
                tricode=away_data.get("teamTricode") or "",
                score=_int(away_data.get("score")),
                periods=_periods(away_data),
            ),
            home_players=self._parse_players(home_data),
            away_players=self._parse_players(away_data),
            status=_STATUS_MAP.get(_int(game.get("gameStatus")), "unknown"),
            commence_time=optional_parse_iso(game.get("gameTimeUTC")),
        )

    def fetch_boxscore(self, game_id: str) -> BoxScore:
        """抓取并解析单场 boxscore。"""
        return self.parse_boxscore(self.fetch_boxscore_json(game_id))

    # ── 调度接口 ──────────────────────────────────────────

    def poll(self) -> dict[str, int]:
        """调度器调用：抓今日所有比赛的 boxscore。"""
        summaries = self.parse_scoreboard(self.fetch_scoreboard())
        boxes = 0
        for summary in summaries:
            try:
                self.fetch_boxscore(summary.game_id)
                boxes += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("boxscore fetch failed for %s: %s",
                               summary.game_id, exc)
        return {"games": len(summaries), "boxscores": boxes}
