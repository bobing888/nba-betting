"""TheOddsGap 采集器测试。

用真实下载的 CSV fixture（`tests/fixtures/oddsgap_sample.csv`）——
不是手编的假数据，因为空值格式、时间戳格式这些坑只有真实数据才暴露。
"""

import dataclasses
from datetime import timezone
from pathlib import Path

import pytest

from backend.collectors.oddsgap import OddsGapCollector, TotalLineRow

FIXTURE = Path(__file__).parent.parent / "fixtures" / "oddsgap_sample.csv"


@pytest.fixture
def raw_csv():
    return FIXTURE.read_bytes()


@pytest.fixture
def collector():
    return OddsGapCollector()


@pytest.fixture
def rows(collector, raw_csv):
    return collector.parse(raw_csv)


# ── 过滤 ───────────────────────────────────────────────────


def test_parse_filters_to_total_market_only(rows):
    """只保留 totals —— ml(1718) 和 spread(5596) 必须被丢掉。"""
    assert rows
    assert all(r.side in ("over", "under") for r in rows)
    # 真实 CSV 里 total 是 7514 行
    assert len(rows) == 7514


def test_parse_covers_all_twenty_books(rows):
    assert len({r.book for r in rows}) == 20


def test_parse_has_balanced_over_and_under(rows):
    """over 和 under 必须完全对称 —— 单侧数据没法去水。"""
    over = [r for r in rows if r.side == "over"]
    under = [r for r in rows if r.side == "under"]
    assert len(over) == len(under) == 3757


def test_parse_groups_rows_into_games(rows):
    assert len({r.source_ref for r in rows}) == 43


# ── 字段提取 ───────────────────────────────────────────────


def test_parse_extracts_over_and_under_sides_for_same_line(rows):
    """同一条线上 over 和 under 都存在（去水的前提）。"""
    groups = {}
    for r in rows:
        key = (r.source_ref, r.book, r.line)
        groups.setdefault(key, set()).add(r.side)

    pairs = [g for g in groups.values() if g == {"over", "under"}]
    assert len(pairs) > 100


def test_parse_maps_pinnacle_open_fields(rows):
    """Pinnacle 锐盘开盘基准必须被抽出来。"""
    assert any(r.pinnacle_open_line is not None for r in rows)
    assert any(r.pinnacle_open_price is not None for r in rows)
    assert any(r.pinnacle_open_ts is not None for r in rows)


def test_parse_pinnacle_open_line_is_plausible(rows):
    """Pinnacle 开盘线应在合理区间（NBA 总分 200-280）。"""
    lines = [r.pinnacle_open_line for r in rows if r.pinnacle_open_line is not None]
    assert 200 < min(lines) < 260
    assert 220 < max(lines) < 280


def test_parse_keeps_american_odds_negative_sign(rows):
    """美式赔率负号要保留（-110 不是 110）。"""
    negatives = [r.open_odds for r in rows if r.open_odds is not None and r.open_odds < 0]
    assert len(negatives) > 1000


def test_parse_extracts_open_and_close_odds(rows):
    assert any(r.open_odds is not None for r in rows)
    assert any(r.close_odds is not None for r in rows)


def test_parse_parses_timestamps_as_aware_utc(rows):
    """所有时间戳必须是 aware UTC。"""
    stamps = [r.open_ts for r in rows if r.open_ts is not None]
    assert stamps
    assert all(s.tzinfo is not None for s in stamps)
    assert all(s.utcoffset().total_seconds() == 0 for s in stamps)


def test_parse_commence_time_is_aware_utc(rows):
    stamps = [r.commence_time for r in rows if r.commence_time is not None]
    assert stamps
    assert all(s.tzinfo is not None for s in stamps)
    assert all(s.utcoffset() == timezone.utc.utcoffset(None) for s in stamps)


def test_parse_extracts_movement_pp(rows):
    assert any(r.movement_pp is not None for r in rows)


def test_parse_extracts_away_and_home_team_names(rows):
    assert all(r.away for r in rows)
    assert all(r.home for r in rows)
    assert all(r.away != r.home for r in rows)


