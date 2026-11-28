"""BoxScore 落库器 —— 把 NBA CDN 的 boxscore 写进 player / player_game_stat 表。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from backend.collectors.base import BoxScore, PlayerStat, TeamBoxScore
from backend.collectors.boxscore_store import BoxScoreStore
from backend.models.base import Base
from backend.models.game import Game, Team
from backend.models.player import Player, PlayerGameStat

# ── 测试夹具 ───────────────────────────────────────────────


def _player_stat(person_id: int, minutes: float, points: int, **kwargs) -> PlayerStat:
    defaults = dict(
        team_id=1,
        first_name="Test",
        last_name="Player",
        minutes=minutes,
        points=points,
        field_goals_attempted=10,
        field_goals_made=4,
        three_pointers_attempted=3,
        three_pointers_made=1,
        free_throws_attempted=4,
        free_throws_made=2,
        assists=2,
        rebounds_total=5,
        rebounds_offensive=1,
        turnovers=1,
        steals=1,
        blocks=0,
        plus_minus=1.5,
        starter=True,
        points_in_paint=4,
        points_second_chance=2,
        points_fast_break=0,
    )
    defaults.update(kwargs)
    return PlayerStat(person_id=person_id, **defaults)


@pytest.fixture()
def session():
    """内存 SQLite + 一场比赛两支球队。"""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    with factory() as s:
        home = Team(team_id=1, tricode="DET", city="Detroit", name="Pistons")
        away = Team(team_id=2, tricode="BOS", city="Boston", name="Celtics")
        s.add(home)
        s.add(away)
        s.flush()

        s.add(
            Game(
                game_id="0022600001",
                season="2026-27",
                game_date=datetime(2026, 10, 20, tzinfo=timezone.utc).date(),
                home_team_id=home.team_id,
                away_team_id=away.team_id,
                status="final",
                home_score=121,
                away_score=113,
            )
        )
        s.commit()
        yield s


@pytest.fixture()
def boxscore() -> BoxScore:
    """一场典型的 boxscore（主队 2 人 + 客队 1 人）。"""
    return BoxScore(
        game_id="0022600001",
        home=TeamBoxScore(team_id=1, tricode="DET", score=121, periods=()),
        away=TeamBoxScore(team_id=2, tricode="BOS", score=113, periods=()),
        home_players=(
            _player_stat(
                1641709, 33.25, 11, first_name="Ausar", last_name="Thompson"
            ),
            _player_stat(
                1641710, 20.0, 8, first_name="Jalen", last_name="Duren", starter=False
            ),
        ),
        away_players=(
            _player_stat(1628369, 35.0, 25, first_name="Jayson", last_name="Tatum"),
        ),
        status="final",
        commence_time=datetime(2026, 10, 20, 19, 0, tzinfo=timezone.utc),
    )


# ── 测试 ──────────────────────────────────────────────────


def test_store_writes_player_rows(session, boxscore):
    """球员行落库（player 表 upsert + player_game_stat）。"""
    store = BoxScoreStore(session)
    result = store.store(boxscore)

    assert result.players_written == 3
    assert result.game_stats_written == 3

    players = session.execute(select(Player)).scalars().all()
    assert len(players) == 3

    by_id = {p.person_id: p for p in players}
    assert by_id[1641709].first_name == "Ausar"
    assert by_id[1641709].last_name == "Thompson"


def test_store_writes_player_game_stats(session, boxscore):
    """单场表现落库，字段完整。"""
    store = BoxScoreStore(session)
    store.store(boxscore)

    stat = session.execute(
        select(PlayerGameStat).where(PlayerGameStat.person_id == 1641709)
    ).scalar_one()

    assert stat.game_id == "0022600001"
    assert stat.points == 11
    assert stat.minutes == pytest.approx(33.25)
    assert stat.points_in_paint == 4
    assert stat.points_second_chance == 2
    assert stat.starter is True


def test_store_updates_game_scores(session, boxscore):
    """落库时顺带回填比赛的比分（boxscore 是最权威的比分源）。"""
    game = session.execute(
        select(Game).where(Game.game_id == "0022600001")
    ).scalar_one()
    game.home_score = None
    game.away_score = None
    session.commit()

    store = BoxScoreStore(session)
    store.store(boxscore)

    game = session.execute(
        select(Game).where(Game.game_id == "0022600001")
    ).scalar_one()
    assert game.home_score == 121
    assert game.away_score == 113


def test_store_is_idempotent(session, boxscore):
    """重复落库不产生重复行（幂等）。"""
    store = BoxScoreStore(session)
    store.store(boxscore)
    first = session.execute(select(PlayerGameStat)).scalars().all()

    store = BoxScoreStore(session)
    store.store(boxscore)
    second = session.execute(select(PlayerGameStat)).scalars().all()

    assert len(first) == 3
    assert len(second) == 3


def test_store_skips_unknown_game(session, boxscore):
    """比赛不在 game 表里 → 跳过，不报外键错。"""
    session.query(Game).delete()
    session.commit()

    store = BoxScoreStore(session)
    result = store.store(boxscore)

    assert result.game_stats_written == 0
    assert result.skipped_unknown_game == 1


def test_store_creates_missing_player(session, boxscore):
    """球员表里没有的球员要新建（不能丢数据）。"""
    store = BoxScoreStore(session)
    store.store(boxscore)

    players = session.execute(select(Player)).scalars().all()
    assert len(players) == 3


def test_store_skips_dnp_players(session, boxscore):
    """DNP（minutes=0）球员不写进 player_game_stat。

    NBA 的 boxscore 会给没上场的球员也挂一个空 statistics。
    实测一场 28 人的比赛里有 6 个这种行 —— 留着对近况特征是纯噪声。
    """
    dnp = _player_stat(9999999, 0.0, 0, first_name="DNP", last_name="Guy")
    # BoxScore 是 frozen dataclass，只能整体重建
    boxscore = replace(
        boxscore, home_players=(*boxscore.home_players, dnp)
    )

    store = BoxScoreStore(session)
    result = store.store(boxscore)

    assert result.skipped_dnp == 1
    assert result.game_stats_written == 3

    stat = session.execute(
        select(PlayerGameStat).where(PlayerGameStat.person_id == 9999999)
    ).scalar_one_or_none()
    assert stat is None


def test_store_persists_team_id(session, boxscore):
    """`player_game_stat` 必须记下该球员当场代表哪支球队。

    没有它就无法把一场比赛拆成主客两队 —— 「本队上场分钟」
    「本队得分集中度」这类球队级特征就无从算起。
    """
    store = BoxScoreStore(session)
    store.store(boxscore)

    home_stat = session.execute(
        select(PlayerGameStat).where(PlayerGameStat.person_id == 1641709)
    ).scalar_one()
    away_stat = session.execute(
        select(PlayerGameStat).where(PlayerGameStat.person_id == 1628369)
    ).scalar_one()

    assert home_stat.team_id == 1  # DET
    assert away_stat.team_id == 2  # BOS


def test_store_preserves_existing_player_team(session, boxscore):
    """已存在的球员不覆盖其 team_id（球员转会后 team_id 会变）。"""
    session.add(
        Player(person_id=1641709, first_name="Ausar", last_name="Thompson", team_id=2)
    )
    session.commit()

    store = BoxScoreStore(session)
    store.store(boxscore)

    player = session.execute(
        select(Player).where(Player.person_id == 1641709)
    ).scalar_one()
    # 不该被这次落库改写
    assert player.team_id == 2
