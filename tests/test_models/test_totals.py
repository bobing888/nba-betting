"""ORM 模型测试 —— 约束是数据质量的第一道防线。

重点验证三件事：
1. **唯一约束** —— 同一盘口行不能重复插入（回填要能安全重跑）
2. **CheckConstraint** —— side 只能是 over/under（只做大小分）
3. **append-only** —— OddsSnapshot 允许同一场比赛多个时间点
"""

from datetime import date, datetime, timezone

import pytest
from sqlalchemy.exc import IntegrityError

from backend.core.db import get_engine, get_session_factory, init_db
from backend.models.game import Game, Team
from backend.models.player import Player, PlayerGameStat
from backend.models.totals import OddsSnapshot, TotalLine


@pytest.fixture
def session(tmp_db_path):
    engine = get_engine(f"sqlite:///{tmp_db_path}")
    init_db(engine)
    factory = get_session_factory(engine)
    with factory() as s:
        yield s
    engine.dispose()


@pytest.fixture
def team_and_game(session):
    home = Team(team_id=1610612737, tricode="BOS", city="Boston", name="Celtics",
                conference="East")
    away = Team(team_id=1610612765, tricode="DET", city="Detroit", name="Pistons",
                conference="East")
    session.add_all([home, away])
    session.flush()

    game = Game(
        game_id="0022600123",
        season="2026-27",
        game_date=date(2026, 11, 27),
        home_team_id=home.team_id,
        away_team_id=away.team_id,
        status="final",
    )
    session.add(game)
    session.flush()
    return home, away, game


# ── Game / Team ────────────────────────────────────────────


def test_game_id_is_unique(session, team_and_game):
    _, _, game = team_and_game
    duplicate = Game(
        game_id=game.game_id,
        season="2026-27",
        game_date=date(2026, 11, 28),
        home_team_id=game.home_team_id,
        away_team_id=game.away_team_id,
        status="scheduled",
    )
    session.add(duplicate)

    with pytest.raises(IntegrityError):
        session.flush()


def test_team_tricode_is_unique(session):
    session.add(Team(team_id=1, tricode="BOS", city="Boston", name="Celtics",
                      conference="East"))
    session.flush()
    session.add(Team(team_id=2, tricode="BOS", city="Boston2", name="Celtics2",
                      conference="East"))

    with pytest.raises(IntegrityError):
        session.flush()


# ── TotalLine（大小分盘口主表）──────────────────────────────


def test_total_line_rejects_side_other_than_over_under(session, team_and_game):
    _, _, game = team_and_game
    session.add(
        TotalLine(
            game_id=game.game_id,
            source="theoddsgap",
            book="draftkings",
            line=218.5,
            side="spread",  # 非法：只做大小分
            open_odds=-108.0,
        )
    )

    with pytest.raises(IntegrityError):
        session.flush()


def test_total_line_accepts_over_and_under(session, team_and_game):
    _, _, game = team_and_game
    session.add_all([
        TotalLine(game_id=game.game_id, source="theoddsgap", book="draftkings",
                  line=218.5, side="over", open_odds=-108.0),
        TotalLine(game_id=game.game_id, source="theoddsgap", book="draftkings",
                  line=218.5, side="under", open_odds=-112.0),
    ])
    session.flush()

    assert session.query(TotalLine).count() == 2


def test_total_line_unique_on_game_source_book_line_side(session, team_and_game):
    _, _, game = team_and_game
    row = TotalLine(game_id=game.game_id, source="theoddsgap", book="draftkings",
                    line=218.5, side="over", open_odds=-108.0)
    session.add(row)
    session.flush()

    session.add(
        TotalLine(game_id=game.game_id, source="theoddsgap", book="draftkings",
                  line=218.5, side="over", open_odds=-110.0)
    )

    with pytest.raises(IntegrityError):
        session.flush()


