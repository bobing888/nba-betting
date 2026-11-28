"""NBA CDN 采集器测试。

用**真实抓下来的 fixture**（`tests/fixtures/boxscore_0022500001.json`）
而不是手编的假数据 —— 这样测试验证的是真实上游结构。
"""

import json
from pathlib import Path

import pytest

from backend.collectors.base import player_points_sum, total_points
from backend.collectors.nba_cdn import (
    NbaCdnCollector,
    parse_iso_duration_seconds,
)

FIXTURE = Path(__file__).parent.parent / "fixtures" / "boxscore_0022500001.json"


@pytest.fixture
def boxscore_payload():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def collector():
    return NbaCdnCollector()


# ── ISO 时长解析 ──────────────────────────────────────────


def test_parse_iso_duration_converts_minutes_and_seconds():
    assert parse_iso_duration_seconds("PT45M15.10S") == 2715.1


def test_parse_iso_duration_handles_hours():
    assert parse_iso_duration_seconds("PT1H30M") == 5400.0


def test_parse_iso_duration_handles_plain_minutes():
    assert parse_iso_duration_seconds("PT45M") == 2700.0


def test_parse_iso_duration_returns_none_for_empty():
    assert parse_iso_duration_seconds("") is None
    assert parse_iso_duration_seconds(None) is None


def test_parse_iso_duration_returns_none_for_garbage():
    assert parse_iso_duration_seconds("not-a-duration") is None


# ── boxscore 解析 ─────────────────────────────────────────


def test_parse_boxscore_returns_player_stats_for_both_teams(collector, boxscore_payload):
    box = collector.parse_boxscore(boxscore_payload)

    assert len(box.home_players) > 5
    assert len(box.away_players) > 5


def test_parse_boxscore_extracts_team_ids_and_tricodes(collector, boxscore_payload):
    box = collector.parse_boxscore(boxscore_payload)

    assert box.home.team_id != box.away.team_id
    assert box.home.tricode
    assert box.away.tricode
    assert box.home.tricode != box.away.tricode


def test_parse_boxscore_maps_iso_minutes_to_float(collector, boxscore_payload):
    """minutesCalculated = PT45M -> 45.0 分钟"""
    box = collector.parse_boxscore(boxscore_payload)

    minutes = [p.minutes for p in box.home_players]
    assert all(isinstance(m, float) for m in minutes)
    assert all(0 <= m <= 60 for m in minutes), minutes


def test_parse_boxscore_prefers_minutes_calculated(collector):
    """minutesCalculated 优先于 minutes（含小数秒的累加值）。"""
    payload = {
        "game": {
            "gameId": "0022600001",
            "gameStatus": 3,
            "gameTimeUTC": "2026-01-01T00:00:00Z",
            "homeTeam": {
                "teamId": 1, "teamTricode": "BOS", "score": 100,
                "players": [{
                    "personId": 111, "firstName": "A", "familyName": "B",
                    "starter": True,
                    "statistics": {
                        "minutes": "PT45M15.10S", "minutesCalculated": "PT45M",
                        "points": 10,
                    },
                }],
            },
            "awayTeam": {"teamId": 2, "teamTricode": "LAL", "score": 95, "players": []},
        }
    }

    box = collector.parse_boxscore(payload)

    assert box.home_players[0].minutes == 45.0


def test_parse_boxscore_falls_back_to_minutes(collector):
    """minutesCalculated 缺失时回退到 minutes。"""
    payload = {
        "game": {
            "gameId": "0022600001",
            "gameStatus": 3,
            "homeTeam": {
                "teamId": 1, "teamTricode": "BOS", "score": 100,
                "players": [{
                    "personId": 111, "firstName": "A", "familyName": "B",
                    "statistics": {"minutes": "PT30M", "points": 10},
                }],
            },
            "awayTeam": {"teamId": 2, "teamTricode": "LAL", "score": 95, "players": []},
        }
    }

    box = collector.parse_boxscore(payload)

    assert box.home_players[0].minutes == 30.0


def test_parse_boxscore_extracts_script_fields(collector, boxscore_payload):
    """剧本特征（油漆区/二次进攻/快攻）必须被抽出来。"""
    box = collector.parse_boxscore(boxscore_payload)

    all_players = box.home_players + box.away_players
    assert any(p.points_in_paint > 0 for p in all_players)
    assert any(p.points_second_chance > 0 for p in all_players)
    assert any(p.points_fast_break > 0 for p in all_players)


def test_parse_boxscore_skips_players_who_did_not_play(collector):
    """DNP 球员没有 statistics，必须跳过而不是产生一堆 0。"""
    payload = {
        "game": {
            "gameId": "0022600001",
            "gameStatus": 3,
            "homeTeam": {
                "teamId": 1, "teamTricode": "BOS", "score": 100,
                "players": [
                    {"personId": 111, "statistics": {"points": 10}},
                    {"personId": 222, "statistics": {}},  # DNP
                ],
            },
            "awayTeam": {"teamId": 2, "teamTricode": "LAL", "score": 95, "players": []},
        }
    }

    box = collector.parse_boxscore(payload)

    assert len(box.home_players) == 1
    assert box.home_players[0].person_id == 111


