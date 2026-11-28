"""球队与剧本特征。

## 球队特征

从历史比赛算：**近 N 场**的得分表现、节奏、效率。
用「滚动窗口」而不是赛季平均 —— 赛季平均对近期状态变化不敏感，
而盘口定价主要跟随近期状态。

## 剧本特征（Script Features）

「剧本」指比赛的**风格特征**，用来预判节奏和最终比分形态：

| 特征 | 含义 | 怎么算 |
|---|---|---|
| `pace` | 节奏（回合数）| (总得分 + 总失分) / 2 / 1.11 |
| `off_rating` | 进攻效率 | 得分 / 回合数 × 100 |
| `def_rating` | 防守效率 | 失分 / 回合数 × 100 |
| `paint_rate` | 油漆区得分占比 | 油漆区得分 / 总得分 |
| `fast_break_rate` | 快攻得分占比 | 快攻得分 / 总得分 |
| `second_chance_rate` | 二次进攻得分占比 | 二次进攻得分 / 总得分 |

这些特征决定「这场球会不会打得很碎/很磨」，直接影响总分期望。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Optional

# 垃圾时间阈值（分钟）
GARBAGE_TIME_MINUTES = 5.0


@dataclass
class TeamGameRecord:
    """一场比赛里某支球队的表现（用于滚动特征计算）。"""

    game_date: object  # date
    team: str
    opponent: str
    is_home: bool
    points_for: int
    points_against: int
    overtime: bool = False
    # 剧本相关（可缺省）
    points_in_paint: Optional[int] = None
    points_fast_break: Optional[int] = None
    points_second_chance: Optional[int] = None
    total_minutes: float = 240.0  # 5 人 × 48 分钟

    @property
    def total(self) -> int:
        return self.points_for + self.points_against

    @property
    def estimated_pace(self) -> float:
        """估算回合数。

        简化模型：NBA 赛季平均每队每回合约得 1.11 分，
        所以回合数 ≈ 总得分 / 1.11。
        """
        return self.total / 2.0 / 1.11

    @property
    def off_rating(self) -> float:
        """每 100 回合得分。"""
        pace = self.estimated_pace
        if pace <= 0:
            return 0.0
        return self.points_for / pace * 100.0

    @property
    def def_rating(self) -> float:
        """每 100 回合失分。"""
        pace = self.estimated_pace
        if pace <= 0:
            return 0.0
        return self.points_against / pace * 100.0


@dataclass
class TeamRollingFeatures:
    """球队的滚动特征（近 N 场）。"""

    games_used: int = 0
    avg_points_for: float = 0.0
    avg_points_against: float = 0.0
    avg_total: float = 0.0
    avg_pace: float = 0.0
    avg_off_rating: float = 0.0
    avg_def_rating: float = 0.0
    home_points_for: Optional[float] = None
    home_points_against: Optional[float] = None
    away_points_for: Optional[float] = None
    away_points_against: Optional[float] = None
    over_rate: Optional[float] = None  # 近 N 场大分的比例
    overtime_rate: Optional[float] = None
    pace_trend: Optional[float] = None  # 最近 3 场 pace - 更早场次 pace
    paint_rate: Optional[float] = None
    fast_break_rate: Optional[float] = None
    second_chance_rate: Optional[float] = None
    net_rating_trend: Optional[float] = None

    def as_dict(self) -> dict[str, Optional[float]]:
        """转成特征字典。"""
        return {
            "games_used": float(self.games_used),
            "avg_points_for": self.avg_points_for,
            "avg_points_against": self.avg_points_against,
            "avg_total": self.avg_total,
            "avg_pace": self.avg_pace,
            "avg_off_rating": self.avg_off_rating,
            "avg_def_rating": self.avg_def_rating,
            "home_points_for": self.home_points_for,
            "home_points_against": self.home_points_against,
            "away_points_for": self.away_points_for,
            "away_points_against": self.away_points_against,
            "over_rate": self.over_rate,
            "overtime_rate": self.overtime_rate,
            "pace_trend": self.pace_trend,
            "paint_rate": self.paint_rate,
            "fast_break_rate": self.fast_break_rate,
            "second_chance_rate": self.second_chance_rate,
            "net_rating_trend": self.net_rating_trend,
        }


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def compute_team_features(
    records: Sequence[TeamGameRecord],
    window: int = 10,
    over_threshold: float = 225.0,
) -> TeamRollingFeatures:
    """算球队的滚动特征。

    Args:
        records: 该队**按时间正序**的历史比赛。
        window: 取最近多少场。
        over_threshold: 判定「大分」的分数线。

    Returns:
        TeamRollingFeatures。
    """
    recent = list(records)[-window:]
    if not recent:
        return TeamRollingFeatures()

    features = TeamRollingFeatures(games_used=len(recent))

    features.avg_points_for = _mean([r.points_for for r in recent])
    features.avg_points_against = _mean([r.points_against for r in recent])
    features.avg_total = _mean([r.total for r in recent])
    features.avg_pace = _mean([r.estimated_pace for r in recent])
    features.avg_off_rating = _mean([r.off_rating for r in recent])
    features.avg_def_rating = _mean([r.def_rating for r in recent])

    home = [r for r in recent if r.is_home]
    away = [r for r in recent if not r.is_home]
    if home:
        features.home_points_for = _mean([r.points_for for r in home])
        features.home_points_against = _mean([r.points_against for r in home])
    if away:
        features.away_points_for = _mean([r.points_for for r in away])
        features.away_points_against = _mean([r.points_against for r in away])

    features.over_rate = sum(1 for r in recent if r.total > over_threshold) / len(recent)
    features.overtime_rate = sum(1 for r in recent if r.overtime) / len(recent)

    # 节奏趋势：最近 3 场 vs 更早的
    if len(recent) >= 6:
        last3 = recent[-3:]
        earlier = recent[:-3]
        features.pace_trend = (
            _mean([r.estimated_pace for r in last3])
            - _mean([r.estimated_pace for r in earlier])
        )

    # 净效率趋势
    if len(recent) >= 6:
        last3 = recent[-3:]
        earlier = recent[:-3]
        features.net_rating_trend = (
            _mean([r.off_rating - r.def_rating for r in last3])
            - _mean([r.off_rating - r.def_rating for r in earlier])
        )

    # 剧本比率（只统计有数据的场次）
    paint = [(r.points_in_paint, r.points_for) for r in recent if r.points_in_paint is not None]
    if paint:
        features.paint_rate = sum(p for p, _ in paint) / sum(t for _, t in paint)

    fast = [(r.points_fast_break, r.points_for) for r in recent if r.points_fast_break is not None]
    if fast:
        features.fast_break_rate = sum(p for p, _ in fast) / sum(t for _, t in fast)

    second = [(r.points_second_chance, r.points_for) for r in recent
              if r.points_second_chance is not None]
    if second:
        features.second_chance_rate = sum(p for p, _ in second) / sum(t for _, t in second)

    return features


@dataclass
class GameScriptFeatures:
    """单场比赛的综合剧本特征。"""

    home: TeamRollingFeatures = field(default_factory=TeamRollingFeatures)
    away: TeamRollingFeatures = field(default_factory=TeamRollingFeatures)

    @property
    def expected_total(self) -> float:
        """基于两队进攻/防守的粗略总分期望。

        ```
        home_pts = (home.off + away.def) / 2 + 主场优势
        away_pts = (away.off + home.def) / 2
        ```
        """
        home_pts = (self.home.avg_off_rating + self.away.avg_def_rating) / 2.0 * 1.11
        away_pts = (self.away.avg_off_rating + self.home.avg_def_rating) / 2.0 * 1.11
        # 主场优势约 2.5 分
        home_pts += 2.5
        return home_pts + away_pts

    @property
    def expected_pace(self) -> float:
        """两队节奏的几何平均（比算术平均稳）。"""
        p1 = max(self.home.avg_pace, 1.0)
        p2 = max(self.away.avg_pace, 1.0)
        return (p1 * p2) ** 0.5

    def as_dict(self) -> dict[str, Optional[float]]:
        """展开成特征字典（带 home_ / away_ 前缀）。"""
        result: dict[str, Optional[float]] = {}
        for key, value in self.home.as_dict().items():
            result[f"home_{key}"] = value
        for key, value in self.away.as_dict().items():
            result[f"away_{key}"] = value
        result["script_expected_total"] = self.expected_total
        result["script_expected_pace"] = self.expected_pace
        return result