def test_total_line_same_line_different_book_is_allowed(session, team_and_game):
    _, _, game = team_and_game
    session.add_all([
        TotalLine(game_id=game.game_id, source="theoddsgap", book="draftkings",
                  line=218.5, side="over", open_odds=-108.0),
        TotalLine(game_id=game.game_id, source="theoddsgap", book="fanduel",
                  line=219.5, side="over", open_odds=-110.0),
    ])
    session.flush()

    assert session.query(TotalLine).count() == 2


def test_total_line_stores_pinnacle_open_reference(session, team_and_game):
    _, _, game = team_and_game
    session.add(
        TotalLine(
            game_id=game.game_id, source="theoddsgap", book="pinnacle",
            line=220.5, side="over", open_odds=-107.0,
            pinnacle_open_line=220.5,
            pinnacle_open_price=-107.0,
            pinnacle_open_ts=datetime(2026, 9, 28, 15, 0, 24, tzinfo=timezone.utc),
            movement_pp=1.57,
            close_odds=-115.0,
        )
    )
    session.flush()

    row = session.query(TotalLine).one()
    assert row.pinnacle_open_line == 220.5
    assert row.pinnacle_open_price == -107.0
    assert row.movement_pp == 1.57


# ── OddsSnapshot（append-only 实时归档）──────────────────────


def test_odds_snapshot_is_append_only(session, team_and_game):
    """同一场比赛同一本书，可以有多个时间点的快照。"""
    _, _, game = team_and_game
    session.add_all([
        OddsSnapshot(game_id=game.game_id, captured_at=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
                     source="espn_core", book="draftkings", line=218.5, odds=1.87),
        OddsSnapshot(game_id=game.game_id, captured_at=datetime(2026, 11, 28, 12, 10, tzinfo=timezone.utc),
                     source="espn_core", book="draftkings", line=219.5, odds=1.90),
    ])
    session.flush()

    assert session.query(OddsSnapshot).count() == 2


def test_odds_snapshot_unique_on_game_book_captured_at(session, team_and_game):
    """同一秒的同一快照不重复写（调度器去重靠这个约束兜底）。"""
    _, _, game = team_and_game
    session.add(
        OddsSnapshot(game_id=game.game_id, captured_at=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
                     source="espn_core", book="draftkings", line=218.5, odds=1.87)
    )
    session.flush()
    session.add(
        OddsSnapshot(game_id=game.game_id, captured_at=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
                     source="espn_core", book="draftkings", line=218.5, odds=1.87)
    )

    with pytest.raises(IntegrityError):
        session.flush()


# ── Player / PlayerGameStat ────────────────────────────────


def test_player_game_stat_composite_key(session, team_and_game):
    _, _, game = team_and_game
    player = Player(person_id=1628369, first_name="Jayson", last_name="Tatum")
    session.add(player)
    session.flush()

    stat = PlayerGameStat(
        game_id=game.game_id,
        person_id=player.person_id,
        minutes=36.5,
        points=28,
        field_goals_attempted=20,
        field_goals_made=10,
    )
    session.add(stat)
    session.flush()

    assert session.query(PlayerGameStat).count() == 1


def test_player_game_stat_rejects_duplicate_player_in_same_game(
    session, team_and_game
):
    _, _, game = team_and_game
    player = Player(person_id=1628369, first_name="Jayson", last_name="Tatum")
    session.add(player)
    session.flush()

    for _ in range(2):
        session.add(
            PlayerGameStat(game_id=game.game_id, person_id=player.person_id,
                           minutes=36.5, points=28)
        )

    with pytest.raises(IntegrityError):
        session.flush()


