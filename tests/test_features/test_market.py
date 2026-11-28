"""市场特征测试 —— 去水是这里最核心的数学。"""

import pytest

from backend.features.market import (
    american_to_decimal,
    compute_consensus,
    decimal_to_american,
    implied_probability,
    is_valid_odds,
    no_vig_probabilities,
    sharp_consensus,
    sharp_deviation,
    vig,
)

# ── 赔率换算 ───────────────────────────────────────────────


def test_american_to_decimal_negative():
    assert abs(american_to_decimal(-110) - 1.9090909) < 1e-6


def test_american_to_decimal_positive():
    assert abs(american_to_decimal(130) - 1.7692308) < 1e-6


def test_american_to_decimal_rejects_zero():
    with pytest.raises(ValueError):
        american_to_decimal(0)


def test_decimal_to_american_roundtrips():
    """负号 = favorite（赔率 < 2.0），正号 = underdog（>= 2.0）。

    注意 -130 和 +130 对应**同一个十进制价**（1.769）——
    只是符号约定不同，转换只保留负号约定。
    """
    assert decimal_to_american(1.9090909) == -110
    assert decimal_to_american(1.7692308) == -130
    assert decimal_to_american(2.0) == 100
    assert decimal_to_american(3.0) == 200


def test_decimal_to_american_rejects_invalid():
    with pytest.raises(ValueError):
        decimal_to_american(0.9)


def test_implied_probability():
    assert abs(implied_probability(2.0) - 0.5) < 1e-9


def test_implied_probability_rejects_invalid():
    with pytest.raises(ValueError):
        implied_probability(1.0)


# ── 去水 ───────────────────────────────────────────────────


def test_no_vig_probabilities_sum_to_one():
    p_over, p_under = no_vig_probabilities(1.9090909, 1.9090909)
    assert abs(p_over + p_under - 1.0) < 1e-12


def test_no_vig_probabilities_shift_toward_favorite():
    """over 赔率更低（-115，赔得更少）-> 去水后 over 概率 > 50%。

    赔率低 = 赢的概率高。-115 的 over 隐含概率高于 -110 的 under。
    """
    p_over, p_under = no_vig_probabilities(1.8695652, 1.9090909)
    assert p_over > 0.5
    assert p_under < 0.5
    assert abs(p_over + p_under - 1.0) < 1e-12


def test_no_vig_removes_the_vig():
    """去水前后对比：原始概率和 > 1，去水后 = 1。"""
    raw_over = implied_probability(1.9090909)
    raw_under = implied_probability(1.9090909)
    assert raw_over + raw_under > 1.0

    p_over, p_under = no_vig_probabilities(1.9090909, 1.9090909)
    assert abs(p_over + p_under - 1.0) < 1e-12


def test_no_vig_is_close_to_fifty_fifty_for_even_odds():
    p_over, _ = no_vig_probabilities(1.9090909, 1.9090909)
    assert abs(p_over - 0.5) < 1e-9


def test_vig_measures_bookmaker_margin():
    """-110/-110 的水钱 = 2/1.9091 - 1 = 4.76%。"""
    assert abs(vig(1.9090909, 1.9090909) - 0.047619) < 1e-5


def test_vig_rejects_invalid_odds():
    with pytest.raises(ValueError):
        vig(1.0, 1.9090909)


def test_no_vig_rejects_invalid_odds():
    with pytest.raises(ValueError):
        no_vig_probabilities(1.0, 1.9090909)


# ── 共识线 ─────────────────────────────────────────────────


def test_compute_consensus_uses_median_line():
    """中位数不被极端值拉偏（均值会）。"""
    quotes = [
        (220.0, -110, -110),
        (220.5, -110, -110),
        (221.0, -110, -110),
        (221.5, -110, -110),
        (240.0, -110, -110),  # 离群诱饵线
    ]

    consensus = compute_consensus(quotes)

    # 5 个值的中位数 = 第 3 个 = 221.0（离群值不影响）
    assert consensus.line == 221.0
    assert consensus.n_books == 5


def test_compute_consensus_probabilities_sum_to_one():
    quotes = [
        (220.0, -115, -110),
        (220.5, -110, -115),
    ]

    consensus = compute_consensus(quotes)

    assert abs(consensus.p_over + consensus.p_under - 1.0) < 1e-12
    # 一家看多 over 一家看多 under，平均后接近 50/50
    assert abs(consensus.p_over - 0.5) < 0.01


def test_compute_consensus_returns_none_for_empty():
    assert compute_consensus([]) is None


