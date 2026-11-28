"""适配层测试 —— API 层对象能不能正确渲染成卡片。

## 为什么这层必须单独测

TASK 15 和 TASK 16 是**并行**开发的，各自的测试都通过，
但合到一起才发现字段契约错位：

- 对阵：API 给 `game_pair`（单串），渲染器要 `away_team` + `home_team`
- 赔率：API 存**十进制**（`1.91`），渲染器按**美式**（`-110`）显示

这两类错位不会让任何一边崩溃，只会**静默产出错误卡片**
（`? @ ?`、`@ 1.9`）—— 这正是最容易漏到线上的 bug 类型。

所以这里用**真实的 `RecommendationOut`** 做端到端断言：
不 mock、不打桩，直接构造 API 层模型喂进渲染器。
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from backend.api.schemas import RecommendationOut
from backend.notify.adapter import (
    adapt_recommendation,
    adapt_recommendations,
    render_card_for,
    split_game_pair,
    to_american_odds,
)


@pytest.fixture
def reco() -> RecommendationOut:
    return RecommendationOut(
        game_id="0022600123",
        side="over",
        line=218.5,
        odds=1.91,
        ev=0.062,
        value_score=0.38,
        decision="bet",
        reason="模型 P50 高于盘口 2.5 分",
        book="draftkings",
        p10=208.0,
        p50=221.0,
        p90=234.0,
        edge=0.038,
        game_pair="Pistons @ Celtics",
    )


# ── split_game_pair ───────────────────────────────────────


def test_split_game_pair_splits_away_and_home():
    assert split_game_pair("Pistons @ Celtics") == ("Pistons", "Celtics")


def test_split_game_pair_handles_missing_separator():
    assert split_game_pair("Celtics") == ("", "")


def test_split_game_pair_handles_empty_string():
    assert split_game_pair("") == ("", "")


# ── to_american_odds ──────────────────────────────────────


def test_to_american_odds_converts_decimal_to_american():
    """十进制 1.91 -> 美式 -110（接近盈亏平衡点）。"""
    assert to_american_odds(1.91) == pytest.approx(-110.0, abs=1.0)


def test_to_american_odds_keeps_american_unchanged():
    """已经是美式的不动 —— 渲染器不猜口径。"""
    assert to_american_odds(-110.0) == -110.0
    assert to_american_odds(130.0) == 130.0


def test_to_american_odds_handles_none():
    assert to_american_odds(None) is None


def test_to_american_odds_handles_invalid_value():
    assert to_american_odds("abc") is None


# ── adapt_recommendation ──────────────────────────────────


def test_adapt_extracts_team_names_from_game_pair(reco):
    """API 只给 game_pair，适配层要拆出两个队名。"""
    adapted = adapt_recommendation(reco)
    assert adapted.away_team == "Pistons"
    assert adapted.home_team == "Celtics"


def test_adapt_converts_odds_to_american(reco):
    """API 存十进制，适配层转成美式。"""
    adapted = adapt_recommendation(reco)
    assert adapted.odds == pytest.approx(-110.0, abs=1.0)
    assert adapted.odds < 0


def test_adapt_preserves_core_fields(reco):
    adapted = adapt_recommendation(reco)
    assert adapted.side == "over"
    assert adapted.line == 218.5
    assert adapted.ev == pytest.approx(0.062)
    assert adapted.edge == pytest.approx(0.038)
    assert adapted.decision == "bet"
    assert adapted.book == "draftkings"


def test_adapt_handles_missing_optional_fields():
    """可选字段缺失时降级，不抛异常。"""
    minimal = RecommendationOut(
        game_id="0022600123",
        side="under",
        line=220.0,
        odds=1.95,
        ev=0.01,
        value_score=0.1,
        decision="pass",
        reason="EV 不足",
        book="pinnacle",
    )
    adapted = adapt_recommendation(minimal)
    assert adapted.p10 is None
    assert adapted.risk == ""
    assert adapted.clv == ""


def test_adapt_accepts_push_layer_shape_unchanged():
    """推送层自己的对象（两个队名字段 + 美式赔率）也能适配，赔率不被二次转换。"""

    class PushShape:
        away_team = "Pistons"
        home_team = "Celtics"
        side = "over"
        line = 218.5
        odds = -110.0
        book = "draftkings"
        p10 = 208.0
        p50 = 221.0
        p90 = 234.0
        no_vig_prob = 0.512
        edge = 0.038
        ev = 0.062
        decision = "bet"
        reason = "理由"
        risk = ""
        clv = ""
        narrative = ""
        extra_reasons = ()

    adapted = adapt_recommendation(PushShape())
    assert adapted.away_team == "Pistons"
    assert adapted.odds == -110.0
    assert adapted.no_vig_prob == 0.512


def test_adapt_recommendations_preserves_order(reco):
    adapted = adapt_recommendations([reco, reco])
    assert len(adapted) == 2


def test_adapt_recommendations_handles_empty():
    assert adapt_recommendations([]) == []


# ── 端到端：真 RecommendationOut -> 卡片 ───────────────────


def test_render_card_from_api_model_shows_team_names(reco):
    """卡片必须显示真队名，不是 `? @ ?`。"""
    card = render_card_for([reco], datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc))
    assert "Pistons @ Celtics" in card
    assert "? @ ?" not in card


def test_render_card_from_api_model_shows_american_odds(reco):
    """卡片必须显示美式赔率（-110），不是十进制（1.9）。"""
    card = render_card_for([reco], datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc))
    assert "@ -110" in card
    assert "@ 1.9" not in card


def test_render_card_from_api_model_keeps_core_fields(reco):
    card = render_card_for([reco], datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc))
    assert "大" in card
    assert "218.5" in card
    assert "draftkings" in card
    assert "+6.2%" in card
    assert "值得买" in card


def test_render_card_for_empty_list_gives_explicit_text():
    card = render_card_for([], datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc))
    assert "今日无满足门槛的盘口" in card


def test_render_card_is_self_contained(reco):
    """卡片不得含外链（决策 3）。"""
    card = render_card_for([reco], datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc))
    assert "http://" not in card
    assert "https://" not in card


def test_render_card_rejects_invalid_side(reco):
    """side 不合法必须报错，不能静默渲染成错误方向。"""
    bad = reco.model_copy(update={"side": "spread"})
    with pytest.raises(ValueError, match="spread"):
        render_card_for([bad], datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc))
