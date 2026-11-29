"""个体粒度球员信号 —— 核心球员出勤缺口 + 首发连续性。

## 为什么需要这层特征

已有的 6 个球员特征是**全队聚合**口径：
- `top5_points_share`：全队得分排序的前 5 人占比
- `roster_minutes`：全队上场分钟总量
- `absence_rate`：出场人数 / 球队场次

问题：`absence_rate` 把「替补上场」和「主力打满」都算作「在场」。
一个主力伤停、被轮换球员填上的夜晚，`absence_rate` 几乎不动 ——
**真正的火力损失被聚合抹平了**。

实测（2026-11-28，A/B 回测）这 6 个特征对模型的增量信息约等于零：
与「实际总分 - 盘口」的相关性只有 `home_top5_points_share` 达 -0.051，
其余全部 ≈ 0（`roster_minutes` 仅 +0.0025）。

所以这层特征直接盯**个体**：
- 核心球员（滚动 PPG Top3）最近是打了还是没打
- 缺了多少分钟（火力损失）
- 首发 5 人换得频繁吗（阵容确定性）

## 防前视

与既有 `player_history` 同一套时间推进机制：处理第 i 场时，
球员历史只含第 0..i-1 场。当前比赛的球员数据不进自己的特征。
"""

from __future__ import annotations

import math
from datetime import date
from types import SimpleNamespace

from backend.features.builder import FEATURE_COLUMNS, build_training_set


def _player_row(person_id: int, team: str, points: int, minutes: float, starter=True):
    """模拟一条球员表现记录。"""
    return SimpleNamespace(
        person_id=person_id,
        team=team,
        points=points,
        minutes=minutes,
        starter=starter,
    )


def _game(game_id, game_date, home, away, home_score, away_score, players=()):
    return {
        "game_id": game_id,
        "game_date": game_date,
        "home_team": home,
        "away_team": away,
        "home_score": home_score,
        "away_score": away_score,
        "close_total": 225.0,
        "open_total": 224.0,
        "close_over_prob": 0.5,
        "overtime": False,
        "player_stats": list(players),
    }


# ── 特征列存在性 ────────────────────────────────────────


def test_core_signal_columns_present_in_feature_columns():
    """新增的 6 个个体粒度特征列必须在 FEATURE_COLUMNS 里。"""
    for col in (
        "home_core_absence_rate",
        "away_core_absence_rate",
        "home_core_minutes_loss",
        "away_core_minutes_loss",
        "home_starter_continuity",
        "away_starter_continuity",
    ):
        assert col in FEATURE_COLUMNS


# ── 缺省行为 ────────────────────────────────────────────


def test_core_signal_features_are_nan_for_first_game():
    """第一场没有历史 → 个体特征是 NaN（不是 0）。"""
    games = [_game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100)]
    ts = build_training_set(games)

    features = ts.samples[0].features
    assert math.isnan(features["home_core_absence_rate"])
    assert math.isnan(features["home_core_minutes_loss"])
    assert math.isnan(features["home_starter_continuity"])


def test_core_signal_features_nan_without_player_data():
    """没有球员数据的 games（旧数据源）也能正常构建 —— 全 NaN 而非崩溃。"""
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    assert len(ts.samples) == 2
    assert math.isnan(ts.samples[1].features["home_core_absence_rate"])


# ── 核心球员识别 ────────────────────────────────────────


def test_core_players_identified_by_points():
    """核心球员 = 该队历史场均得分 Top3。

    设 4 个球员，得分 30/20/10/5 —— Top3 是 30/20/10，第四人（5 分）不算核心。
    """
    players_g1 = [
        _player_row(1, "BOS", 30, 35.0),
        _player_row(2, "BOS", 20, 30.0),
        _player_row(3, "BOS", 10, 20.0),
        _player_row(4, "BOS", 5, 10.0),
    ]
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, players_g1),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    # 第 2 场看第 1 场的历史：核心球员 3 人全部出场 → 缺阵率 0
    assert ts.samples[1].features["home_core_absence_rate"] == 0.0


# ── 缺阵检测 ────────────────────────────────────────────


