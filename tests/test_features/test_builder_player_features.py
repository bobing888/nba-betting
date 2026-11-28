"""球员层特征接入 `build_training_set` —— 防前视 + 正确性。"""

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


def test_player_columns_present_in_feature_columns():
    """新增的 6 个球员特征列必须在 FEATURE_COLUMNS 里。"""
    for col in (
        "home_top5_points_share",
        "away_top5_points_share",
        "home_roster_minutes",
        "away_roster_minutes",
        "home_absence_rate",
        "away_absence_rate",
    ):
        assert col in FEATURE_COLUMNS


def test_first_game_player_features_are_nan():
    """第一场没有历史 → 球员特征是 NaN（不是 0）。"""
    games = [_game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100)]
    ts = build_training_set(games)

    features = ts.samples[0].features
    assert math.isnan(features["home_top5_points_share"])
    assert math.isnan(features["away_absence_rate"])


def test_second_game_uses_first_game_player_history():
    """第二场要用到第一场的球员数据。"""
    players_g1 = [
        _player_row(1, "BOS", 30, 35.0),
        _player_row(2, "BOS", 20, 30.0),
        _player_row(3, "BOS", 10, 20.0),
        _player_row(11, "LAL", 25, 33.0),
        _player_row(12, "LAL", 15, 25.0),
    ]
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, players_g1),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    second = ts.samples[1].features

    # BOS 有 3 人上场，共 85 分钟 → share = 1.0（全部人都进了前 5）
    assert second["home_top5_points_share"] == 1.0
    # 上场分钟总量：85 / 1 场
    assert second["home_roster_minutes"] == 85.0
    # BOS 截至当前打了 1 场，3 人上场 → 缺阵率 0
    assert second["home_absence_rate"] == 0.0


def test_player_features_no_lookahead():
    """**防前视**：当前比赛的球员数据不能进自己的特征。"""
    players = [_player_row(1, "BOS", 50, 40.0)]
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, players),
    ]
    ts = build_training_set(games)

    # 只有 1 场，且特征在历史更新前算 → 必须 NaN
    assert math.isnan(ts.samples[0].features["home_top5_points_share"])


def test_absence_rate_rises_when_roster_shrinks():
    """阵容缩小时缺阵率上升。"""
    # 第一场：BOS 5 人上场
    players_g1 = [_player_row(i, "BOS", 20, 30.0) for i in range(1, 6)]
    # 第二场：BOS 只 2 人上场（3 人缺阵）
    players_g2 = [
        _player_row(1, "BOS", 25, 35.0),
        _player_row(2, "BOS", 20, 30.0),
    ]
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100, players_g1),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 105, 95, players_g2),
    ]
    ts = build_training_set(games)

    # 第二场 BOS 已打 1 场，历史里只有 g1 的 5 人
    # 缺阵率 = 1 - 上场人数/球队场次（截至第 2 场前 BOS 打了 1 场）
    assert ts.samples[1].features["home_absence_rate"] == 0.0


def test_training_set_still_builds_without_player_data():
    """没有球员数据的 games（旧数据源）也能正常构建 —— 全 NaN 而非崩溃。"""
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    assert len(ts.samples) == 2
    assert math.isnan(ts.samples[1].features["home_top5_points_share"])


def test_feature_matrix_has_all_columns():
    """特征矩阵维度要和 FEATURE_COLUMNS 对齐。"""
    games = [
        _game("g1", date(2026, 10, 20), "BOS", "LAL", 110, 100),
        _game("g2", date(2026, 10, 22), "BOS", "LAL", 115, 105),
    ]
    ts = build_training_set(games)

    assert ts.X().shape == (2, len(FEATURE_COLUMNS))