def test_parse_source_ref_is_the_oddsgap_game_id(rows):
    """source_ref 保留 theoddsgap 自己的 id（映射失败时能回溯）。"""
    assert all(r.source_ref.startswith("nba-") for r in rows)


# ── 空值处理 ───────────────────────────────────────────────


def test_parse_handles_empty_movement_pp(collector):
    """空字符串的 movement_pp -> None（不抛异常）。"""
    csv_text = (
        "sport,away,home,commence_time,market,side,line,book,"
        "earliest_ts,earliest_american_odds,close_ts,close_american_odds,"
        "movement_pp,close_best_flag,marks,pinn_open_state,"
        "pinn_open_line,pinn_open_price,pinn_open_ts,game_id\n"
        "basketball_nba,BOS,DET,2026-10-20T19:00:00Z,total,over,220.5,draftkings,"
        "2026-10-20T13:00:30Z,-110,2026-10-20T18:00:00Z,-115,,1,,pinn_open,"
        "220.5,-107,2026-09-28T15:00:24Z,nba-2026-10-20-bostonceltics-detroitpistons\n"
    )

    parsed = collector.parse(csv_text.encode())

    assert len(parsed) == 1
    assert parsed[0].movement_pp is None
    assert parsed[0].open_odds == -110.0
    assert parsed[0].close_odds == -115.0


def test_parse_handles_empty_pinnacle_fields(collector):
    """Pinnacle 字段为空时 -> None。"""
    csv_text = (
        "sport,away,home,commence_time,market,side,line,book,"
        "earliest_ts,earliest_american_odds,close_ts,close_american_odds,"
        "movement_pp,close_best_flag,marks,pinn_open_state,"
        "pinn_open_line,pinn_open_price,pinn_open_ts,game_id\n"
        "basketball_nba,BOS,DET,2026-10-20T19:00:00Z,total,over,220.5,draftkings,"
        "2026-10-20T13:00:30Z,-110,2026-10-20T18:00:00Z,-115,1.5,1,,none,,,,"
        "nba-2026-10-20-bostonceltics-detroitpistons\n"
    )

    parsed = collector.parse(csv_text.encode())

    assert len(parsed) == 1
    assert parsed[0].pinnacle_open_line is None
    assert parsed[0].pinnacle_open_price is None
    assert parsed[0].pinnacle_open_ts is None


def test_parse_skips_rows_with_missing_line(collector):
    """line 缺失的行直接跳过。"""
    csv_text = (
        "sport,away,home,commence_time,market,side,line,book,"
        "earliest_ts,earliest_american_odds,close_ts,close_american_odds,"
        "movement_pp,close_best_flag,marks,pinn_open_state,"
        "pinn_open_line,pinn_open_price,pinn_open_ts,game_id\n"
        "basketball_nba,BOS,DET,2026-10-20T19:00:00Z,total,over,,draftkings,"
        "2026-10-20T13:00:30Z,-110,2026-10-20T18:00:00Z,-115,,1,,pinn_open,"
        "220.5,-107,2026-09-28T15:00:24Z,nba-x\n"
        "basketball_nba,BOS,DET,2026-10-20T19:00:00Z,total,over,220.5,draftkings,"
        "2026-10-20T13:00:30Z,-110,2026-10-20T18:00:00Z,-115,,1,,pinn_open,"
        "220.5,-107,2026-09-28T15:00:24Z,nba-y\n"
    )

    parsed = collector.parse(csv_text.encode())

    assert len(parsed) == 1
    assert parsed[0].source_ref == "nba-y"


def test_parse_skips_rows_with_unknown_side(collector):
    csv_text = (
        "sport,away,home,commence_time,market,side,line,book,"
        "earliest_ts,earliest_american_odds,close_ts,close_american_odds,"
        "movement_pp,close_best_flag,marks,pinn_open_state,"
        "pinn_open_line,pinn_open_price,pinn_open_ts,game_id\n"
        "basketball_nba,BOS,DET,2026-10-20T19:00:00Z,total,both,220.5,draftkings,"
        "2026-10-20T13:00:30Z,-110,2026-10-20T18:00:00Z,-115,,1,,pinn_open,"
        "220.5,-107,2026-09-28T15:00:24Z,nba-x\n"
    )

    assert collector.parse(csv_text.encode()) == []


