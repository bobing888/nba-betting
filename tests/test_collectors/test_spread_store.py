"""让分盘口落库 + 热门信号读取。

## 职责

1. 把 `OddsGapCollector.parse_spreads` 的结果写进 `spread_line` 表
2. 从 `spread_line` 读出每场的**开盘主队让分**（`open_favorite_margin`）
   —— 这是「主队大热门 → Over」edge 的输入

## 为什么存开盘让分而不是收盘

收盘让分是赛后信息，用它筛选等于用结果下注。
开盘让分（`open_ts` 时刻）是赛前信息 —— 可下注。

## game_id 映射

theoddsgap 的 `game_id` 不是 NBA 官方 id（是 `nba-2026-10-20-bos-lal` 这种 slug），
而 `spread_line.game_id` 有外键指向 `game.game_id`。
所以必须靠**队名 + 日期**找到对应比赛 —— 与 `HistoryBackfiller` 同一套口径。

## 幂等

唯一键 `(game_id, source, book, line, side)`，
重复落库不产生重复行 —— 补数据要能反复跑。
"""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from sqlalchemy import select

from backend.collectors.oddsgap import SpreadLineRow
from backend.collectors.spread_store import SpreadStore
from backend.core.db import get_engine, get_session_factory, init_db
from backend.models.game import Game, Team
from backend.models.totals import SpreadLine


@pytest.fixture
def session(tmp_db_path):
    """用**临时 SQLite**（项目约定：测试不碰真实 data/nba.db）。

    真实库里已有历史回填的让分行（`0022600001` 等），
    共享 DB 会让测试的共识计算读到生产数据 —— 必须隔离。
    """
    engine = get_engine(f"sqlite:///{tmp_db_path}")
    # 建表（幂等）—— 新表（如 spread_line）必须先存在，
    # 否则测试会报 "no such table"。
    init_db(engine)
    factory = get_session_factory(engine)
    with factory() as s:
        yield s
        s.rollback()
        s.close()
    engine.dispose()


def _make_game(session, game_id="0022600001", home="BOS", away="LAL"):
    """建测试用比赛 + 球队（临时库，没有真实数据）。"""
    if session.get(Game, game_id) is not None:
        return

    existing = {t.tricode for t in session.execute(select(Team)).scalars()}
    needed = [t for t in (home, away) if t not in existing]
    if needed:
        session.add(
            Team(team_id=100 + len(needed), tricode=needed[0], city="Test", name=needed[0])
        )
        if len(needed) > 1:
            session.add(
                Team(team_id=200, tricode=needed[1], city="Test", name=needed[1])
            )
        session.flush()

    teams = {t.tricode: t for t in session.execute(select(Team)).scalars()}
    g = Game(
        game_id=game_id,
        season="2025-26",
        game_date=date(2026, 1, 1),
        home_team_id=teams[home].team_id,
        away_team_id=teams[away].team_id,
        home_score=110,
        away_score=105,
        status="STATUS_FINAL",
    )
    session.add(g)
    session.flush()


def _row(game_id="0022600001", line=-6.5, side="home", book="betmgm"):
    """造一条 theoddsgap 让分行（game_id 用官方 id，便于测试直接命中）。"""
    return SpreadLineRow(
        source="theoddsgap",
        source_ref=f"nba-{game_id}",
        book=book,
        line=line,
        side=side,
        open_odds=-110.0,
        open_ts=datetime(2025, 12, 31, 12, 0, tzinfo=timezone.utc),
        close_odds=-110.0,
        close_ts=None,
        movement_pp=0.0,
        close_best_flag=False,
        away="Los Angeles Lakers",
        home="Boston Celtics",
        commence_time=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc),
        game_id=game_id,
    )


class TestSpreadStore:
    def test_store_writes_spread_line(self, session) -> None:
        _make_game(session)
        store = SpreadStore(session)
        result = store.store([_row()])

        assert result.written == 1
        row = session.execute(select(SpreadLine)).scalars().first()
        assert row is not None
        assert row.line == -6.5
        assert row.side == "home"

    def test_store_is_idempotent(self, session) -> None:
        """重复落库不产生重复行。"""
        _make_game(session)
        store = SpreadStore(session)
        store.store([_row()])
        result2 = store.store([_row()])

        assert result2.written == 0
        assert len(session.execute(select(SpreadLine)).scalars().all()) == 1

    def test_store_skips_unknown_game(self, session) -> None:
        """比赛没入库 -> 跳过并计数，不能整批中断。"""
        store = SpreadStore(session)
        result = store.store([_row(game_id="0029999999")])

        assert result.written == 0
        assert result.skipped_unknown_game == 1

    def test_home_favorite_margin_is_positive_when_home_favorite(self, session) -> None:
        """主队让分（line<0）-> margin > 0。"""
        _make_game(session)
        store = SpreadStore(session)
        store.store([_row()])

        margin = store.open_favorite_margin("0022600001")
        assert margin is not None
        assert margin == pytest.approx(6.5)

    def test_open_favorite_margin_none_when_no_data(self, session) -> None:
        store = SpreadStore(session)
        assert store.open_favorite_margin("0022600001") is None

    def test_open_margin_uses_consensus_across_books(self, session) -> None:
        """多公司时取共识（出现次数最多的让分幅度）。"""
        _make_game(session)
        store = SpreadStore(session)
        store.store([
            _row(line=-6.5, book="betmgm"),
            _row(line=-6.5, book="draftkings"),
            _row(line=-3.5, book="fanduel"),
        ])

        margin = store.open_favorite_margin("0022600001")
        assert margin == pytest.approx(6.5)

    def test_open_margin_ignores_away_side_rows(self, session) -> None:
        """away 侧的 line 是相反数，不能混进共识。

        theoddsgap 同一场让分有 home/away 两行：
        home 行 line=-6.5，away 行 line=+6.5。
        混算会让共识变成 0（互相抵消）。
        """
        _make_game(session)
        store = SpreadStore(session)
        store.store([
            _row(line=-6.5, side="home", book="betmgm"),
            _row(line=6.5, side="away", book="betmgm"),
        ])

        margin = store.open_favorite_margin("0022600001")
        assert margin == pytest.approx(6.5)
