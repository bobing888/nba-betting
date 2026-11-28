"""API 层测试 —— 外部消费者看到的契约。

## 为什么 API 输出和推送层必须共用同一个模型

推送卡片（飞书 / 钉钉）和 API 返回的是**同一份推荐数据**。
如果两边各写一套字段映射，就会出现「API 显示 bet、卡片显示 pass」这种
最消耗信任的 bug。所以 `RecommendationOut` 是唯一真源，TASK 16 直接 import 它。

## 数据来源说明

本层的推荐数据**从数据库读**（`recommendation` 表），不直接依赖
推荐计算模块（`backend/recommend/`）—— 那是独立任务，接口还在演进中。
读库这个方案有天然好处：**计算层怎么改，API 契约不变**。
"""

from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.core.db import get_engine, get_session_factory, init_db
from backend.models.game import Game, Team
from backend.models.recommendation import Recommendation
from backend.models.totals import TotalLine


@pytest.fixture
def session(tmp_db_path):
    """临时 SQLite session。"""
    engine = get_engine(f"sqlite:///{tmp_db_path}")
    init_db(engine)
    factory = get_session_factory(engine)
    with factory() as s:
        yield s
    engine.dispose()


@pytest.fixture
def team_and_game(session):
    """两队 + 一场比赛（推荐外键要指向真实 game）。"""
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


@pytest.fixture
def client(session):
    """绑定到临时 DB 的 TestClient。

    用依赖覆盖把 app 的 session 工厂换成本次测试的临时库 ——
    否则测试会污染真实的 `data/nba.db`。
    """
    factory = get_session_factory(session.get_bind())
    app = create_app(session_factory=factory)
    with TestClient(app) as c:
        yield c


def _make_recommendation(
    session,
    game,
    *,
    side: str = "over",
    decision: str = "bet",
    ev: float = 0.081,
    value_score: float = 0.72,
    line: float = 218.5,
) -> Recommendation:
    """造一条推荐行。

    created_at 用 aware UTC —— 项目不变量：naive 一律拒绝。
    """
    rec = Recommendation(
        game_id=game.game_id,
        created_at=datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
        model_total=221.3,
        p10=205.1,
        p25=213.4,
        p50=220.9,
        p75=228.0,
        p90=236.2,
        consensus_line=220.5,
        no_vig_over_prob=0.51,
        no_vig_under_prob=0.49,
        implied_prob=0.55,
        book="pinnacle",
        line=line,
        side=side,
        odds=1.909,
        edge=0.04,
        ev=ev,
        value_score=value_score,
        decision=decision,
        reason="模型 P50 高于市场共识线 1.8 分",
    )
    session.add(rec)
    session.flush()
    return rec


# ── health ────────────────────────────────────────────────


def test_health_returns_ok(client):
    """健康检查返回 ok —— 部署探针依赖这个接口。"""
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# ── recommendations ────────────────────────────────────────


def test_recommendations_returns_empty_list_when_no_data(client):
    """没有推荐数据时返回空列表，不是 404、不是 null。

    消费方（推送任务、看板）只需要处理「空清单」一种情况。
    """
    response = client.get("/api/recommendations")

    assert response.status_code == 200
    assert response.json() == []


def test_recommendations_returns_bet_and_pass(client, session, team_and_game):
    """塞两条（一条 bet、一条 pass），返回 2 条且字段齐全。"""
    _, _, game = team_and_game
    _make_recommendation(session, game, side="over", decision="bet")
    _make_recommendation(session, game, side="under", decision="pass", line=219.5)
    session.commit()

    response = client.get("/api/recommendations")

    assert response.status_code == 200
    payload = response.json()
    assert len(payload) == 2

    decisions = {item["decision"] for item in payload}
    assert decisions == {"bet", "pass"}

    first = payload[0]
    # 契约字段齐全 —— TASK 16 的推送层直接消费这个结构
    for field in (
        "game_id", "side", "line", "odds", "ev", "value_score",
        "decision", "reason", "book", "p10", "p50", "p90", "game_pair",
    ):
        assert field in first, f"缺少字段 {field}"

    assert first["game_id"] == "0022600123"
    assert first["game_pair"] == "DET @ BOS"
    assert first["book"] == "pinnacle"
    assert first["line"] == 218.5
    assert first["odds"] == 1.909


def test_recommendations_only_exposes_over_under(client, session, team_and_game):
    """只做大小分 —— side 只能是 over / under。

    这是项目级硬约束：让分盘和胜负盘一律不进系统。
    """
    _, _, game = team_and_game
    _make_recommendation(session, game, side="over", decision="bet")
    _make_recommendation(session, game, side="under", decision="pass", line=219.5)
    session.commit()

    response = client.get("/api/recommendations")

    assert response.status_code == 200
    payload = response.json()
    assert payload, "应当有数据"
    for item in payload:
        assert item["side"] in {"over", "under"}


# ── games ──────────────────────────────────────────────────


def test_game_detail_includes_totals_lines(client, session, team_and_game):
    """比赛详情要带上该场的大小分盘口线。"""
    _, _, game = team_and_game
    session.add_all([
        TotalLine(game_id=game.game_id, source="theoddsgap", book="pinnacle",
                  line=220.5, side="over", open_odds=-107.0),
        TotalLine(game_id=game.game_id, source="theoddsgap", book="pinnacle",
                  line=220.5, side="under", open_odds=-113.0),
    ])
    session.commit()

    response = client.get(f"/api/games/{game.game_id}")

    assert response.status_code == 200
    payload = response.json()
    assert "total_lines" in payload
    assert isinstance(payload["total_lines"], list)
    assert len(payload["total_lines"]) == 2

    sides = {item["side"] for item in payload["total_lines"]}
    assert sides == {"over", "under"}
