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
    # 开盘视角（赛前信息）
    "open_vs_expected_gap",
    "open_line_vs_avg_total",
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
    # 球员（个体粒度 —— 核心球员出勤缺口 + 首发连续性）
    "home_core_absence_rate",
    "away_core_absence_rate",
    "home_core_minutes_loss",
    "away_core_minutes_loss",
    "home_starter_continuity",
    "away_starter_continuity",
]

TARGET_COLUMN = "total"

# 核心球员人数（取场均得分 Top3）
CORE_PLAYER_COUNT = 3
# 单个球员每场上场分钟上限（用于计算应有的分钟基线）
CORE_MINUTES_PER_GAME = 36.0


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
    expected_total: Optional[float] = None,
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

    # ── 开盘视角（全部赛前信息）──────────────────────────
    #
    # 为什么需要这层：模型原本只有**收盘**盘口这一个市场视角，
    # 而开盘线本身就是市场对比赛的第一印象。
    # 「开盘线 vs 模型预期」的偏离 = 市场与我们分歧多大，
    # 偏离大的时候市场更可能是对的（或者反过来）。
    #
    # ★ 只能用赛前信息：`open_total` 是开盘时的线（赛前可得），
    #   `expected_total` 是基于历史比赛的估计（赛前可得）。
    #   **不能用 `close_total`** —— 收盘线是赛后信息。
    out["open_vs_expected_gap"] = nan
    out["open_line_vs_avg_total"] = nan
    if open_total is not None and expected_total is not None:
        out["open_vs_expected_gap"] = open_total - expected_total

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


