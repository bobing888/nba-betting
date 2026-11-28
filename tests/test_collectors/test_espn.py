"""ESPN 采集器测试。

用真实抓下来的 fixture（`tests/fixtures/espn_*.json`）。
"""

import json
from pathlib import Path

import pytest

from backend.collectors.espn import (
    EspnCollector,
    _american_to_decimal,
    _to_decimal,
    _to_line,
)

FIXTURES = Path(__file__).parent.parent / "fixtures"
CORE_ODDS_FIXTURE = FIXTURES / "espn_core_odds_401909326.json"
SCOREBOARD_FIXTURE = FIXTURES / "espn_scoreboard.json"


@pytest.fixture
def core_odds_payload():
    return json.loads(CORE_ODDS_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def scoreboard_payload():
    return json.loads(SCOREBOARD_FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture
def collector():
    return EspnCollector()


# ── 赔率换算 ───────────────────────────────────────────────


def test_american_to_decimal_negative():
    """-110 -> 1.909"""
    assert abs(_american_to_decimal(-110) - 1.9090909) < 1e-6


def test_american_to_decimal_positive():
    """+130 -> 1.769"""
    assert abs(_american_to_decimal(130) - 1.7692308) < 1e-6


def test_american_to_decimal_handles_none_and_zero():
    assert _american_to_decimal(None) is None
    assert _american_to_decimal(0) is None
    assert _american_to_decimal("bad") is None


def test_to_decimal_prefers_decimal_field():
    node = {"decimal": 1.9, "american": "-110"}
    assert _to_decimal(node) == 1.9


def test_to_decimal_falls_back_to_american():
    node = {"american": "-110"}
    assert abs(_to_decimal(node) - 1.9090909) < 1e-6


def test_to_decimal_handles_non_dict():
    assert _to_decimal("x") is None
    assert _to_decimal(None) is None


def test_to_line_reads_string_value():
    """ESPN 的 total 节点里是**字符串** '232.5'。"""
    assert _to_line({"american": "232.5"}) == 232.5


def test_to_line_returns_none_for_empty():
    assert _to_line({}) is None
    assert _to_line(None) is None


# ── 赛程解析 ───────────────────────────────────────────────


def test_parse_scoreboard_extracts_games(collector, scoreboard_payload):
    games = collector.parse_games(scoreboard_payload["events"])

    assert len(games) == 11
    assert all(g.espn_event_id.isdigit() for g in games)


def test_parse_scoreboard_extracts_teams_and_scores(collector, scoreboard_payload):
    games = collector.parse_games(scoreboard_payload["events"])

    for game in games:
        assert game.home_tricode
        assert game.away_tricode
        assert game.home_tricode != game.away_tricode


def test_parse_scoreboard_commence_time_is_aware_utc(collector, scoreboard_payload):
    games = collector.parse_games(scoreboard_payload["events"])

    assert games
    assert all(g.commence_time is not None for g in games)
    assert all(g.commence_time.tzinfo is not None for g in games)


def test_site_scoreboard_has_no_odds_field(scoreboard_payload):
    """实测结论：site API 的 competitions 里**没有** odds 字段。

    盘口只在 core API 上。这条测试锁住这个事实，
    防止有人误以为 site API 能拿盘口。
    """
    for event in scoreboard_payload["events"]:
        for comp in event.get("competitions") or []:
            assert "odds" not in comp


# ── core API 盘口解析 ──────────────────────────────────────


def test_parse_core_odds_returns_total_lines(collector, core_odds_payload):
    lines = collector.parse_core_odds("401909326", "401909326", core_odds_payload)

    assert len(lines) == 1
    assert lines[0].book == "Draft Kings"


def test_parse_core_odds_extracts_current_line_and_odds(collector, core_odds_payload):
    lines = collector.parse_core_odds("401909326", "401909326", core_odds_payload)
    line = lines[0]

    assert line.line == 221.5
    assert abs(line.over_odds - 1.9) < 1e-6
    assert abs(line.under_odds - 1.9) < 1e-6


def test_parse_core_odds_extracts_open_line(collector, core_odds_payload):
    """open.total 给出开盘总分线 —— ESPN 独有，不用猜哪列是真开盘。"""
    lines = collector.parse_core_odds("401909326", "401909326", core_odds_payload)
    line = lines[0]

    assert line.open_line == 232.5
    assert abs(line.open_over_odds - 1.9) < 1e-6
    assert abs(line.open_under_odds - 1.9) < 1e-6


def test_parse_core_odds_extracts_close_line(collector, core_odds_payload):
    lines = collector.parse_core_odds("401909326", "401909326", core_odds_payload)
    line = lines[0]

    assert line.close_line == 221.5


def test_parse_core_odds_line_movement_is_visible(collector, core_odds_payload):
    """开盘 232.5 -> 收盘 221.5，下降 11 分 —— 这就是要捕捉的信号。"""
    lines = collector.parse_core_odds("401909326", "401909326", core_odds_payload)
    line = lines[0]

    assert line.open_line - line.close_line == 11.0


def test_parse_core_odds_skips_items_without_total(collector):
    """只有 moneyline/spread 的项要被跳过。"""
    payload = {
        "items": [{
            "provider": {"id": "1", "name": "Fake"},
            "details": "NY -2.5",
            "spread": -2.5,
            "moneyLineWinner": "NY",
        }]
    }

    assert collector.parse_core_odds("1", "1", payload) == []


def test_parse_core_odds_falls_back_to_top_level_over_under(collector):
    """current 缺失时用顶层 overUnder/overOdds/underOdds 兜底。"""
    payload = {
        "items": [{
            "provider": {"id": "100", "name": "Draft Kings"},
            "overUnder": 220.0,
            "overOdds": -110.0,
            "underOdds": -110.0,
        }]
    }

    lines = collector.parse_core_odds("1", "1", payload)

    assert len(lines) == 1
    assert lines[0].line == 220.0
    assert abs(lines[0].over_odds - 1.9090909) < 1e-6


def test_parse_core_odds_handles_empty_payload(collector):
    assert collector.parse_core_odds("1", "1", {"items": []}) == []
    assert collector.parse_core_odds("1", "1", {}) == []


# ── 网络 ───────────────────────────────────────────────────


@pytest.mark.network
def test_fetch_scoreboard_returns_events(collector):
    events = collector.fetch_scoreboard()

    assert isinstance(events, list)


@pytest.mark.network
def test_fetch_team_schedule_returns_season_games(collector):
    events = collector.fetch_team_schedule("OKC", season=2026)

    assert len(events) > 30


@pytest.mark.network
def test_fetch_core_odds_returns_provider(collector):
    payload = collector.fetch_core_odds("401909326", "401909326")

    assert payload
    assert payload["items"][0]["provider"]["name"]


@pytest.mark.network
def test_fetch_core_odds_returns_total_market(collector):
    """core API **确实有** totals —— 这是它比 site API 强的地方。"""
    lines = collector.fetch_totals("401909326", "401909326")

    assert len(lines) > 0
    assert lines[0].line is not None
    assert lines[0].over_odds is not None
    assert lines[0].under_odds is not None


@pytest.mark.network
def test_fetch_core_odds_returns_none_for_bad_event(collector):
    assert collector.fetch_core_odds("000000000", "000000000") is None