def test_compute_consensus_skips_invalid_quotes():
    quotes = [
        (220.0, -110, -110),
        (None, -110, -110),
        (221.0, 1.0, -110),  # 非法赔率（美式 1 不是真实报价）
    ]

    consensus = compute_consensus(quotes)

    assert consensus.n_books == 1


def test_compute_consensus_handles_even_number_of_quotes():
    quotes = [
        (220.0, -110, -110),
        (221.0, -110, -110),
    ]

    consensus = compute_consensus(quotes)

    assert consensus.line == 220.5  # 两个中间值取平均


# ── 锐盘 ───────────────────────────────────────────────────


def test_sharp_consensus_filters_to_pinnacle():
    """锐盘共识只用 Pinnacle 的报价。"""
    quotes = [
        ("pinnacle", 220.5, -110, -110),
        ("draftkings", 224.0, -115, -110),
        ("fanduel", 223.0, -110, -115),
    ]

    sharp = sharp_consensus(quotes)

    assert sharp is not None
    assert sharp.line == 220.5
    assert sharp.n_books == 1


def test_sharp_consensus_returns_none_without_sharp_books():
    quotes = [
        ("draftkings", 224.0, -115, -110),
    ]

    assert sharp_consensus(quotes) is None


def test_sharp_deviation_detects_soft_book_drift():
    """软盘比锐盘高 3 分 -> 有偏离。"""
    deviation = sharp_deviation(consensus_line=223.5, pinnacle_line=220.5)

    assert deviation == 3.0


def test_sharp_deviation_returns_none_within_tolerance():
    assert sharp_deviation(consensus_line=221.0, pinnacle_line=220.5) is None


def test_sharp_deviation_returns_none_without_pinnacle():
    assert sharp_deviation(consensus_line=223.5, pinnacle_line=None) is None


# ── 盘口移动 ───────────────────────────────────────────────


def test_line_movement_detects_up():
    from backend.features.market import LineMovement

    movement = LineMovement(open_line=218.0, close_line=221.0,
                            open_p_over=0.5, close_p_over=0.55)

    assert movement.line_delta == 3.0
    assert abs(movement.prob_delta - 0.05) < 1e-9
    assert movement.direction == "up"


def test_line_movement_detects_down():
    from backend.features.market import LineMovement

    movement = LineMovement(open_line=221.0, close_line=218.0,
                            open_p_over=0.55, close_p_over=0.5)

    assert movement.direction == "down"


def test_line_movement_flat_within_half_point():
    from backend.features.market import LineMovement

    movement = LineMovement(open_line=220.5, close_line=220.0,
                            open_p_over=0.5, close_p_over=0.5)

    assert movement.direction == "flat"


def test_line_movement_unknown_without_data():
    from backend.features.market import LineMovement

    movement = LineMovement(open_line=None, close_line=220.0,
                            open_p_over=None, close_p_over=0.5)

    assert movement.direction == "unknown"
    assert movement.line_delta is None


# ── 哨兵赔率（-9900 = 无市场）───────────────────────────────


def test_is_valid_odds_rejects_sentinel():
    """theoddsgap 用 -9900 表示「没挂盘」—— 必须当无效报价。"""
    assert is_valid_odds(-9900) is False
    assert is_valid_odds(-9999) is False
    assert is_valid_odds(None) is False


def test_is_valid_odds_accepts_normal():
    assert is_valid_odds(-110) is True
    assert is_valid_odds(+130) is True


def test_is_valid_odds_rejects_near_zero():
    """美式赔率绝对值太小不是真实报价。"""
    assert is_valid_odds(1.0) is False
    assert is_valid_odds(0) is False


def test_compute_consensus_skips_sentinel_quotes():
    """哨兵报价不能进入共识计算（会把 vig 拉到 98%）。"""
    quotes = [
        (220.0, -110, -110),
        (221.0, -9900, -9900),  # novig 没挂盘
    ]

    consensus = compute_consensus(quotes)

    assert consensus.n_books == 1
    assert consensus.line == 220.0


def test_compute_consensus_skips_sentinel_in_one_side_only():
    quotes = [
        (220.0, -110, -110),
        (221.0, -9900, -110),
    ]

    consensus = compute_consensus(quotes)

    assert consensus.n_books == 1


def test_sharp_consensus_skips_sentinel():
    quotes = [
        ("pinnacle", 220.5, -9900, -9900),
        ("draftkings", 224.0, -110, -110),
    ]

    assert sharp_consensus(quotes) is None
