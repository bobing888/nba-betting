"""从数据库组装训练集（含球员特征）。

## 为什么需要这个模块

`build_training_set` 只认「games 列表」这个抽象 —— 每个比赛一项，
外加可选的 `player_stats`。

但真实数据在 DB 里，且**球员表现和比赛是两张表**。中间这层组装
（join + 按场次分组 + 挂到主客队）必须有人做 —— 否则每次调用方
都要重写一遍 join 逻辑（AGENTS.md 规则 3：新旧并存禁令）。

## 防前视

`build_training_set` 内部按日期推进，玩家历史同样只含**当前比赛之前**
的场次。所以这里只需要保证：

1. 球员表现按 `game_date` 正确关联到比赛（不是按插入顺序）
2. 一场比赛的所有球员行都归到同一场（不能漏、不能重）
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.logging import get_logger
from backend.models.game import Game, Team
from backend.models.player import PlayerGameStat
from backend.models.totals import TotalLine

logger = get_logger(__name__)


@dataclass
class PlayerStatRow:
    """球员单场表现的轻量视图（供 `build_training_set` 消费）。"""

    person_id: int
    team: str
    points: int
    minutes: float
    starter: bool
    rebounds_total: int
    assists: int
    turnovers: int
    field_goals_attempted: int
    free_throws_attempted: int


def load_player_stats_by_game(session: Session) -> dict[str, list[PlayerStatRow]]:
    """把 `player_game_stat` 按场次组装好。

    每场分为主客两组 —— 用 `player_game_stat.team_id` 匹配
    `game.home_team_id / away_team_id`。

    Args:
        session: 数据库会话。

    Returns:
        game_id -> 该场球员表现列表（主队在前）。
    """
    games = session.execute(
        select(Game.game_id, Game.home_team_id, Game.away_team_id)
    ).all()
    home_of = {g.game_id: g.home_team_id for g in games}

    tricode_of = {
        t.team_id: t.tricode
        for t in session.execute(select(Team.team_id, Team.tricode)).all()
    }

    rows = session.execute(
        select(
            PlayerGameStat.game_id,
            PlayerGameStat.person_id,
            PlayerGameStat.team_id,
            PlayerGameStat.points,
            PlayerGameStat.minutes,
            PlayerGameStat.starter,
            PlayerGameStat.rebounds_total,
            PlayerGameStat.assists,
            PlayerGameStat.turnovers,
            PlayerGameStat.field_goals_attempted,
            PlayerGameStat.free_throws_attempted,
        )
    ).all()

    out: dict[str, list[PlayerStatRow]] = {}
    for row in rows:
        (
            game_id, person_id, team_id, points, minutes, starter,
            rebounds, assists, turnovers, fga, fta,
        ) = row

        tricode = tricode_of.get(team_id)
        if tricode is None:
            # team_id 为空或对不上 —— 这行没法归属，跳过
            continue

        out.setdefault(game_id, []).append(
            PlayerStatRow(
                person_id=person_id,
                team=tricode,
                points=points or 0,
                minutes=minutes or 0.0,
                starter=bool(starter),
                rebounds_total=rebounds or 0,
                assists=assists or 0,
                turnovers=turnovers or 0,
                field_goals_attempted=fga or 0,
                free_throws_attempted=fta or 0,
            )
        )

    # 主队排前面（稳定顺序，避免训练/推理顺序不一致）
    for game_id, rows_list in out.items():
        home_tricode = tricode_of.get(home_of.get(game_id))
        rows_list.sort(key=lambda r: (r.team != home_tricode, r.person_id))

    return out


def load_games_for_training(
    session: Session,
    include_player_stats: bool = True,
    start_date: Optional[date] = None,
) -> list[dict[str, Any]]:
    """从 DB 读出训练用的 games 列表。

    每项包含 `build_training_set` 需要的全部字段，外加可选的
    `player_stats`（球员表现列表）。

    盘口特征来自 `total_line` 表 —— 每场每 book 取共识线，
    与 `OddsGapCollector.snapshot_rows` 的聚合口径一致（不重造第二套）。

    Args:
        session: 数据库会话。
        include_player_stats: 是否挂上球员表现。
        start_date: 只取这个日期之后的比赛。

    Returns:
        games 列表（按日期升序）。
    """
    games = session.execute(
        select(
            Game.game_id,
            Game.game_date,
            Game.home_team_id,
            Game.away_team_id,
            Game.home_score,
            Game.away_score,
        )
    ).all()

    tricode_of = {
        t.team_id: t.tricode
        for t in session.execute(select(Team.team_id, Team.tricode)).all()
    }

    consensus = _consensus_lines(session)
    player_stats = load_player_stats_by_game(session) if include_player_stats else {}

    out: list[dict[str, Any]] = []
    for game_id, game_date, home_id, away_id, home_score, away_score in games:
        if start_date is not None and game_date < start_date:
            continue

        home = tricode_of.get(home_id)
        away = tricode_of.get(away_id)
        if not home or not away:
            continue

        line_info = consensus.get(game_id, {})
        total = (
            home_score + away_score
            if home_score is not None and away_score is not None
            else None
        )

        item: dict[str, Any] = {
            "game_id": game_id,
            "game_date": game_date,
            "home_team": home,
            "away_team": away,
            "home_score": home_score,
            "away_score": away_score,
            "close_total": line_info.get("close_total"),
            "open_total": line_info.get("open_total"),
            "close_over_prob": line_info.get("close_over_prob"),
            "pinnacle_line": line_info.get("pinnacle_line"),
            "n_books": line_info.get("n_books", 0),
            "overtime": bool(total and total > 240),
        }

        if include_player_stats:
            item["player_stats"] = player_stats.get(game_id, [])

        out.append(item)

    out.sort(key=lambda g: g["game_date"])
    return out


def _consensus_lines(session: Session) -> dict[str, dict[str, Any]]:
    """每场比赛的盘口聚合特征。

    ## 为什么每 book 取共识线

    theoddsgap 同一场同一公司有多条线（218.5 / 219.5 / 220.5），
    `total_line` 是**每条线一行**的明细表，所以聚合在这里做。

    取该场**出现次数最多的线**（市场主流定价），并列时取更小的（保守）。
    与 `OddsGapCollector.snapshot_rows` 的 `_consensus_per_book` 同一口径。
    """
    from collections import Counter

    rows = session.execute(
        select(
            TotalLine.game_id,
            TotalLine.book,
            TotalLine.line,
            TotalLine.side,
            TotalLine.pinnacle_open_line,
        )
    ).all()

    # game_id -> book -> [line, ...]
    per_game_book: dict[str, dict[str, list[float]]] = {}
    for game_id, book, line, side, _pinnacle_open in rows:
        if side != "over" or line is None:
            continue
        per_game_book.setdefault(game_id, {}).setdefault(book, []).append(line)

    out: dict[str, dict[str, Any]] = {}
    for game_id, books in per_game_book.items():
        all_lines = [line for lines in books.values() for line in lines]
        if not all_lines:
            continue

        counter = Counter(all_lines)
        consensus_line = min(counter.items(), key=lambda kv: (-kv[1], kv[0]))[0]

        # 锐盘线（Pinnacle）
        pinnacle = None
        for book, lines in books.items():
            if "pinnacle" in book.lower() and lines:
                pinnacle = min(
                    Counter(lines).items(), key=lambda kv: (-kv[1], kv[0])
                )[0]
                break

        out[game_id] = {
            "close_total": consensus_line,
            "open_total": pinnacle if pinnacle is not None else consensus_line,
            "close_over_prob": None,  # 盘口表没有去水概率
            "pinnacle_line": pinnacle,
            "n_books": len(books),
        }

    return out