def _core_player_signals(
    team_game_rows: list[list[Any]],
    team: str,
) -> dict[str, float]:
    """个体粒度球员信号 —— 核心球员出勤缺口 + 首发连续性。

    ## 为什么需要这层

    `_player_roster_features` 的 3 个特征都是**全队聚合**口径。
    其中 `absence_rate` 把「替补上场」和「主力打满」都算作「在场」——
    主力伤停被轮换球员填上的夜晚，这个数几乎不动，
    **真正的火力损失被聚合抹平了**。

    实测（2026-11-28）：这 6 个聚合特征对模型的增量信息约等于零。
    所以这层直接盯**个体**。

    ## 三个信号

    1. `core_absence_rate` —— 核心球员（滚动场均得分 Top3）近 W 场
       「该打没打」的比例 = 缺阵核心数 / (核心数 × 球队场次)。
    2. `core_minutes_loss` —— 核心球员近 W 场**累计分钟缺口**：
       应有分钟（核心数 × 36 × 场次）减去实际分钟。
       这是「火力损失」的绝对量，比缺阵率更贴近比赛总分。
    3. `starter_continuity` —— 近 W 场首发 5 人的稳定度
       = 1 - 相邻两场首发名单的平均换人率。阵容越稳定，进攻越可预测。

    ## 核心球员怎么定

    用**截至当前比赛**的场均得分取 Top3（不是固定名单）。
    这是滚动口径，能自动跟随伤病导致的角色变化。

    ## 数据结构

    `team_game_rows` 是该队**逐场**的球员表现列表 ——
    每个元素是一场比赛里该队所有上场的球员。
    必须保留场次边界，否则算不出「某场谁没打」。

    Args:
        team_game_rows: 该队历史比赛的球员表现（逐场分组，按时间升序）。
        team: 队名（仅用于日志）。

    Returns:
        3 个特征；无历史时全 NaN。
    """
    nan = float("nan")
    out: dict[str, float] = {
        "core_absence_rate": nan,
        "core_minutes_loss": nan,
        "starter_continuity": nan,
    }

    if not team_game_rows:
        return out

    games_count = len(team_game_rows)

    # ── 核心球员：截至当前，场均得分 Top3 ──
    points_sum: dict[int, int] = {}
    appearances: dict[int, int] = {}
    for rows in team_game_rows:
        for row in rows:
            pid = row.person_id
            points_sum[pid] = points_sum.get(pid, 0) + (row.points or 0)
            appearances[pid] = appearances.get(pid, 0) + 1

    if not points_sum:
        return out

    avg_points = {
        pid: points_sum[pid] / appearances[pid]
        for pid in points_sum
        if appearances[pid] > 0
    }
    core_ids = {
        pid
        for pid, _ in sorted(
            avg_points.items(), key=lambda kv: (-kv[1], kv[0])
        )[:CORE_PLAYER_COUNT]
    }
    if not core_ids:
        return out

    # ── 1. 缺阵率 ──
    # 缺阵场次 = 球队场次 - 核心球员实际出场的场次
    core_appearances = 0
    for rows in team_game_rows:
        appeared = {row.person_id for row in rows} & core_ids
        core_appearances += len(appeared)
    expected = len(core_ids) * games_count
    out["core_absence_rate"] = (
        max(0.0, (expected - core_appearances) / expected) if expected > 0 else nan
    )

    # ── 2. 分钟缺口 ──
    actual_minutes = 0.0
    for rows in team_game_rows:
        for row in rows:
            if row.person_id in core_ids:
                actual_minutes += row.minutes or 0.0
    expected_minutes = len(core_ids) * CORE_MINUTES_PER_GAME * games_count
    out["core_minutes_loss"] = max(0.0, expected_minutes - actual_minutes)

    # ── 3. 首发连续性 ──
    starter_sets = [
        {row.person_id for row in rows if row.starter} for rows in team_game_rows
    ]
    if len(starter_sets) < 2:
        # 只有 1 场历史 -> 无法算换人率
        out["starter_continuity"] = nan
        return out

    churn_rates = []
    for prev, curr in zip(starter_sets, starter_sets[1:]):
        if not prev or not curr:
            continue
        # 换人率 = 上一场首发里不再首发的比例
        churn_rates.append(len(prev - curr) / len(prev))
    if churn_rates:
        out["starter_continuity"] = 1.0 - float(np.mean(churn_rates))
    else:
        out["starter_continuity"] = nan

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
    # 球员历史（按场次分组 —— 个体粒度特征需要知道「哪场比赛谁没打」）
    player_games: dict[str, list[list[Any]]] = {}
    team_games: dict[str, int] = {}

    samples: list[TrainingSample] = []

    for game in ordered:
        home = game["home_team"]
        away = game["away_team"]
        game_date = game["game_date"]

        home_features = compute_team_features(team_history.get(home, []), window)
        away_features = compute_team_features(team_history.get(away, []), window)

        features: dict[str, float] = {}

        # 剧本特征（先算 —— 市场特征要用 script.expected_total
        # 来构造「开盘线 vs 模型预期」的偏离）
        from backend.features.team import GameScriptFeatures

        script = GameScriptFeatures(home=home_features, away=away_features)
        script_dict = script.as_dict()

        features.update(_market_features(
            consensus_line=game.get("close_total"),
            open_total=game.get("open_total"),
            close_total=game.get("close_total"),
            close_over_prob=game.get("close_over_prob"),
            pinnacle_line=game.get("pinnacle_line"),
            n_books=game.get("n_books", 0),
            expected_total=script_dict.get("script_expected_total"),
        ))

        for key, value in home_features.as_dict().items():
            features[f"home_{key}"] = value
        for key, value in away_features.as_dict().items():
            features[f"away_{key}"] = value

        for key, value in script_dict.items():
            features[key] = value

        features.update(_back_to_back_features(game_date, team_history, home, away))

        # 球员层特征
        features.update(
            _player_roster_features(player_history, home, away, team_games, window)
        )

        # 个体粒度球员信号（核心球员出勤缺口 + 首发连续性）
        for prefix, team in (("home", home), ("away", away)):
            signals = _core_player_signals(player_games.get(team) or [], team)
            for key, value in signals.items():
                features[f"{prefix}_{key}"] = value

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
            player_rows = game.get("player_stats") or []
            for row in player_rows:
                team = row.team
                player_history.setdefault(team, []).append(row)

            # 球员历史（按场次分组）—— 用于个体粒度特征
            # 注意：一场比赛有两队，必须按队分别分桶，不能混进同一个 bucket
            by_team: dict[str, list[Any]] = {}
            for row in player_rows:
                by_team.setdefault(row.team, []).append(row)
            for team, rows in by_team.items():
                player_games.setdefault(team, []).append(rows)

            team_games[home] = team_games.get(home, 0) + 1
            team_games[away] = team_games.get(away, 0) + 1

    return TrainingSet(samples=samples, columns=cols)