def test_parse_boxscore_records_starter_flag(collector, boxscore_payload):
    """首发必须是真 bool —— CDN 给的是字符串 '1'/'0'。

    ⚠️ `bool("0")` 是 True，所以这里能测出「直接把 '0' 当 True」的 bug。
    """
    box = collector.parse_boxscore(boxscore_payload)

    starters = [p for p in box.home_players if p.starter]
    bench = [p for p in box.home_players if not p.starter]
    assert len(starters) == 5, f"expected 5 starters, got {len(starters)}"
    assert len(bench) > 0


def test_parse_boxscore_starter_flag_handles_string_zero(collector):
    """字符串 '0' 必须解析为 False。"""
    payload = {
        "game": {
            "gameId": "0022600001", "gameStatus": 3,
            "homeTeam": {
                "teamId": 1, "teamTricode": "BOS", "score": 100,
                "players": [
                    {"personId": 111, "starter": "1",
                     "statistics": {"points": 10}},
                    {"personId": 222, "starter": "0",
                     "statistics": {"points": 5}},
                ],
            },
            "awayTeam": {"teamId": 2, "teamTricode": "LAL", "score": 95, "players": []},
        }
    }

    box = collector.parse_boxscore(payload)

    assert box.home_players[0].starter is True
    assert box.home_players[1].starter is False


def test_parse_boxscore_player_points_sum_matches_team_score(
    collector, boxscore_payload
):
    """球员得分之和应等于球队得分 —— 数据完整性的自检。"""
    box = collector.parse_boxscore(boxscore_payload)

    assert player_points_sum(box.home_players) == box.home.score
    assert player_points_sum(box.away_players) == box.away.score


def test_parse_boxscore_extracts_periods(collector, boxscore_payload):
    """fixture 是双加时比赛 -> 6 个 period（含 2 个 OVERTIME）。

    不能截断到 4 个 —— 总分必须包含加时。
    """
    box = collector.parse_boxscore(boxscore_payload)

    assert len(box.home.periods) == 6
    assert box.home.periods[0][0] == 1
    # 常规时间 4 节 + 加时 2 节，分节之和应等于球队得分
    assert sum(score for _, score in box.home.periods) == box.home.score


def test_parse_boxscore_status_is_final(collector, boxscore_payload):
    box = collector.parse_boxscore(boxscore_payload)

    assert box.status == "final"


def test_parse_boxscore_commence_time_is_aware_utc(collector, boxscore_payload):
    box = collector.parse_boxscore(boxscore_payload)

    assert box.commence_time is not None
    assert box.commence_time.tzinfo is not None
    assert box.commence_time.utcoffset().total_seconds() == 0


def test_total_points_sums_both_teams(collector, boxscore_payload):
    box = collector.parse_boxscore(boxscore_payload)

    assert total_points(box) == box.home.score + box.away.score
    assert 150 < total_points(box) < 320


# ── scoreboard 解析 ───────────────────────────────────────


def test_parse_scoreboard_extracts_game_ids(collector):
    games = [{
        "gameId": "0022600064",
        "gameStatus": 3,
        "gameTimeUTC": "2026-11-28T00:00:00Z",
        "homeTeam": {"teamId": 1610612752, "teamTricode": "NYK", "score": 105,
                     "periods": [{"period": 1, "score": 21}]},
        "awayTeam": {"teamId": 1610612748, "teamTricode": "MIA", "score": 108,
                     "periods": [{"period": 1, "score": 31}]},
    }]

    summaries = collector.parse_scoreboard(games)

    assert len(summaries) == 1
    assert summaries[0].game_id == "0022600064"
    assert summaries[0].home_tricode == "NYK"
    assert summaries[0].away_tricode == "MIA"
    assert summaries[0].status == "final"
    assert summaries[0].commence_time.tzinfo is not None


def test_parse_scoreboard_marks_live_games(collector):
    games = [{
        "gameId": "0022600070", "gameStatus": 2,
        "homeTeam": {"teamId": 1, "teamTricode": "PHX"},
        "awayTeam": {"teamId": 2, "teamTricode": "DAL"},
    }]

    summaries = collector.parse_scoreboard(games)

    assert summaries[0].status == "live"


# ── 网络（真实 CDN）────────────────────────────────────────


@pytest.mark.network
def test_fetch_scoreboard_returns_todays_games(collector):
    games = collector.fetch_scoreboard()

    assert isinstance(games, list)
    assert len(games) > 0


@pytest.mark.network
def test_fetch_boxscore_matches_fixture_structure(collector):
    box = collector.fetch_boxscore("0022500001")

    assert box.game_id == "0022500001"
    assert len(box.home_players) > 5
    assert player_points_sum(box.home_players) == box.home.score


@pytest.mark.network
def test_fetch_boxscore_rejects_missing_game(collector):
    from backend.collectors.http import HttpStatusError

    with pytest.raises(HttpStatusError):
        collector.fetch_boxscore("9999999999")


@pytest.mark.network
def test_fetch_playbyplay_returns_actions(collector):
    actions = collector.fetch_playbyplay("0022500001")

    assert isinstance(actions, list)
    assert len(actions) > 100
