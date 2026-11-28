"""特征组装 —— 把比赛数据变成模型可用的矩阵。

## 核心原则：绝不前视

每条样本的特征只能来自**该场比赛之前**的信息。
`build_training_set` 用严格的时间顺序保证这一点：
处理第 i 场时，球队历史只包含第 0..i-1 场。

## 特征分组

| 组 | 特征 | 来源 |
|---|---|---|
| 市场 | 共识线、去水概率、锐盘偏离、盘口移动 | theoddsgap / Kaggle |
| 球队 | 近 N 场得分、节奏、效率、主客场拆分 | 历史比赛 |
| 剧本 | 油漆区/快攻/二次进攻占比、垃圾时间 | boxscore |

## 目标变量

`total` = 实际总分。这是**回归目标**。
分位回归直接学 `total` 的条件分布。

另有 `total_result`（over/under）用于**分类评估**和一致性校验。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional

import numpy as np

from backend.features.team import TeamGameRecord, compute_team_features

# 特征列顺序（固定 —— 训练和推理必须一致）
FEATURE_COLUMNS: list[str] = [
    # 市场
    "consensus_line",
    "market_p_over",
    "market_p_under",
    "open_total",
    "close_total",
    "line_delta",
    "market_prob_delta",
    "sharp_deviation",
    "n_books",
    # 球队（主）
    "home_avg_points_for",
    "home_avg_points_against",
    "home_avg_total",
    "home_avg_pace",
    "home_avg_off_rating",
    "home_avg_def_rating",
    "home_over_rate",
    "home_overtime_rate",
    "home_pace_trend",
    "home_net_rating_trend",
    # 球队（客）
    "away_avg_points_for",
    "away_avg_points_against",
    "away_avg_total",
    "away_avg_pace",
    "away_avg_off_rating",
    "away_avg_def_rating",
    "away_over_rate",
    "away_overtime_rate",
    "away_pace_trend",
    "away_net_rating_trend",
    # 剧本
    "script_expected_total",
    "script_expected_pace",
    "home_paint_rate",
    "away_paint_rate",
    "home_fast_break_rate",
    "away_fast_break_rate",
    "home_second_chance_rate",
    "away_second_chance_rate",
    # 上下文
    "days_since_team_last_game",
    "is_back_to_back",
    # 球员（阵容火力画像）
    "home_top5_points_share",
    "away_top5_points_share",
    "home_roster_minutes",
    "away_roster_minutes",
    "home_absence_rate",
    "away_absence_rate",
]

TARGET_COLUMN = "total"


@dataclass
class TrainingSample:
    """一条训练样本。"""

    game_id: str
    game_date: date
    features: dict[str, float]
    target_total: Optional[int] = None
    target_result: Optional[str] = None  # "over" / "under"
    close_total: Optional[float] = None
    close_over_prob: Optional[float] = None

    def to_vector(self, columns: Sequence[str] = FEATURE_COLUMNS) -> list[float]:
        """转成特征向量（缺失填 NaN）。"""
        return [self.features.get(col, float("nan")) for col in columns]


@dataclass
class TrainingSet:
    """训练集。"""

    samples: list[TrainingSample] = field(default_factory=list)
    columns: list[str] = field(default_factory=lambda: list(FEATURE_COLUMNS))

    def X(self) -> np.ndarray:
        """特征矩阵。"""
        if not self.samples:
            return np.zeros((0, len(self.columns)))
        return np.asarray(
            [s.to_vector(self.columns) for s in self.samples], dtype=np.float64
        )

    def y(self) -> np.ndarray:
        """目标向量（实际总分）。"""
        return np.asarray(
            [s.target_total for s in self.samples if s.target_total is not None],
            dtype=np.float64,
        )

    def base(self) -> np.ndarray:
        """基线向量（收盘线）。模型预测的是**残差**，不是总分。

        ## 为什么预测残差

        实测基准（1,563 场真实数据）：

        ```
        MAE(直接用收盘线当预测) = 14.53
        残差 std                = 18.0
        收盘线 vs 实际 相关系数   = 0.41
        ```

        收盘线本身是**很强的预测器**（市场的信息已经反映在里面）。
        直接让模型从零学总分，等于让它重新发现「平均总分约 230」，
        却丢掉了最有信息量的输入。

        改成预测残差 `实际总分 - 收盘线` 后：
        - 模型只需学「市场哪里错了」，而不是「总分是多少」
        - 残差均值接近 0，模型有天然的中心
        - 分位数回归的输出可以直接加回收盘线
        """
        base = np.asarray(
            [
                s.close_total if s.close_total is not None else float("nan")
                for s in self.samples
            ],
            dtype=np.float64,
        )
        # 没有收盘线的用赛季均值兜底
        if np.isnan(base).any():
            valid = base[~np.isnan(base)]
            fallback = float(valid.mean()) if len(valid) else 225.0
            base = np.where(np.isnan(base), fallback, base)
        return base

    def y_residual(self) -> np.ndarray:
        """残差目标：实际总分 - 收盘线。"""
        return self.y() - self.base()

    def dates(self) -> list[date]:
        """每条样本的日期。"""
        return [s.game_date for s in self.samples]

    def __len__(self) -> int:
        return len(self.samples)


def _market_features(
    consensus_line: Optional[float],
    open_total: Optional[float],
    close_total: Optional[float],
    close_over_prob: Optional[float],
    pinnacle_line: Optional[float],
    n_books: int = 0,
) -> dict[str, float]:
    """市场特征。缺失一律 NaN。"""
    nan = float("nan")
    out: dict[str, float] = {
        "consensus_line": consensus_line if consensus_line is not None else nan,
        "open_total": open_total if open_total is not None else nan,
        "close_total": close_total if close_total is not None else nan,
        "n_books": float(n_books),
    }

    # 盘口移动
    if open_total is not None and close_total is not None:
        out["line_delta"] = close_total - open_total
    else:
        out["line_delta"] = nan

    # 市场 over 概率
    if close_over_prob is not None:
        p_over = close_over_prob
    elif consensus_line is not None and close_total is not None:
        # 只有线没有概率 -> 用线做近似（隐含 50/50 附近）
        p_over = 0.5
    else:
        p_over = nan
    out["market_p_over"] = p_over
    out["market_p_under"] = (1.0 - p_over) if p_over == p_over else nan

    if open_total is not None and close_over_prob is not None:
        out["market_prob_delta"] = nan
    else:
        out["market_prob_delta"] = nan

    # 锐盘偏离
    if consensus_line is not None and pinnacle_line is not None:
        out["sharp_deviation"] = consensus_line - pinnacle_line
    else:
        out["sharp_deviation"] = nan

    return out


def _back_to_back_features(
    game_date: date,
    team_history: dict[str, list[TeamGameRecord]],
    home: str,
    away: str,
) -> dict[str, float]:
    """背靠背特征。"""
    nan = float("nan")
    out = {
        "days_since_team_last_game": nan,
        "is_back_to_back": nan,
    }

    gaps = []
    for team in (home, away):
        records = team_history.get(team) or []
        if not records:
            continue
        last_date = records[-1].game_date
        gap = (game_date - last_date).days
        gaps.append(gap)

    if gaps:
        min_gap = min(gaps)
        out["days_since_team_last_game"] = float(min_gap)
        out["is_back_to_back"] = 1.0 if min_gap <= 1 else 0.0

    return out


def _player_roster_features(
    player_history: dict[str, list[Any]],
    home: str,
    away: str,
    team_games: dict[str, int],
    window: int = 5,
) -> dict[str, float]:
    """球员层特征 —— 双方阵容的火力集中度 + 缺阵率。

    ## 这些特征回答什么

    - `top5_points_share`：得分集中在前 5 人手里的比例。
      高 = 阵容稳定（主力在）；低 = 角色球员顶上，进攻效率不可预测。
    - `roster_minutes`：上场分钟总量（相对 240）。缺阵会直接压低这个数。
    - `absence_rate`：核心球员缺阵比例（伤停的可观测代理）。

    ## 数据来源

    `player_history[team]` 是该队**截至当前比赛**的球员表现历史
    （按时间推进更新，与 `team_history` 同一套防前视机制）。

    Args:
        player_history: 球队 -> 球员表现历史列表。
        home: 主队。
        away: 客队。
        team_games: 球队 -> 已打场次（用来算缺阵率）。
        window: 取每队最近几场的球员。

    Returns:
        6 个特征（主客各 3 个）。
    """
    nan = float("nan")
    out: dict[str, float] = {}

    for prefix, team in (("home", home), ("away", away)):
        rows = player_history.get(team) or []
        games = team_games.get(team, 0)

        if not rows or games <= 0:
            out[f"{prefix}_top5_points_share"] = nan
            out[f"{prefix}_roster_minutes"] = nan
            out[f"{prefix}_absence_rate"] = nan
            continue

        # 最近 window 场里，每个球员的场均得分
        recent = rows[-window * 10:] if window > 0 else rows
        points_by_player: dict[int, list[int]] = {}
        minutes_by_player: dict[int, list[float]] = {}
        for row in recent:
            pid = row.person_id
            points_by_player.setdefault(pid, []).append(row.points or 0)
            minutes_by_player.setdefault(pid, []).append(row.minutes or 0.0)

        # 场均得分（按出场场数算，不是按窗口场数）
        avg_points = {
            pid: sum(vals) / len(vals) for pid, vals in points_by_player.items() if vals
        }

        if avg_points:
            total_avg = sum(avg_points.values())
            top5 = sorted(avg_points.values(), reverse=True)[:5]
            out[f"{prefix}_top5_points_share"] = (
                sum(top5) / total_avg if total_avg > 0 else nan
            )
        else:
            out[f"{prefix}_top5_points_share"] = nan

        # 上场分钟总量（相对 240 分钟基准）
        # 按**场次**算，不是按球员行数 —— 一场有 10 个球员行，
        # 但那是一场比赛，不是 10 场
        minutes_total = sum(sum(vals) for vals in minutes_by_player.values())
        out[f"{prefix}_roster_minutes"] = (
            minutes_total / games if games > 0 else nan
        )

        # 缺阵率：出场人数 / 球队场次
        active_players = len(avg_points)
        out[f"{prefix}_absence_rate"] = (
            max(0.0, 1.0 - active_players / games) if games > 0 else nan
        )

    return out


def build_training_set(
    games: Sequence[dict[str, Any]],
    window: int = 10,
    columns: Optional[Sequence[str]] = None,
) -> TrainingSet:
    """从比赛列表构建训练集。

    Args:
        games: 每项至少含：
            - game_id: str
            - game_date: date
            - home_team / away_team: str
            - home_score / away_score: int
            - close_total: Optional[float]
            - open_total: Optional[float]
            - close_over_prob: Optional[float]
            - overtime: bool
        window: 球队滚动窗口。
        columns: 特征列（默认 FEATURE_COLUMNS）。

    Returns:
        TrainingSet，按日期升序。
    """
    cols = list(columns) if columns is not None else list(FEATURE_COLUMNS)

    ordered = sorted(games, key=lambda g: g["game_date"])

    # 球队历史（随处理推进而更新 —— 天然防前视）
    team_history: dict[str, list[TeamGameRecord]] = {}

    # 球员历史（同一套防前视机制：处理第 i 场时只有第 0..i-1 场）
    player_history: dict[str, list[Any]] = {}
    team_games: dict[str, int] = {}

    samples: list[TrainingSample] = []

    for game in ordered:
        home = game["home_team"]
        away = game["away_team"]
        game_date = game["game_date"]

        home_features = compute_team_features(team_history.get(home, []), window)
        away_features = compute_team_features(team_history.get(away, []), window)

        features: dict[str, float] = {}
        features.update(_market_features(
            consensus_line=game.get("close_total"),
            open_total=game.get("open_total"),
            close_total=game.get("close_total"),
            close_over_prob=game.get("close_over_prob"),
            pinnacle_line=game.get("pinnacle_line"),
            n_books=game.get("n_books", 0),
        ))

        for key, value in home_features.as_dict().items():
            features[f"home_{key}"] = value
        for key, value in away_features.as_dict().items():
            features[f"away_{key}"] = value

        # 剧本特征
        from backend.features.team import GameScriptFeatures

        script = GameScriptFeatures(home=home_features, away=away_features)
        for key, value in script.as_dict().items():
            features[key] = value

        features.update(_back_to_back_features(game_date, team_history, home, away))

        # 球员层特征
        features.update(
            _player_roster_features(player_history, home, away, team_games, window)
        )

        # 目标
        home_score = game.get("home_score")
        away_score = game.get("away_score")
        total = None
        result = None
        if home_score is not None and away_score is not None:
            total = home_score + away_score
            close_total = game.get("close_total")
            if close_total is not None:
                result = "over" if total > close_total else "under"

        samples.append(
            TrainingSample(
                game_id=str(game.get("game_id", "")),
                game_date=game_date,
                features=features,
                target_total=total,
                target_result=result,
                close_total=game.get("close_total"),
                close_over_prob=game.get("close_over_prob"),
            )
        )

        # ★ 更新历史 —— 放在特征计算之后，保证当前比赛不进入自己的特征
        if home_score is not None and away_score is not None:
            team_history.setdefault(home, []).append(
                TeamGameRecord(
                    game_date=game_date,
                    team=home,
                    opponent=away,
                    is_home=True,
                    points_for=home_score,
                    points_against=away_score,
                    overtime=bool(game.get("overtime")),
                )
            )
            team_history.setdefault(away, []).append(
                TeamGameRecord(
                    game_date=game_date,
                    team=away,
                    opponent=home,
                    is_home=False,
                    points_for=away_score,
                    points_against=home_score,
                    overtime=bool(game.get("overtime")),
                )
            )

            # 球员历史 —— 同样放在特征计算之后
            for row in game.get("player_stats") or []:
                team = row.team
                player_history.setdefault(team, []).append(row)
            team_games[home] = team_games.get(home, 0) + 1
            team_games[away] = team_games.get(away, 0) + 1

    return TrainingSet(samples=samples, columns=cols)
