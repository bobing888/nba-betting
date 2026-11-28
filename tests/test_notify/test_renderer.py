"""推送卡片渲染测试。

## 为什么测渲染器而不是测发送器

卡片是**用户实际读到的东西** —— 它在飞书/钉钉里被一眼扫过，
没有点链接的机会（决策 3：卡片自包含）。
所以渲染的每个必备区块都必须被测试锁住，
否则某个字段一改名，用户收到的卡片就少一块信息却没人发现。

## 数据来源说明

本测试用一个轻量 dataclass 构造推荐条目，而不是 import `backend.api`。
原因：`RecommendationOut` 由并行的 TASK 15 定义，渲染层不该跟 API 层硬耦合
（鸭子类型 + Protocol，见 `backend/notify/base.py`）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from backend.notify.renderer import render_card


@dataclass
class FakeReco:
    """测试用的推荐条目 —— 字段与真实 `RecommendationOut` 对齐。"""

    away_team: str
    home_team: str
    side: str
    line: float
    odds: float
    book: str
    p10: Optional[float]
    p50: Optional[float]
    p90: Optional[float]
    no_vig_prob: Optional[float]
    edge: float
    ev: float
    decision: str
    reason: str
    risk: str = ""
    clv: str = ""
    narrative: str = ""
    extra_reasons: list[str] = field(default_factory=list)


def _reco(**overrides) -> FakeReco:
    base = dict(
        away_team="Celtics",
        home_team="Pistons",
        side="over",
        line=218.5,
        odds=-110.0,
        book="DraftKings",
        p10=208.0,
        p50=221.0,
        p90=234.0,
        no_vig_prob=0.512,
        edge=0.038,
        ev=0.062,
        decision="bet",
        reason="模型 P50 高于盘口 2.5 分，去水后仍有 3.8% 优势",
        risk="伤停信息可能不完整，Pistons 近期节奏偏快",
        clv="较开盘 +2.5 分，拿到更好的价格",
        narrative="这是一场节奏偏快的对攻战",
        extra_reasons=["近 10 场 Pistons 失分 112.4，联盟中游偏上"],
    )
    base.update(overrides)
    return FakeReco(**base)


GENERATED_AT = datetime(2026, 11, 28, 11, 0, tzinfo=timezone.utc)


def test_render_card_contains_all_required_sections():
    """卡片必须含「盘口」「模型」「理由」「风险」「CLV」五个必备区块。"""
    card = render_card([_reco()], GENERATED_AT)

    assert "盘口" in card
    assert "模型" in card
    assert "理由" in card
    assert "风险" in card
    assert "CLV" in card


def test_render_card_is_self_contained():
    """决策 3：卡片自包含 —— 不含任何 http/https 外链。

    用户在飞书里一眼读完就够，不需要点链接回落到站查证。
    """
    card = render_card([_reco()], GENERATED_AT)

    assert "http://" not in card
    assert "https://" not in card


def test_render_card_contains_game_pair():
    """对阵必须写成「客队 @ 主队」，避免主客混淆（大小分不受主客影响，但用户要认得出比赛）。"""
    card = render_card([_reco()], GENERATED_AT)

    assert "Celtics @ Pistons" in card


def test_render_card_handles_empty_recommendations():
    """空清单要给明确文案，不能是空白卡片或报错。"""
    card = render_card([], GENERATED_AT)

    assert "今日无满足门槛的盘口" in card


def test_render_card_shows_handicap_odds_and_book():
    """盘口行：方向、线、赔率、博彩公司都要在。"""
    card = render_card([_reco()], GENERATED_AT)

    assert "大" in card
    assert "218.5" in card
    assert "-110" in card
    assert "DraftKings" in card


def test_render_card_shows_percentiles_and_market_prob():
    """模型分位与去水概率是判断依据的核心，必须显式呈现。"""
    card = render_card([_reco()], GENERATED_AT)

    assert "P10" in card
    assert "P50" in card
    assert "P90" in card
    assert "51.2%" in card


def test_render_card_contains_generated_at_utc():
    """生成时间必须是 aware UTC，避免跨时区误读。"""
    card = render_card([_reco()], GENERATED_AT)

    assert "2026-11-28" in card
    assert "11:00" in card
    assert "UTC" in card


def test_render_card_only_supports_over_under():
    """不变量：只做 over/under。其它方向必须显式报错，不能悄悄渲染。"""
    import pytest

    with pytest.raises(ValueError):
        render_card([_reco(side="home")], GENERATED_AT)


def test_render_card_renders_multiple_recommendations_in_order():
    """多条推荐按顺序编号，用户能对上盘口。"""
    card = render_card(
        [
            _reco(away_team="Celtics", home_team="Pistons"),
            _reco(away_team="Lakers", home_team="Warriors", line=226.0),
        ],
        GENERATED_AT,
    )

    assert "1. Celtics @ Pistons" in card
    assert "2. Lakers @ Warriors" in card
