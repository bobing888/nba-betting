"""采集器公共契约。

所有采集器输出**不可变 dataclass**，而不是裸 dict —— 这样解析逻辑有类型、
测试能断言字段、且下游不会误改数据。

## 时间约定

所有 `datetime` 字段都是 **aware UTC**。解析时统一走 `core.timeutil.parse_iso`。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Protocol


@dataclass(frozen=True)
class PlayerStat:
    """球员单场表现（来自 NBA CDN boxscore）。"""

    person_id: int
    team_id: int
    first_name: str
    last_name: str
    minutes: float
    points: int
    field_goals_attempted: int
    field_goals_made: int
    three_pointers_attempted: int
    three_pointers_made: int
    free_throws_attempted: int
    free_throws_made: int
    assists: int
    rebounds_total: int
    rebounds_offensive: int
    turnovers: int
    steals: int
    blocks: int
    plus_minus: float
    starter: bool
    # 剧本特征（ScriptModel 用）
    points_in_paint: int
    points_second_chance: int
    points_fast_break: int


@dataclass(frozen=True)
class TeamBoxScore:
    """一支球队的单场汇总。"""

    team_id: int
    tricode: str
    score: int
    periods: tuple[tuple[int, int], ...]  # (period_no, score)


@dataclass(frozen=True)
class BoxScore:
    """一场比赛的完整 boxscore。"""

    game_id: str
    home: TeamBoxScore
    away: TeamBoxScore
    home_players: tuple[PlayerStat, ...]
    away_players: tuple[PlayerStat, ...]
    status: str
    commence_time: Optional[datetime]


@dataclass(frozen=True)
class GameSummary:
    """赛程/比分摘要（来自 scoreboard）。"""

    game_id: str
    home_team_id: int
    away_team_id: int
    home_tricode: str
    away_tricode: str
    home_score: Optional[int]
    away_score: Optional[int]
    status: str
    commence_time: Optional[datetime]
    periods: tuple[tuple[int, int], ...]


class Collector(Protocol):
    """采集器协议。

    每个采集器实现自己的领域方法，调度器只关心
    `name` 和 `poll()` 的存在。
    """

    name: str

    def poll(self) -> dict[str, int]:
        """执行一次采集，返回 {实体类型: 条数}。"""
        ...


def total_points(box: BoxScore) -> int:
    """比赛总分（两队得分之和）。"""
    return box.home.score + box.away.score


def player_points_sum(players: Sequence[PlayerStat]) -> int:
    """球员得分之和（应等于球队得分，差值可用于校验数据完整性）。"""
    return sum(p.points for p in players)
