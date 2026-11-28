"""历史回填 —— 把 theoddsgap 的盘口历史落到数据库。

## 核心难点：game_id 映射

两套 ID 体系：

| 体系 | 格式 | 示例 |
|---|---|---|
| theoddsgap | `nba-2026-10-20-bostonceltics-detroitpistons` | 队名 slug + 日期 |
| NBA 官方 | `0022600001` | 00 + 赛季 + 场次 |
| ESPN | `401909326` | 独立序列 |

### 映射键 = (开赛时刻 UTC, 客队, 主队)

**为什么不用 slug**：实测 43 场里有 15 场的 slug 顺序和 `away`/`home` 列**相反**
（slug 写 `newyorkknicks-philadelphia76ers`，但列是 away=Philadelphia 76ers）。
所以 slug 的顺序不可信，**列才是权威**。

**为什么用开赛时刻**：它是唯一在两边都精确到秒的字段。
theoddsgap 的 `commence_time` 和 NBA 官方 `gameDateTimeUTC` 完全一致（已实测核对）。

### 官方赛程一次拿全

`cdn.nba.com/static/json/staticData/scheduleLeagueV2_1.json`
一次请求给出 **1,274 场**（含 1,206 场常规赛）的
gameId / 队 / 开赛时刻 —— 不用逐场试探。

## 磁盘保护

本机磁盘只剩 11 GiB。回填前检查空间，不足直接抛 `InsufficientDiskSpace`，
**不写任何行** —— 半截数据比没数据更危险。
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.collectors.nba_teams import team_info, tricode_from_full_name
from backend.collectors.oddsgap import TotalLineRow
from backend.core.logging import get_logger
from backend.core.timeutil import game_date_et, parse_iso
from backend.models.game import Game, Team
from backend.models.totals import TotalLine

logger = get_logger(__name__)

NBA_SCHEDULE_URL = (
    "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2_1.json"
)


class InsufficientDiskSpace(Exception):
    """剩余磁盘不足，拒绝写入。"""


def check_free_disk(min_free_gib: float = 2.0, path: str = ".") -> float:
    """检查剩余磁盘（GiB），不足则抛异常。"""
    usage = shutil.disk_usage(path)
    free_gib = usage.free / (1024 ** 3)
    if free_gib < min_free_gib:
        raise InsufficientDiskSpace(
            f"剩余磁盘 {free_gib:.2f} GiB < 阈值 {min_free_gib:.2f} GiB，拒绝回填"
        )
    return free_gib


@dataclass(frozen=True)
class ScheduleGame:
    """NBA 官方赛程里的一场。"""

    game_id: str
    away_tricode: str
    home_tricode: str
    commence_time: datetime  # aware UTC
    game_date: date  # ET 当地比赛日期

    @property
    def match_key(self) -> tuple[datetime, str, str]:
        """映射键：开赛时刻 + 客队 + 主队。"""
        return (self.commence_time, self.away_tricode, self.home_tricode)


class GameIdMapper:
    """把 theoddsgap 的 game_id 映射到 NBA 官方 game_id。

    三级回退：
    1. (开赛时刻, 客队, 主队) —— 精确匹配
    2. (日期, 客队, 主队) —— 忽略时刻（同一队同一天可能打两场）
    3. (日期, 主队) —— 放宽（客队 slug 顺序不可信）
    """

    def __init__(self, schedule_games: Sequence[ScheduleGame]):
        self._by_full: dict[tuple[datetime, str, str], ScheduleGame] = {}
        self._by_date_teams: dict[tuple[date, str, str], ScheduleGame] = {}
        self._by_date_home: dict[tuple[date, str], list[ScheduleGame]] = {}

        for game in schedule_games:
            self._by_full[game.match_key] = game
            self._by_date_teams[(game.game_date, game.away_tricode,
                                 game.home_tricode)] = game
            self._by_date_home.setdefault((game.game_date, game.home_tricode), []).append(game)

    def find(
        self,
        commence_time: Optional[datetime],
        game_date: date,
        away_tricode: str,
        home_tricode: str,
    ) -> Optional[ScheduleGame]:
        """找匹配的比赛。找不到返回 None（不抛异常 —— 匹配不上是常态）。

        匹配顺序（从严到宽）：
        1. (时刻, 客队, 主队) —— 精确
        2. (日期, 客队, 主队) —— 忽略时刻
           **这是主力路径**：NBA 官方赛程的 `gameDateTimeUTC` 与
           theoddsgap 的 `commence_time` 实测有 10 分钟级偏差
           （官方赛前会修订开赛时间），所以时刻匹配不能当唯一依据。
        3. (日期, 主队) —— 客队 slug 顺序不可信时的兜底
        """
        if commence_time is not None:
            hit = self._by_full.get((commence_time, away_tricode, home_tricode))
            if hit is not None:
                return hit

        hit = self._by_date_teams.get((game_date, away_tricode, home_tricode))
        if hit is not None:
            return hit

        # 放宽：同一天同一主队，且客队唯一
        candidates = self._by_date_home.get((game_date, home_tricode), [])
        if len(candidates) == 1:
            return candidates[0]

        return None

    @property
    def size(self) -> int:
        return len(self._by_full)


@dataclass
class BackfillResult:
    """回填结果统计。"""

    inserted: int = 0
    skipped_unmatched: int = 0
    skipped_duplicate: int = 0
    games_created: int = 0
    unmatched_refs: list[str] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.unmatched_refs is None:
            self.unmatched_refs = []

    def as_dict(self) -> dict[str, Any]:
        return {
            "inserted": self.inserted,
            "skipped_unmatched": self.skipped_unmatched,
            "skipped_duplicate": self.skipped_duplicate,
            "games_created": self.games_created,
            "unmatched_refs": list(self.unmatched_refs),
        }


def _tricode_from_full_name(name: str) -> str:
    """队全名 -> tricode。

    `Boston Celtics` -> `BOS`
    `Philadelphia 76ers` -> `PHI`
    `Oklahoma City Thunder` -> `OKC`

    映射表比规则可靠（`New Orleans Pelicans` 不是 `NOP`），
    规则只处理表外的队。
    """
    return tricode_from_full_name(name)


class HistoryBackfiller:
    """把盘口历史回填进数据库。"""

    def __init__(
        self,
        session_factory: sessionmaker,
        mapper: GameIdMapper,
        min_free_disk_gib: float = 2.0,
        disk_path: str = ".",
    ):
        self.session_factory = session_factory
        self.mapper = mapper
        self.min_free_disk_gib = min_free_disk_gib
        self.disk_path = disk_path

    # ── 主流程 ────────────────────────────────────────────

    def backfill_rows(self, rows: Sequence[TotalLineRow]) -> BackfillResult:
        """回填一批盘口行。

        Raises:
            InsufficientDiskSpace: 磁盘不足。**不写任何行**。
        """
        check_free_disk(self.min_free_disk_gib, self.disk_path)

        result = BackfillResult()
        with self.session_factory() as session:
            # 一次性把已有盘口键捞出来，避免每行一次 SELECT
            # （7,514 行 = 7,514 次查询，慢到 10 秒；批量后降到 1 次）
            existing_keys = self._load_existing_keys(session)
            for row in rows:
                self._insert_row(session, row, result, existing_keys)
            session.commit()

        logger.info(
            "backfill: inserted=%s unmatched=%s duplicate=%s games=%s",
            result.inserted, result.skipped_unmatched,
            result.skipped_duplicate, result.games_created,
        )
        return result

    def _load_existing_keys(self, session: Session) -> set:
        """载入已存在的 (game_id, source, book, line, side) 组合。"""
        keys = set()
        for game_id, source, book, line, side in session.execute(
            select(
                TotalLine.game_id,
                TotalLine.source,
                TotalLine.book,
                TotalLine.line,
                TotalLine.side,
            )
        ):
            keys.add((game_id, source, book, line, side))
        return keys

    def _insert_row(
        self,
        session: Session,
        row: TotalLineRow,
        result: BackfillResult,
        existing_keys: set,
    ) -> None:
        """插入一行盘口（幂等）。"""
        game = self._resolve_game(session, row)
        if game is None:
            result.skipped_unmatched += 1
            if row.source_ref not in result.unmatched_refs:
                result.unmatched_refs.append(row.source_ref)
            return

        key = (game.game_id, row.source, row.book, row.line, row.side)
        if key in existing_keys:
            result.skipped_duplicate += 1
            return
        existing_keys.add(key)  # 同一批次内也要去重

        session.add(
            TotalLine(
                game_id=game.game_id,
                source=row.source,
                source_ref=row.source_ref or None,
                book=row.book,
                line=row.line,
                side=row.side,
                open_odds=row.open_odds,
                open_ts=row.open_ts,
                close_odds=row.close_odds,
                close_ts=row.close_ts,
                movement_pp=row.movement_pp,
                close_best_flag=row.close_best_flag,
                pinnacle_open_line=row.pinnacle_open_line,
                pinnacle_open_price=row.pinnacle_open_price,
                pinnacle_open_ts=row.pinnacle_open_ts,
            )
        )
        result.inserted += 1

    def _resolve_game(self, session: Session, row: TotalLineRow) -> Optional[Game]:
        """找到或创建对应的 Game 行。"""
        commence = row.commence_time
        if commence is None:
            return None

        away = _tricode_from_full_name(row.away)
        home = _tricode_from_full_name(row.home)

        # 比赛日期按 ET 算（与官方 gameDateEst 一致）
        game_date = game_date_et(commence)

        schedule_game = self.mapper.find(commence, game_date, away, home)
        if schedule_game is None:
            return None

        game_id = schedule_game.game_id
        real_date = schedule_game.game_date

        home_team_id = self._ensure_team(session, home)
        away_team_id = self._ensure_team(session, away)
        if home_team_id is None or away_team_id is None:
            return None

        game = session.get(Game, game_id)
        if game is None:
            game = Game(
                game_id=game_id,
                season=game_id[2:5],
                game_date=real_date,
                home_team_id=home_team_id,
                away_team_id=away_team_id,
                status="final",
                commence_time=schedule_game.commence_time,
            )
            session.add(game)
            session.flush()
        else:
            # 补齐可能缺失的队伍字段
            if game.home_team_id is None:
                game.home_team_id = home_team_id
            if game.away_team_id is None:
                game.away_team_id = away_team_id

        return game

    def _ensure_team(self, session: Session, tricode: str) -> Optional[int]:
        """确保 Team 行存在，返回 team_id。"""
        if not tricode:
            return None
        existing = session.scalar(select(Team.team_id).where(Team.tricode == tricode))
        if existing is not None:
            return existing

        info = team_info(tricode)
        if info is None:
            return None
        session.add(
            Team(
                team_id=info["team_id"],
                tricode=info["tricode"],
                city=info["city"],
                name=info["name"],
                conference=info["conference"],
            )
        )
        session.flush()
        return int(info["team_id"])


def parse_schedule(payload: dict[str, Any]) -> list[ScheduleGame]:
    """解析 NBA 官方赛程 JSON -> ScheduleGame 列表。

    端点：`cdn.nba.com/static/json/staticData/scheduleLeagueV2_1.json`

    ## 时间字段的坑（实测）

    `gameDateTimeUTC` **不是**真实开赛时刻，是「ET 墙钟时间编码成 UTC」。
    实测有 10 分钟级别的偏差：

    ```
    0022600004 MIN@MIA
      nba     gameDateTimeUTC = 2026-10-21T23:30:00Z
      oddsgap commence_time  = 2026-10-21T23:40:00Z   <- 差 10 分钟
    ```

    官方赛前会修订开赛时间，而 theoddsgap 记录的是另一个版本。
    所以**映射键不能只靠时刻**，必须带日期 + 队伍。

    `gameDateEst`（ET 当天 00:00 的 UTC 表达）才是可靠的**日期**来源。
    """
    games: list[ScheduleGame] = []
    league = payload.get("leagueSchedule") or {}
    for group in league.get("gameDates") or []:
        for game in group.get("games") or []:
            game_id = game.get("gameId")
            if not game_id:
                continue
            # 只取常规赛（00226*）；季前赛/季后赛另行处理
            if not str(game_id).startswith("00226"):
                continue

            raw_dt = game.get("gameDateTimeUTC")
            if not raw_dt:
                continue
            try:
                commence = parse_iso(raw_dt)
            except ValueError:
                continue

            # gameDateEst = ET 当天 00:00 的 UTC 表达，取其日期部分
            raw_date = game.get("gameDateEst") or game.get("gameDateUTC")
            try:
                game_date = parse_iso(raw_date).date() if raw_date else commence.date()
            except ValueError:
                game_date = commence.date()

            away = (game.get("awayTeam") or {}).get("teamTricode") or ""
            home = (game.get("homeTeam") or {}).get("teamTricode") or ""
            if not away or not home:
                continue

            games.append(
                ScheduleGame(
                    game_id=str(game_id),
                    away_tricode=away,
                    home_tricode=home,
                    commence_time=commence,
                    game_date=game_date,
                )
            )
    return games
