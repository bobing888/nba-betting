"""推荐层去水测试 —— 核心是**防重复实现漂移**。

`backend/recommend/no_vig.py` 不允许自己实现一套赔率换算，
必须从 `backend/features/market.py` 导入 —— 否则两处实现会各自漂移，
推荐层算出来的 edge 和特征层对不上。
"""

import pytest

from backend.features.market import american_to_decimal, implied_probability
from backend.recommend import no_vig
from backend.recommend.no_vig import (
    implied_prob_from_american,
    implied_prob_no_vig,
    implied_prob_no_vig_side,
)

# ── 与 features/market.py 一致 ─────────────────────────────


def test_no_vig_module_matches_features_market():
    """推荐层的去水实现必须和特征层逐位一致。

    如果两边各自实现一遍去水，任何一边改了公式另一边不动，
    推荐层算出的 edge 就会和模型训练时用的市场概率对不上 ——
    这是「同一概念两套实现」的典型灾难。
    """
    over_odds = american_to_decimal(-115.0)
    under_odds = american_to_decimal(-105.0)

    p_over, p_under = implied_prob_no_vig(over_odds, under_odds)

    # 参考值直接取自 features/market.py 的权威实现
    from backend.features.market import no_vig_probabilities

    ref_over, ref_under = no_vig_probabilities(over_odds, under_odds)

    assert p_over == ref_over
    assert p_under == ref_under


def test_no_vig_module_reuses_features_implementation():
    """推荐层必须复用特征层，而不是自己抄一遍。

    检查方式：`implied_prob_no_vig` 的实现体里应能找到 features.market
    的 `no_vig_probabilities`。用源码检查比运行时 monkeypatch 更直接，
    且不依赖 import 细节。
    """
    import inspect

    source = inspect.getsource(no_vig)
    assert "no_vig_probabilities" in source
    assert "features.market" in source or "features import market" in source


# ── 美式赔率 -> 隐含概率 ────────────────────────────────────


def test_no_vig_handles_american_odds_input():
    """-115 的隐含概率 = 1 / 1.869565...。"""
    prob = implied_prob_from_american(-115.0)
    assert abs(prob - 1.0 / 1.8695652173913042) < 1e-12


def test_no_vig_handles_positive_american_odds():
    """正赔率 +130 -> 1 + 100/130 = 1.769230...，隐含概率为其倒数。"""
    prob = implied_prob_from_american(130.0)
    assert abs(prob - 1.0 / (1.0 + 100.0 / 130.0)) < 1e-12


def test_no_vig_from_american_matches_features_conversion():
    """从美式赔率出发，与特征层的两步换算（american->decimal->prob）一致。"""
    for american in (-110.0, -115.0, -105.0, 100.0, 130.0, 150.0):
        expected = implied_probability(american_to_decimal(american))
        assert abs(implied_prob_from_american(american) - expected) < 1e-12


def test_no_vig_from_american_rejects_zero():
    with pytest.raises(ValueError):
        implied_prob_from_american(0.0)


def test_no_vig_rejects_invalid_decimal_odds():
    """十进制赔率 <= 1.0 视为无效报价。"""
    with pytest.raises(ValueError):
        implied_prob_no_vig(1.0, 1.91)
    with pytest.raises(ValueError):
        implied_prob_no_vig(1.91, 0.5)


def test_no_vig_side_helper_matches_tuple_unpacking():
    """单侧便利封装的结果必须与元组解包完全一致。"""
    over_odds = american_to_decimal(-115.0)
    under_odds = american_to_decimal(-105.0)

    p_over, p_under = implied_prob_no_vig(over_odds, under_odds)
    assert implied_prob_no_vig_side(over_odds, under_odds, "over") == p_over
    assert implied_prob_no_vig_side(over_odds, under_odds, "under") == p_under


def test_no_vig_side_helper_rejects_spread_side():
    """side 只允许 over / under —— 绝不放行让分盘。"""
    with pytest.raises(ValueError):
        implied_prob_no_vig_side(1.91, 1.91, "spread")
