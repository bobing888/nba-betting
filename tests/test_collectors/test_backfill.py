"""历史回填测试。

核心是 **game_id 映射** —— 两套 ID 体系的桥接，映射错了整个回测就废了。
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.collectors.backfill import (
    BackfillResult,
    GameIdMapper,
    HistoryBackfiller,
    InsufficientDiskSpace,
    parse_schedule,
)
from backend.collectors.nba_teams import TEAMS, tricode_from_full_name
from backend.collectors.oddsgap import OddsGapCollector
from backend.core.db import get_engine, get_session_factory, init_db
from backend.core.timeutil import game_date_et
from backend.models.game import Game, Team
from backend.models.totals import TotalLine

FIXTURES = Path(__file__).parent.parent / "fixtures"
SCHEDULE_FIXTURE = FIXTURES / "nba_league_schedule.json"
ODDSGAP_FIXTURE = FIXTURES / "oddsgap_sample.csv"


@pytest.fixture
def schedule_games():
    payload = json.loads(SCHEDULE_FIXTURE.read_text(encoding="utf-8"))
    return parse_schedule(payload)


@pytest.fixture
def mapper(schedule_games):
    return GameIdMapper(schedule_games)


@pytest.fixture
def oddsgap_rows():
    raw = ODDSGAP_FIXTURE.read_bytes()
    return OddsGapCollector().parse(raw)


@pytest.fixture
def session_factory(tmp_db_path):
    engine = get_engine(f"sqlite:///{tmp_db_path}")
    init_db(engine)
    factory = get_session_factory(engine)
    yield factory
    engine.dispose()


# ── 队参考数据 ─────────────────────────────────────────────


def test_team_table_has_exactly_thirty_nba_teams():
    assert len(TEAMS) == 30


def test_team_table_excludes_non_nba_teams():
    """官方赛程 JSON 里混了 `LON London Lions` —— 过滤掉了。"""
    assert "LON" not in TEAMS


def test_tricode_from_full_name_handles_irregular_names():
    """`New Orleans Pelicans` 不是 NOP 的直译，必须靠查表。"""
    assert tricode_from_full_name("New Orleans Pelicans") == "NOP"
    assert tricode_from_full_name("Oklahoma City Thunder") == "OKC"
    assert tricode_from_full_name("Philadelphia 76ers") == "PHI"
    assert tricode_from_full_name("LA Clippers") == "LAC"


def test_tricode_from_full_name_returns_original_when_unknown():
    assert tricode_from_full_name("Unknown Team") == "UNKNOWN TEAM"


# ── 赛程解析 ───────────────────────────────────────────────


def test_parse_schedule_returns_regular_season_games(schedule_games):
    """1,206 场 00226* 里，有 6 场是 NBA Cup 淘汰赛（队伍未定，tricode 为空）。

    解析器正确跳过它们 -> 1,200 场有明确队伍的常规赛。
    """
    assert len(schedule_games) == 1200


def test_parse_schedule_only_includes_00226_games(schedule_games):
    assert all(g.game_id.startswith("00226") for g in schedule_games)


def test_parse_schedule_commence_times_are_aware_utc(schedule_games):
    assert all(g.commence_time.tzinfo is not None for g in schedule_games)
    assert all(g.commence_time.utcoffset().total_seconds() == 0
               for g in schedule_games)


def test_parse_schedule_game_dates_are_dates(schedule_games):
    assert all(not isinstance(g.game_date, datetime) for g in schedule_games)


# ── game_id 映射 ───────────────────────────────────────────


def test_mapper_finds_known_game(mapper):
    """0022600001 = BOS @ DET, 开赛 2026-10-20T19:00:00Z。"""
    hit = mapper.find(
        datetime(2026, 10, 20, 19, 0, tzinfo=timezone.utc),
        game_date_et(datetime(2026, 10, 20, 19, 0, tzinfo=timezone.utc)),
        "BOS", "DET",
    )

    assert hit is not None
    assert hit.game_id == "0022600001"


def test_mapper_returns_none_for_unknown_game(mapper):
    assert mapper.find(
        datetime(2026, 10, 20, 19, 0, tzinfo=timezone.utc),
        game_date_et(datetime(2026, 10, 20, 19, 0, tzinfo=timezone.utc)),
        "XXX", "YYY",
    ) is None


def test_mapper_matches_all_real_oddsgap_games(mapper, oddsgap_rows):
    """**核心验收**：theoddsgap 的 43 场必须 100% 映射到 NBA 官方 game_id。

    这是整个回测的地基 —— 映射不上就等于没有训练数据。
    """
    seen = {}
    for row in oddsgap_rows:
        seen.setdefault(row.source_ref, row)

    matched = 0
    missed = []
    for source_ref, row in seen.items():
        if row.commence_time is None:
            continue
        away = tricode_from_full_name(row.away)
        home = tricode_from_full_name(row.home)
        hit = mapper.find(
            row.commence_time,
            game_date_et(row.commence_time),
            away, home,
        )
        if hit is not None:
            matched += 1
        else:
            missed.append((source_ref, row.away, row.home))

    assert matched == len(seen), f"unmatched: {missed}"
    assert matched == 43


def test_mapper_handles_swapped_slug_ordering(mapper, oddsgap_rows):
    """实测 43 场里有 15 场 slug 顺序与 away/home 列相反。

    映射必须用**列**（away/home）而不是 slug，否则这 15 场会全错。
    """
    swapped = []
    for row in oddsgap_rows:
        tail = row.source_ref.split("-", 4)[4]
        slugs = [s for s in tail.split("-") if s]
        if len(slugs) != 2:
            continue
        away = tricode_from_full_name(row.away)
        home = tricode_from_full_name(row.home)
        expected = f"{away}{home}".lower().replace(" ", "")
        if "".join(slugs).replace(" ", "") != expected:
            swapped.append(row.source_ref)

    assert swapped, "fixture 应该包含顺序相反的 case"
    # 每场都必须能映射上
    for source_ref in swapped:
        row = next(r for r in oddsgap_rows if r.source_ref == source_ref)
        hit = mapper.find(
            row.commence_time, game_date_et(row.commence_time),
            tricode_from_full_name(row.away), tricode_from_full_name(row.home),
        )
        assert hit is not None, source_ref


# ── 回填 ───────────────────────────────────────────────────


def test_backfill_persists_total_lines(session_factory, mapper, oddsgap_rows):
    backfiller = HistoryBackfiller(session_factory, mapper, disk_path="/")
    result = backfiller.backfill_rows(oddsgap_rows)

    assert result.inserted == 7514
    assert result.skipped_unmatched == 0

    with session_factory() as s:
        assert s.query(TotalLine).count() == 7514


def test_backfill_creates_games_and_teams(session_factory, mapper, oddsgap_rows):
    backfiller = HistoryBackfiller(session_factory, mapper, disk_path="/")
    backfiller.backfill_rows(oddsgap_rows)

    with session_factory() as s:
        assert s.query(Game).count() == 43
        assert s.query(Team).count() >= 20


def test_backfill_is_idempotent(session_factory, mapper, oddsgap_rows):
    """重跑不会重复插入 —— 唯一约束 + 显式查重。"""
    backfiller = HistoryBackfiller(session_factory, mapper, disk_path="/")
    first = backfiller.backfill_rows(oddsgap_rows)
    second = backfiller.backfill_rows(oddsgap_rows)

    assert first.inserted == 7514
    assert second.inserted == 0
    assert second.skipped_duplicate == 7514

    with session_factory() as s:
        assert s.query(TotalLine).count() == 7514


def test_backfill_stores_pinnacle_open_reference(session_factory, mapper, oddsgap_rows):
    backfiller = HistoryBackfiller(session_factory, mapper, disk_path="/")
    backfiller.backfill_rows(oddsgap_rows)

    with session_factory() as s:
        rows = s.query(TotalLine).filter(
            TotalLine.pinnacle_open_line.isnot(None)
        ).count()
        assert rows > 0


def test_backfill_skips_unmatched_games(session_factory, mapper, oddsgap_rows):
    """无法匹配的行记入 skipped，不报错、不中断。"""
    broken = [r for r in oddsgap_rows if r.source_ref == oddsgap_rows[0].source_ref][0]
    import dataclasses

    unmatched = dataclasses.replace(
        broken, away="Totally Fake Team", home="Another Fake Team"
    )

    backfiller = HistoryBackfiller(session_factory, mapper, disk_path="/")
    result = backfiller.backfill_rows([unmatched])

    assert result.inserted == 0
    assert result.skipped_unmatched == 1
    assert result.unmatched_refs


def test_backfill_respects_disk_space_limit(session_factory, mapper, oddsgap_rows):
    """磁盘不足 -> 抛异常且**不写任何行**（半截数据比没数据更危险）。"""
    backfiller = HistoryBackfiller(
        session_factory, mapper, min_free_disk_gib=99999, disk_path="/"
    )

    with pytest.raises(InsufficientDiskSpace):
        backfiller.backfill_rows(oddsgap_rows)

    with session_factory() as s:
        assert s.query(TotalLine).count() == 0


def test_backfill_result_as_dict_has_all_counters():
    result = BackfillResult(inserted=1, skipped_unmatched=2)

    d = result.as_dict()

    assert d["inserted"] == 1
    assert d["skipped_unmatched"] == 2
    assert "skipped_duplicate" in d
    assert "games_created" in d
