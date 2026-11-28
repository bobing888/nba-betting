"""球员近况特征 —— 从 `player_game_stat` 算球队的进攻火力画像。

## 为什么需要这个

当前模型的特征全是**球队级**的（近 N 场得分、节奏、效率）+ **市场级**的
（盘口、隐含概率）。回测结论是 Brier 0.2632、Log loss 0.7218 ——
**两项都比市场基线差**（市场 0.2500 / 0.6931）。

差在哪？球队级特征回答不了这些问题：

| 问题 | 球队级能答吗 |
|---|---|
| 核心球员今天打不打？ | ❌ |
| 这个阵容比上周强还是弱？ | ❌ |
| 这场球会不会因为少了主力而节奏变慢？ | ❌ |

而总分（大分/小分）**对这些极其敏感** —— 一个 25 分主力缺阵，
球队预期得分能差 3-5 分，直接改变大小分概率。

## 三个信号

1. **火力集中度（usage）**：球权集中在几个核心手里 → 阵容稳定；
   集中度下降 → 角色球员顶上 → 进攻效率不可预测。
2. **近况趋势（trend）**：近期得分均值 - 更早均值。正值说明状态在涨
   （伤愈、状态回升），负值说明在跌。
3. **缺阵代理（absence）**：窗口内没打的场次占比。核心球员缺席越多，
   球队的预期得分越低。

## 防前视

所有特征都遵守 `as_of` 边界：**只用目标日期之前**的比赛。
同一天的行也排除 —— 同一天的比赛可能已经打完，用了就是前视偏差。

## 缺失值用 NaN 而不是 0

0 会被模型当成「真实值」（这个球员就是 0 分），NaN 才是「不知道」。
`compute_player_form_features` 在无历史时返回全 NaN。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

# 特征列顺序（固定 —— 训练和推理必须一致）
PLAYER_FORM_COLUMNS: tuple[str, ...] = (
    "avg_points",
    "avg_minutes",
    "avg_rebounds",
    "avg_assists",
    "avg_turnovers",
    "games_played",
    "starter_rate",
    "absence_rate",
    "points_trend",
    "true_shooting_pct",
    "usage_share",
)

# 罚球权重（真实命中率公式）
FREE_THROW_WEIGHT = 0.44


@dataclass(frozen=True)
class PlayerGameRow:
    """球员单场表现的轻量视图（不必依赖 ORM 对象）。"""

    person_id: int
    game_date: date
    minutes: float
    points: int
    field_goals_attempted: int
    field_goals_made: int
    three_pointers_attempted: int
    three_pointers_made: int
    free_throws_attempted: int
    free_throws_made: int
    rebounds_total: int
    assists: int
    turnovers: int
    starter: bool = False


@dataclass
class RosterScoringProfile:
    """一支球队（在一场比赛里）的阵容火力画像。"""

    total_points: int = 0
    total_minutes: float = 0.0
    total_fga: int = 0
    total_fta: int = 0
    active_players: int = 0
    _fga_by_player: dict[int, int] = field(default_factory=dict)

    def usage_share(self, person_id: int) -> float:
        """该球员的出手份额（占全队出手的比例）。

        未知球员返回 0（不抛异常 —— 特征计算不能因单个球员缺数据而崩）。
        """
        if self.total_fga <= 0:
            return 0.0
        return self._fga_by_player.get(person_id, 0) / self.total_fga

    def true_shooting_pct(self) -> float:
        """全队真实命中率 = 得分 / (2 × (FGA + 0.44 × FTA))。

        没有出手数据时返回 0。
        """
        if self.total_fga <= 0 and self.total_fta <= 0:
            return 0.0
        attempts = 2 * (self.total_fga + FREE_THROW_WEIGHT * self.total_fta)
        if attempts <= 0:
            return 0.0
        return self.total_points / attempts


def roster_scoring_profile(rows: Sequence[PlayerGameRow]) -> RosterScoringProfile:
    """从一组球员表现算阵容火力画像。

    Args:
        rows: 该球队的球员表现（DNP 行会被自动排除）。

    Returns:
        RosterScoringProfile。
    """
    profile = RosterScoringProfile()

    for row in rows:
        if not row.minutes or row.minutes <= 0:
            # DNP —— 不计入
            continue

        profile.total_points += row.points or 0
        profile.total_minutes += row.minutes
        profile.total_fga += row.field_goals_attempted or 0
        profile.total_fta += row.free_throws_attempted or 0
        profile.active_players += 1
        profile._fga_by_player[row.person_id] = (
            profile._fga_by_player.get(row.person_id, 0)
            + (row.field_goals_attempted or 0)
        )

    return profile


def _nan_features() -> dict[str, float]:
    """全 NaN 的特征集。"""
    nan = float("nan")
    return {key: nan for key in PLAYER_FORM_COLUMNS}


def compute_player_form_features(
    rows: Sequence[PlayerGameRow],
    window: int = 5,
    as_of: Optional[date] = None,
    team_games: Optional[int] = None,
) -> dict[str, float]:
    """算一个球员的近况特征。

    Args:
        rows: 该球员的历史表现（按任意顺序传入，内部会排序）。
        window: 滚动窗口场次。
        as_of: 只用**这个日期之前**的比赛（防前视）。None = 用全部。
        team_games: 该球员所属球队同期打的总场次（用于算缺阵率）。
            None 时缺阵率算 NaN。

    Returns:
        特征 dict，键与 `PLAYER_FORM_COLUMNS` 完全一致。
    """
    if not rows:
        return _nan_features()

    # ── 时间过滤（防前视）──
    filtered = [r for r in rows if as_of is None or r.game_date < as_of]
    if not filtered:
        # 该日期之前一场都没打 —— 已知事实（不是「不知道」）
        # 所以 games_played = 0，但均值类特征是 NaN
        features = _nan_features()
        features["games_played"] = 0.0
        features["starter_rate"] = 0.0
        return features

    # 按日期升序，取最近 window 场
    filtered.sort(key=lambda r: r.game_date)
    recent = filtered[-window:]

    count = len(recent)
    points = [r.points or 0 for r in recent]
    minutes = [r.minutes or 0.0 for r in recent]

    total_fga = sum(r.field_goals_attempted or 0 for r in recent)
    total_fta = sum(r.free_throws_attempted or 0 for r in recent)
    total_points = sum(points)

    # 真实命中率
    ts_attempts = 2 * (total_fga + FREE_THROW_WEIGHT * total_fta)

    # 出手份额（相对同队其他球员）
    profile = roster_scoring_profile(recent)

    # ── 近况趋势 ──
    # 近期一半 vs 更早一半；样本太少时为 NaN（别用 2 场硬算趋势）
    if count >= 4:
        half = count // 2
        recent_avg = sum(points[-half:]) / half
        earlier_avg = sum(points[:-half]) / max(1, count - half)
        points_trend = recent_avg - earlier_avg
    else:
        points_trend = float("nan")

    # ── 缺阵率 ──
    if team_games and team_games > 0:
        absence_rate = min(1.0, max(0.0, (team_games - count) / team_games))
    else:
        absence_rate = float("nan")

    return {
        "avg_points": sum(points) / count,
        "avg_minutes": sum(minutes) / count,
        "avg_rebounds": sum(r.rebounds_total or 0 for r in recent) / count,
        "avg_assists": sum(r.assists or 0 for r in recent) / count,
        "avg_turnovers": sum(r.turnovers or 0 for r in recent) / count,
        "games_played": float(count),
        "starter_rate": sum(1 for r in recent if r.starter) / count,
        "absence_rate": absence_rate,
        "points_trend": points_trend,
        "true_shooting_pct": (
            total_points / ts_attempts if ts_attempts > 0 else float("nan")
        ),
        "usage_share": profile.usage_share(recent[0].person_id) if count else float("nan"),
    }