def test_player_game_stat_stores_script_fields(session, team_and_game):
    """剧本特征（油漆区/二次进攻/快攻）要能存下来。"""
    _, _, game = team_and_game
    player = Player(person_id=1628369, first_name="Jayson", last_name="Tatum")
    session.add(player)
    session.flush()

    session.add(
        PlayerGameStat(
            game_id=game.game_id, person_id=player.person_id, minutes=36.5, points=28,
            points_in_paint=12, points_second_chance=4, points_fast_break=2,
            rebounds_offensive=1, plus_minus=5.0,
        )
    )
    session.flush()

    stat = session.query(PlayerGameStat).one()
    assert stat.points_in_paint == 12
    assert stat.points_second_chance == 4
    assert stat.points_fast_break == 2
    assert stat.rebounds_offensive == 1
    assert stat.plus_minus == 5.0


# ── DB 工厂 ────────────────────────────────────────────────


def test_init_db_is_idempotent(tmp_db_path):
    engine = get_engine(f"sqlite:///{tmp_db_path}")
    init_db(engine)
    init_db(engine)  # 再跑一次不应报错

    from sqlalchemy import inspect

    tables = set(inspect(engine).get_table_names())
    assert {"game", "team", "player", "player_game_stat",
            "total_line", "odds_snapshot"} <= tables
    engine.dispose()


def test_engine_enables_wal_and_foreign_keys(tmp_db_path):
    engine = get_engine(f"sqlite:///{tmp_db_path}")
    with engine.connect() as conn:
        journal = conn.exec_driver_sql("PRAGMA journal_mode").scalar()
        fk = conn.exec_driver_sql("PRAGMA foreign_keys").scalar()

    assert str(journal).lower() == "wal"
    assert fk == 1
    engine.dispose()


# ── 时区不变量（UtcDateTime）────────────────────────────────
#
# SQLite 的 DateTime(timezone=True) 会丢掉时区标记：存 aware UTC，
# 读回来是 naive。这会静默破坏「所有时间戳是 aware UTC」的核心不变量，
# 进而导致 12 小时的前视偏差。以下测试锁住这个行为。


def test_datetime_roundtrip_preserves_aware_utc(session, team_and_game):
    from datetime import datetime, timezone

    _, _, game = team_and_game
    game.commence_time = datetime(2026, 11, 28, 5, 0, tzinfo=timezone.utc)
    session.commit()

    reloaded = session.query(Game).filter_by(game_id=game.game_id).one()

    assert reloaded.commence_time.tzinfo is not None
    assert reloaded.commence_time.utcoffset().total_seconds() == 0
    assert reloaded.commence_time.hour == 5


def test_datetime_column_rejects_naive_value_on_write(session, team_and_game):
    """naive datetime 必须被拒绝 —— 这是防前视偏差的最后一道闸。"""
    from datetime import datetime

    from sqlalchemy.exc import StatementError

    _, _, game = team_and_game
    game.commence_time = datetime(2026, 11, 28, 5, 0)  # naive

    with pytest.raises((StatementError, ValueError)):
        session.flush()


def test_datetime_column_converts_non_utc_offset(session, team_and_game):
    """写入非 UTC 时区时，自动转成 UTC 存储。"""
    from datetime import datetime, timedelta, timezone

    _, _, game = team_and_game
    game.commence_time = datetime(
        2026, 11, 28, 13, 0, tzinfo=timezone(timedelta(hours=8))
    )
    session.commit()
    # 必须从 DB 重新读，不能用 identity map 里的内存对象
    session.expire_all()

    reloaded = session.query(Game).filter_by(game_id=game.game_id).one()

    assert reloaded.commence_time.hour == 5  # 13:00 +08:00 == 05:00 UTC
    assert reloaded.commence_time.utcoffset().total_seconds() == 0


def test_odds_snapshot_captured_at_is_aware_after_roundtrip(session, team_and_game):
    from datetime import datetime, timezone

    _, _, game = team_and_game
    session.add(
        OddsSnapshot(game_id=game.game_id,
                     captured_at=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
                     source="espn_core", book="draftkings", line=218.5, odds=1.87)
    )
    session.commit()

    row = session.query(OddsSnapshot).one()

    assert row.captured_at.tzinfo is not None
    assert row.captured_at.utcoffset().total_seconds() == 0