def test_parse_empty_csv_returns_empty_list(collector):
    header = (
        "sport,away,home,commence_time,market,side,line,book,"
        "earliest_ts,earliest_american_odds,close_ts,close_american_odds,"
        "movement_pp,close_best_flag,marks,pinn_open_state,"
        "pinn_open_line,pinn_open_price,pinn_open_ts,game_id\n"
    )

    assert collector.parse(header.encode()) == []


# ── 关键认知：earliest_ts != 开盘时刻 ──────────────────────


def test_pinnacle_open_timestamp_is_per_game(rows):
    """Pinnacle 开盘时刻是**每场比赛一个值**，同一场内所有博彩公司共享。

    实测 12 个不同的 pinn_open_ts —— 对应 12 场（或少数几场）比赛，
    而不是「全数据集只有一个」。

    这是它能当「市场开盘基准」的根本原因：
    同一场比赛里，Pinnacle 的开盘价/开盘时刻对所有 book 是**同一份**，
    所以可以作为横跨 20 家公司的统一基准。
    """
    by_game = {}
    for r in rows:
        if r.pinnacle_open_ts is not None:
            by_game.setdefault(r.source_ref, set()).add(r.pinnacle_open_ts)

    assert len(by_game) > 0
    # 同一场内 Pinnacle 开盘时刻唯一
    for game_id, stamps in by_game.items():
        assert len(stamps) == 1, f"{game_id} has {len(stamps)} pinnacle open ts"


def test_pinnacle_open_differs_from_earliest_across_books(rows):
    """earliest_ts 每家不同；pinn_open_ts 同场内统一。

    对比两种口径的「分散度」—— 证明用 pinn_open_* 做基准才有意义。
    """
    # earliest_ts：同场内各 book 不同
    earliest_by_game = {}
    for r in rows:
        if r.open_ts is not None:
            earliest_by_game.setdefault(r.source_ref, set()).add(r.open_ts)
    games_with_multiple_earliest = [
        g for g, s in earliest_by_game.items() if len(s) > 1
    ]
    assert len(games_with_multiple_earliest) > 0

    # pinn_open_ts：同场内统一（见上一个测试）


def test_pinnacle_open_gap_spans_days_not_seconds(rows):
    """Pinnacle 开盘与 earliest_ts 的差距是**天级**，不是秒级。

    实测 gap 范围 -23.2 ~ +71.8 天，中位数 -0.6 天。
    这证明 earliest_ts 和真实开盘价**不是一回事**。
    """
    pairs = [
        (r.pinnacle_open_ts, r.open_ts)
        for r in rows
        if r.pinnacle_open_ts is not None and r.open_ts is not None
    ]
    assert len(pairs) > 100

    gaps_days = [(p - o).total_seconds() / 86400 for p, o in pairs]
    assert min(gaps_days) < -20
    assert max(gaps_days) > 70
    # 差距确实是天级
    assert max(abs(g) for g in gaps_days) > 1


def test_total_line_row_is_immutable(rows):
    """dataclass(frozen=True) —— 下游不能误改数据。"""
    row = rows[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        row.line = 999.0


def test_total_line_row_type_annotation():
    assert TotalLineRow.__dataclass_fields__.keys() >= {
        "source", "source_ref", "book", "line", "side", "open_odds",
        "close_odds", "movement_pp", "pinnacle_open_line",
    }


# ── 网络 ───────────────────────────────────────────────────


@pytest.mark.network
def test_download_returns_bytes(collector):
    raw = collector.download()

    assert len(raw) > 1_000_000
    assert b"pinn_open_line" in raw[:2000]
    assert b"market" in raw[:2000]


@pytest.mark.network
def test_fetch_totals_returns_seven_thousand_rows(collector):
    rows = collector.fetch_totals()

    assert len(rows) > 7000
    assert len({r.book for r in rows}) == 20
