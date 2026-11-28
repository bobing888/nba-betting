"""CLI 测试 —— 命令必须真的能跑，不是只有壳。

## 为什么 CLI 要有测试

CLI 是用户拿「今日推荐清单」的第一入口。一个只有壳的命令
（跑起来就崩、或静默什么都不做）比没有命令更糟 ——
用户会以为「今天没有推荐」，而实际是代码挂了。

所以这里测三件事：
1. `recommend` 在**无数据**时正常退出并给出明确文案
2. `recommend` 在**有数据**时落 json + txt 两个文件
3. 落盘的 json 能被反序列化回 `RecommendationOut`（和 API 输出同一契约）
"""

import json
from datetime import date, datetime, timezone

import pytest
from typer.testing import CliRunner

from backend.api.schemas import RecommendationOut
from backend.cli.main import app
from backend.core.db import get_engine, get_session_factory, init_db
from backend.models.game import Game, Team
from backend.models.recommendation import Recommendation


@pytest.fixture
def session(tmp_db_path):
    engine = get_engine(f"sqlite:///{tmp_db_path}")
    init_db(engine)
    factory = get_session_factory(engine)
    with factory() as s:
        yield s
    engine.dispose()


@pytest.fixture
def runner():
    return CliRunner()


def _seed(session):
    """造一场比赛 + 一条推荐。"""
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

    session.add(
        Recommendation(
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
            line=218.5,
            side="over",
            odds=1.909,
            edge=0.04,
            ev=0.081,
            value_score=0.72,
            decision="bet",
            reason="模型 P50 高于市场共识线 1.8 分",
        )
    )
    session.commit()
    return game


# ── recommend ──────────────────────────────────────────────


def test_recommend_exits_cleanly_with_no_data(runner, tmp_path, monkeypatch):
    """没有推荐数据时也要正常退出，并明确说「今天没有」。"""
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["recommend", "--as-of", "today"])

    assert result.exit_code == 0, result.output
    assert "没有" in result.output or "无满足" in result.output


def test_recommend_writes_json_and_txt(runner, tmp_path, monkeypatch, session):
    """有数据时落 `data/recommendations/YYYY-MM-DD.json` + `.txt`。"""
    monkeypatch.chdir(tmp_path)
    _seed(session)

    # 让 CLI 用测试的临时 DB
    monkeypatch.setenv("NBA_DATABASE_URL", f"sqlite:///{session.get_bind().url.database}")

    result = runner.invoke(app, ["recommend", "--as-of", "today"])

    assert result.exit_code == 0, result.output

    out_dir = tmp_path / "data" / "recommendations"
    assert out_dir.is_dir(), f"未生成目录 {out_dir}"

    json_files = sorted(p.name for p in out_dir.glob("*.json"))
    txt_files = sorted(p.name for p in out_dir.glob("*.txt"))

    assert len(json_files) == 1, f"应有 1 个 json，实际 {json_files}"
    assert len(txt_files) == 1, f"应有 1 个 txt，实际 {txt_files}"
    assert json_files[0][:-5] == txt_files[0][:-4], "json 与 txt 应同名"


def test_recommend_json_is_parsable_into_recommendation_out(
    runner, tmp_path, monkeypatch, session
):
    """落盘的 json 能反序列化回 `RecommendationOut` —— 和 API 同一契约。"""
    monkeypatch.chdir(tmp_path)
    _seed(session)
    monkeypatch.setenv("NBA_DATABASE_URL", f"sqlite:///{session.get_bind().url.database}")

    result = runner.invoke(app, ["recommend", "--as-of", "today"])
    assert result.exit_code == 0, result.output

    out_dir = tmp_path / "data" / "recommendations"
    json_path = next(out_dir.glob("*.json"))

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    items = payload["recommendations"] if isinstance(payload, dict) else payload

    assert len(items) == 1
    item = RecommendationOut(**items[0])
    assert item.game_id == "0022600123"
    assert item.side == "over"
    assert item.decision == "bet"
    assert item.game_pair == "DET @ BOS"


def test_recommend_txt_mentions_the_pick(runner, tmp_path, monkeypatch, session):
    """txt 里要能看到关键信息（人能直接读）。"""
    monkeypatch.chdir(tmp_path)
    _seed(session)
    monkeypatch.setenv("NBA_DATABASE_URL", f"sqlite:///{session.get_bind().url.database}")

    result = runner.invoke(app, ["recommend", "--as-of", "today"])
    assert result.exit_code == 0, result.output

    out_dir = tmp_path / "data" / "recommendations"
    txt_path = next(out_dir.glob("*.txt"))
    text = txt_path.read_text(encoding="utf-8")

    assert "DET @ BOS" in text
    assert "over" in text.lower()
    assert "218.5" in text


# ── verify ────────────────────────────────────────────────


def test_verify_command_exists(runner):
    """`verify` 命令存在且能被 typer 识别。"""
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    for command in ("collect", "backfill", "recommend", "notify", "verify"):
        assert command in result.output
