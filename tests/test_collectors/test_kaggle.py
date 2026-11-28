"""Kaggle 历史数据采集器测试。

用真实下载的 zip fixture。
"""

from pathlib import Path

import pytest

from backend.collectors.kaggle import DATASETS, KaggleCollector

FIXTURES = Path(__file__).parent.parent / "fixtures"


@pytest.fixture
def collector():
    return KaggleCollector()


@pytest.fixture
def games_2025(collector):
    raw = (FIXTURES / "kaggle_2025-26.zip").read_bytes()
    return collector.parse(raw)


@pytest.fixture
def games_2026(collector):
    raw = (FIXTURES / "kaggle_2026-27.zip").read_bytes()
    return collector.parse(raw)


# ── 规模 ───────────────────────────────────────────────────


def test_parse_2025_26_season_has_1315_games(games_2025):
    assert len(games_2025) == 1315


def test_parse_2026_27_season_has_248_games(games_2026):
    assert len(games_2026) == 248


def test_dataset_registry_covers_both_seasons():
    assert set(DATASETS) == {"2025-26", "2026-27"}


# ── 字段 ───────────────────────────────────────────────────


def test_games_have_scores_and_outcomes(games_2025):
    """标签完整性：有比分、有大小分结果。"""
    with_result = [g for g in games_2025 if g.total_result]
    assert len(with_result) > 1300
    assert all(g.total_result in ("over", "under") for g in with_result)
    assert all(g.actual_total is not None for g in with_result)


def test_games_have_open_and_close_totals(games_2025):
    """开收盘总分线是核心特征。"""
    with_lines = [g for g in games_2025 if g.open_total and g.close_total]
    assert len(with_lines) > 1300
    totals = [g.close_total for g in with_lines]
    assert 180 < min(totals) < 240
    assert 210 < max(totals) < 300


def test_close_over_prob_is_a_probability(games_2025):
    probs = [g.close_over_prob for g in games_2025 if g.close_over_prob is not None]
    assert len(probs) > 1300
    assert all(0.0 < p < 1.0 for p in probs)


def test_game_dates_are_dates_not_datetimes(games_2025):
    assert all(not isinstance(g.game_date, __import__("datetime").datetime)
               for g in games_2025)


def test_start_time_is_aware_utc(games_2025):
    times = [g.start_time_utc for g in games_2025 if g.start_time_utc]
    assert times
    assert all(t.tzinfo is not None for t in times)
    assert all(t.utcoffset().total_seconds() == 0 for t in times)


def test_overtime_flag_is_boolean(games_2025):
    assert all(isinstance(g.overtime, bool) for g in games_2025)
    assert any(g.overtime for g in games_2025)


def test_total_result_matches_actual_total(games_2025):
    """标签自洽：total_result 与实际总分/线的关系必须正确。"""
    for g in games_2025:
        if not g.total_result or g.close_total is None or g.actual_total is None:
            continue
        expected = "over" if g.actual_total > g.close_total else "under"
        assert g.total_result == expected, g.kaggle_game_id


def test_total_margin_is_consistent(games_2025):
    """total_margin = 实际总分 - 收盘线。"""
    for g in games_2025:
        if g.total_margin is None or g.close_total is None or g.actual_total is None:
            continue
        assert abs(g.total_margin - (g.actual_total - g.close_total)) < 0.51


def test_open_total_differs_from_close_total_for_some_games(games_2025):
    """盘口会移动 —— 这是最有价值的特征之一。"""
    moved = [g for g in games_2025
             if g.open_total and g.close_total and g.open_total != g.close_total]
    assert len(moved) > 100


# ── 解析健壮性 ─────────────────────────────────────────────


def test_parse_handles_bare_csv_without_zip(collector):
    csv_text = (
        "game_id,date_et,start_time_utc,season,home_team,away_team,"
        "home_score,away_score,overtime,open_total,close_total,"
        "close_over_prob,total_result,total_margin\n"
        "abc,2026-10-20,2026-10-20T19:00:00Z,2026-27,Boston Celtics,"
        "Detroit Pistons,110,105,False,220.5,218.5,0.51,over,3.5\n"
    )

    games = collector.parse(csv_text.encode())

    assert len(games) == 1
    assert games[0].close_total == 218.5
    assert games[0].total_result == "over"


def test_parse_skips_rows_without_date(collector):
    csv_text = (
        "game_id,date_et,start_time_utc,season,home_team,away_team,"
        "home_score,away_score,overtime,open_total,close_total,"
        "close_over_prob,total_result,total_margin\n"
        "abc,,2026-10-20T19:00:00Z,2026-27,A,B,1,1,False,1,1,0.5,over,0\n"
    )

    assert collector.parse(csv_text.encode()) == []


def test_parse_handles_missing_optional_fields(collector):
    csv_text = (
        "game_id,date_et,start_time_utc,season,home_team,away_team,"
        "home_score,away_score,overtime,open_total,close_total,"
        "close_over_prob,total_result,total_margin\n"
        "abc,2026-10-20,,2026-27,A,B,,,False,,,,,,\n"
    )

    games = collector.parse(csv_text.encode())

    assert len(games) == 1
    assert games[0].start_time_utc is None
    assert games[0].home_score is None
    assert games[0].open_total is None
    assert games[0].total_result is None


def test_fetch_season_rejects_unknown_season(collector):
    with pytest.raises(ValueError, match="unknown season"):
        collector.fetch_season("1999-00")


# ── 网络 ───────────────────────────────────────────────────


@pytest.mark.network
def test_download_returns_zip(collector):
    raw = collector.download(DATASETS["2025-26"])

    assert raw[:2] == b"PK"
    assert len(raw) > 50_000


@pytest.mark.network
def test_fetch_season_parses_games(collector):
    games = collector.fetch_season("2025-26")

    assert len(games) > 1300
