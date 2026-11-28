"""M0 归档守护进程 —— 自适应频率判定 + 最近开赛时间查询。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.daemon.archive_daemon import (
    INTERVAL_OFF_SEASON,
    INTERVAL_PRE_GAME_1H,
    INTERVAL_PRE_GAME_10M,
    decide_interval,
    next_tipoff,
)
from backend.models.base import Base
from backend.models.game import Game, Team

# ── decide_interval ────────────────────────────────────────


@pytest.mark.parametrize(
    ("seconds_to_tipoff", "expected_interval", "expected_tier"),
    [
        (60, INTERVAL_PRE_GAME_10M, "pre_game_10m"),
        (600, INTERVAL_PRE_GAME_10M, "pre_game_10m"),
        (601, INTERVAL_PRE_GAME_1H, "pre_game_1h"),
        (3600, INTERVAL_PRE_GAME_1H, "pre_game_1h"),
        (3601, INTERVAL_OFF_SEASON, "off_season"),
        (86400, INTERVAL_OFF_SEASON, "off_season"),
        (None, INTERVAL_OFF_SEASON, "off_season"),
    ],
)
def test_decide_interval_picks_urgent_tier(
    seconds_to_tipoff, expected_interval, expected_tier
):
    """按距开赛时间选最紧急档位。"""
    interval, tier = decide_interval(seconds_to_tipoff)
    assert interval == expected_interval
    assert tier == expected_tier


def test_decide_interval_is_monotonic():
    """越接近开赛，间隔越短（不能出现加密档反而更慢）。"""
    tiers = [
        decide_interval(s)[0]
        for s in (86400, 3600, 600, 60)
    ]
    assert tiers == sorted(tiers, reverse=True)


# ── next_tipoff ────────────────────────────────────────────


@pytest.fixture()
def session():
    """内存 SQLite + 最小赛程数据。"""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)

    with factory() as s:
        home = Team(team_id=1, tricode="BOS", city="Boston", name="Celtics")
        away = Team(team_id=2, tricode="LAL", city="Los Angeles", name="Lakers")
        s.add(home)
        s.add(away)
        s.flush()

        now = datetime.now(timezone.utc)
        s.add_all([
            Game(
                game_id="g_far",
                season="2026-27",
                game_date=(now + timedelta(days=3)).date(),
                home_team_id=home.team_id,
                away_team_id=away.team_id,
                status="scheduled",
                commence_time=now + timedelta(days=3),
            ),
            Game(
                game_id="g_near",
                season="2026-27",
                game_date=(now + timedelta(minutes=30)).date(),
                home_team_id=home.team_id,
                away_team_id=away.team_id,
                status="scheduled",
                commence_time=now + timedelta(minutes=30),
            ),
            Game(
                game_id="g_done",
                season="2026-27",
                game_date=(now - timedelta(days=1)).date(),
                home_team_id=home.team_id,
                away_team_id=away.team_id,
                status="final",
                commence_time=now - timedelta(days=1),
            ),
        ])
        s.commit()
        yield s


def test_next_tipoff_returns_nearest_unfinished_game(session):
    """取最近一场未完赛比赛，忽略已 final 的。"""
    tipoff = next_tipoff(session)
    assert tipoff is not None
    delta = tipoff - datetime.now(timezone.utc)
    assert timedelta(minutes=29) < delta < timedelta(minutes=31)


def test_next_tipoff_ignores_final_games(session):
    """已结束比赛不参与判定。"""
    tipoff = next_tipoff(session)
    assert tipoff is not None
    assert tipoff > datetime.now(timezone.utc) - timedelta(days=2)


def test_next_tipoff_none_when_no_games(session, monkeypatch):
    """一场都没有时返回 None（走休赛期频率）。"""
    session.query(Game).delete()
    session.commit()
    monkeypatch.setattr(
        "backend.daemon.archive_daemon._next_tipoff_from_schedule",
        lambda: None,
    )
    assert next_tipoff(session) is None


def test_next_tipoff_none_when_all_final(session, monkeypatch):
    """全部 final 时返回 None。"""
    session.query(Game).update({"status": "final"})
    session.commit()
    monkeypatch.setattr(
        "backend.daemon.archive_daemon._next_tipoff_from_schedule",
        lambda: None,
    )
    assert next_tipoff(session) is None


def test_next_tipoff_falls_back_to_official_schedule(session, monkeypatch):
    """DB 全是已结束比赛时，回落到官方赛程找未来比赛。

    场景：休赛期。DB 里只有 `status='final'` 的旧比赛，
    但新赛季第一场还没入库 —— 只查 DB 会永远返回 None，
    加密轮询就永远不会触发。
    """
    session.query(Game).update({"status": "final"})
    session.commit()

    future = datetime.now(timezone.utc) + timedelta(minutes=30)
    monkeypatch.setattr(
        "backend.daemon.archive_daemon._next_tipoff_from_schedule",
        lambda: future,
    )

    tipoff = next_tipoff(session)
    assert tipoff is not None
    assert tipoff == future


def test_next_tipoff_falls_back_when_commence_time_missing(session, monkeypatch):
    """DB 里有未结束比赛但 `commence_time` 为 NULL 时，也要回落赛程。"""
    session.query(Game).update({"commence_time": None})
    session.commit()

    future = datetime.now(timezone.utc) + timedelta(minutes=5)
    monkeypatch.setattr(
        "backend.daemon.archive_daemon._next_tipoff_from_schedule",
        lambda: future,
    )

    tipoff = next_tipoff(session)
    assert tipoff == future


def test_next_tipoff_schedule_failure_returns_none(session, monkeypatch):
    """赛程拉不到时返回 None（退化成休赛期频率），不能抛异常。"""
    session.query(Game).update({"status": "final"})
    session.commit()

    monkeypatch.setattr(
        "backend.daemon.archive_daemon._next_tipoff_from_schedule",
        lambda: None,
    )
    assert next_tipoff(session) is None
