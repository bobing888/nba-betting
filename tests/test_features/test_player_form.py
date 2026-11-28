"""球员近况特征 —— 从 `player_game_stat` 算球队阵容的进攻火力画像。"""

from __future__ import annotations

import math
from datetime import date

import pytest

from backend.features.player_form import (
    PLAYER_FORM_COLUMNS,
    PlayerGameRow,
    compute_player_form_features,
    roster_scoring_profile,
)

# ── 测试夹具 ───────────────────────────────────────────────


def _row(
    person_id: int,
    game_date: date,
    minutes: float,
    points: int,
    fga: int = 10,
    fgm: int = 4,
    tpa: int = 3,
    tpm: int = 1,
    fta: int = 4,
    ftm: int = 2,
    reb: int = 5,
    ast: int = 2,
    tov: int = 2,
    starter: bool = True,
) -> PlayerGameRow:
    return PlayerGameRow(
        person_id=person_id,
        game_date=game_date,
        minutes=minutes,
        points=points,
        field_goals_attempted=fga,
        field_goals_made=fgm,
        three_pointers_attempted=tpa,
        three_pointers_made=tpm,
        free_throws_attempted=fta,
        free_throws_made=ftm,
        rebounds_total=reb,
        assists=ast,
        turnovers=tov,
        starter=starter,
    )


# ── roster_scoring_profile ────────────────────────────────


def test_profile_computes_team_scoring_totals():
    """把球队所有球员的得分加总 + 上场分钟加权。"""
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 20),
        _row(2, date(2026, 10, 20), 25.0, 10),
        _row(3, date(2026, 10, 20), 15.0, 4),
    ]
    profile = roster_scoring_profile(rows)

    assert profile.total_points == 34
    assert profile.total_minutes == 70.0
    assert profile.active_players == 3


def test_profile_excludes_zero_minute_rows():
    """DNP 行不计入。"""
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 20),
        _row(2, date(2026, 10, 20), 0.0, 0),
    ]
    profile = roster_scoring_profile(rows)

    assert profile.active_players == 1
    assert profile.total_points == 20


def test_profile_empty_returns_zeros():
    """空输入返回全 0（不能抛异常）。"""
    profile = roster_scoring_profile([])

    assert profile.total_points == 0
    assert profile.active_players == 0
    assert profile.total_minutes == 0.0


def test_profile_computes_usage_share():
    """球权占比（出手份额）能算出来。"""
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 20, fga=20),
        _row(2, date(2026, 10, 20), 25.0, 10, fga=10),
    ]
    profile = roster_scoring_profile(rows)

    # 1 号球员 20/30 = 0.667
    assert profile.usage_share(1) == pytest.approx(20 / 30)
    assert profile.usage_share(2) == pytest.approx(10 / 30)


def test_profile_usage_share_unknown_player_is_zero():
    """查不到球员返回 0（不能抛异常）。"""
    profile = roster_scoring_profile([_row(1, date(2026, 10, 20), 30.0, 20)])
    assert profile.usage_share(999) == 0.0


def test_profile_efficiency_true_shooting():
    """真实命中率 = 得分 / (2×(FGA+0.44×FTA))。"""
    rows = [_row(1, date(2026, 10, 20), 30.0, 20, fga=20, fta=10)]
    profile = roster_scoring_profile(rows)

    ts_attempts = 2 * (20 + 0.44 * 10)
    assert profile.true_shooting_pct() == pytest.approx(20 / ts_attempts)


# ── compute_player_form_features ──────────────────────────


def test_features_from_empty_history_are_nan():
    """没有历史 → 全部 NaN（不是 0 —— 0 会被模型当成「真实值」）。"""
    features = compute_player_form_features([], window=5)

    assert features["avg_points"] != features["avg_points"]  # NaN
    assert features["avg_minutes"] != features["avg_minutes"]


def test_features_compute_rolling_averages():
    """滚动窗口内取平均。"""
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 20),
        _row(1, date(2026, 10, 22), 34.0, 24),
        _row(1, date(2026, 10, 24), 26.0, 16),
    ]
    features = compute_player_form_features(rows, window=5)

    assert features["avg_points"] == pytest.approx(20.0)
    assert features["avg_minutes"] == pytest.approx(30.0)
    assert features["games_played"] == 3.0


def test_features_respect_window_limit():
    """超过窗口只取最近 N 场。"""
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 10),
        _row(1, date(2026, 10, 22), 30.0, 20),
        _row(1, date(2026, 10, 24), 30.0, 30),
    ]
    features = compute_player_form_features(rows, window=2)

    # 最近 2 场：(20 + 30) / 2
    assert features["avg_points"] == pytest.approx(25.0)
    assert features["games_played"] == 2.0


def test_features_use_only_rows_before_target_date():
    """**防前视**：只用目标日期之前的行。"""
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 10),
        _row(1, date(2026, 10, 25), 30.0, 99),  # 目标日之后 —— 不能用
    ]
    features = compute_player_form_features(
        rows, window=5, as_of=date(2026, 10, 22)
    )

    assert features["avg_points"] == pytest.approx(10.0)
    assert features["games_played"] == 1.0


def test_features_same_day_excluded():
    """目标日当天的行也不能用（同一天可能已经打完了）。"""
    rows = [_row(1, date(2026, 10, 20), 30.0, 99)]
    features = compute_player_form_features(
        rows, window=5, as_of=date(2026, 10, 20)
    )

    assert features["games_played"] == 0.0
    assert math.isnan(features["avg_points"])


def test_features_detect_trend():
    """近况趋势：近期均值 vs 更早均值。"""
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 10),
        _row(1, date(2026, 10, 22), 30.0, 10),
        _row(1, date(2026, 10, 24), 30.0, 30),
        _row(1, date(2026, 10, 26), 30.0, 30),
    ]
    features = compute_player_form_features(rows, window=5)

    # 近期 2 场均值 30 - 早期 2 场均值 10 = +20
    assert features["points_trend"] == pytest.approx(20.0)


def test_features_starter_rate():
    """首发率。"""
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 20, starter=True),
        _row(1, date(2026, 10, 22), 30.0, 20, starter=False),
    ]
    features = compute_player_form_features(rows, window=5)

    assert features["starter_rate"] == pytest.approx(0.5)


def test_features_availability_proxy():
    """缺阵代理：最近 N 场里缺席的场次占比。

    球队核心缺席 → 进攻火力下降 → 总分走低。这是「伤停」信号的
    **可观测代理**（NBA 官方伤停名单不开放，只能这样反推）。
    """
    rows = [
        _row(1, date(2026, 10, 20), 30.0, 20),
        _row(1, date(2026, 10, 22), 30.0, 20),
        # 球队同期打了 5 场，该球员只上了 2 场 → 缺 3 场
    ]
    features = compute_player_form_features(
        rows, window=5, team_games=5
    )

    assert features["absence_rate"] == pytest.approx(3 / 5)


def test_features_absence_rate_nan_without_team_games():
    """不知道球队打了多少场 → 缺阵率是 NaN（不是瞎猜的 0）。"""
    features = compute_player_form_features(
        [_row(1, date(2026, 10, 20), 30.0, 20)], window=5
    )
    assert math.isnan(features["absence_rate"])


def test_features_column_names_are_stable():
    """特征列名固定 —— 训练和推理必须一致。"""
    assert PLAYER_FORM_COLUMNS == (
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


def test_features_keys_match_columns():
    """返回的 dict 键必须和列名完全一致（不多不少）。"""
    features = compute_player_form_features([], window=5)
    assert set(features.keys()) == set(PLAYER_FORM_COLUMNS)