def test_core_absence_rate_detects_missing_star():
    """核心球员该打没打 → 缺阵率上升。

    第 1 场：BOS 的核心 3 人（30/20/10 分）都上场
    第 2 场：只有 1 人（30 分那个）上场，另 2 个核心缺阵
    第 3 场：看第 1、2 场历史 —— 2 个核心各缺 1 场 / 2 场 = 0.5
    """
    core = [
        _player_row(1, "BOS", 30, 35.0),
        _player_row(2, "BOS", 20, 30.0),
        _player_row(3, "BOS", 10, 20.0),
    ]
    only_star = [_player_row(1, "BOS", 30, 35.0)]

    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, core),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 105, 95, only_star),
        _game("g3", date(2026, 10, 24), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    # 第 3 场：历史含 g1+g2。BOS 打了 2 场。
    # 核心球员是谁？看 g1+g2 的场均得分：
    #   pid1: (30+30)/2 = 30  <- 核心
    #   pid2: (20+0)/2 = 10  <- 核心
    #   pid3: (10+0)/2 = 5   <- 核心
    # Top3 就是这 3 个（只有 3 人有记录）
    # pid2 缺阵 g2 一场，pid3 缺阵 g2 一场
    # 缺阵率 = 缺阵场次 / (核心数 * 球队场次) = 2 / (3*2) = 0.3333
    rate = ts.samples[2].features["home_core_absence_rate"]
    assert rate == 2 / 6


def test_core_absence_rate_zero_when_all_core_play():
    """核心球员全出场 → 缺阵率 0。"""
    core = [
        _player_row(1, "BOS", 30, 35.0),
        _player_row(2, "BOS", 20, 30.0),
        _player_row(3, "BOS", 10, 20.0),
    ]
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, core),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 115, 105, core),
        _game("g3", date(2026, 10, 24), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    assert ts.samples[2].features["home_core_absence_rate"] == 0.0


# ── 火力损失（分钟缺口）─────────────────────────────────


def test_core_minutes_loss_counts_missing_minutes():
    """核心球员缺阵 → 分钟缺口上升。

    核心 3 人应有 3 × 36 = 108 分钟/场。
    g1：3 人全打，85 分钟（30+30+25）
    g2：只有 pid1 打了 35 分钟
    第 3 场看 2 场历史：
      应有 = 3 核心 × 36 分钟 × 2 场 = 216
      实际 = 85 + 35 = 120
      缺口 = 96
    """
    g1_players = [
        _player_row(1, "BOS", 30, 30.0),
        _player_row(2, "BOS", 20, 30.0),
        _player_row(3, "BOS", 10, 25.0),
    ]
    g2_players = [_player_row(1, "BOS", 30, 35.0)]

    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, g1_players),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 105, 95, g2_players),
        _game("g3", date(2026, 10, 24), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    loss = ts.samples[2].features["home_core_minutes_loss"]
    assert loss == 96.0


# ── 首发连续性 ──────────────────────────────────────────


def test_starter_continuity_high_when_starters_stable():
    """首发不变 → 连续性接近 1。"""
    roster = [
        _player_row(i, "BOS", 20, 30.0, starter=True) for i in range(1, 6)
    ]
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, roster),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 115, 105, roster),
        _game("g3", date(2026, 10, 24), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    # 两场首发完全相同 → 换人率 0 → 连续性 1.0
    assert ts.samples[2].features["home_starter_continuity"] == 1.0


def test_starter_continuity_drops_when_starter_changes():
    """首发换了人 → 连续性下降。"""
    g1_roster = [
        _player_row(i, "BOS", 20, 30.0, starter=True) for i in range(1, 6)
    ]
    # pid5 不再首发，换成 pid6
    g2_roster = [
        _player_row(i, "BOS", 20, 30.0, starter=True) for i in range(1, 5)
    ] + [_player_row(6, "BOS", 18, 28.0, starter=True)]

    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, g1_roster),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 115, 105, g2_roster),
        _game("g3", date(2026, 10, 24), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    # 换人率 = 1/5 = 0.2 → 连续性 = 0.8
    cont = ts.samples[2].features["home_starter_continuity"]
    assert cont == 0.8


# ── 防前视 ──────────────────────────────────────────────


def test_core_signals_no_lookahead():
    """**防前视**：当前比赛的球员数据不能进自己的特征。

    第 1 场有大量核心球员数据，但第 1 场自己的特征必须是 NaN。
    """
    players = [_player_row(i, "BOS", 30, 35.0) for i in range(1, 4)]
    games = [_game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, players)]
    ts = build_training_set(games)

    assert math.isnan(ts.samples[0].features["home_core_absence_rate"])
    assert math.isnan(ts.samples[0].features["home_core_minutes_loss"])
    assert math.isnan(ts.samples[0].features["home_starter_continuity"])
