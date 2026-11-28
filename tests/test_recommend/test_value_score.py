"""ValueScore 测试 —— EV 计算、硬门槛、side 不变量。

## 为什么门槛要「双条件」

只卡 EV 是不够的：EV 高可能来自**高方差**（模型给了一个很极端的概率），
而不是真正的信息优势。所以还必须要求 `edge >= 1%` ——
即「模型概率比市场去水概率高出至少 1 个百分点」。

两个条件是**与**关系：EV 达标但 edge 不达标 -> 依然 `pass`。
"""

import dataclasses

import pytest

from backend.recommend.value_score import (
    DEFAULT_EDGE_THRESHOLD,
    DEFAULT_EV_THRESHOLD,
    ValueScore,
    compute_ev,
    score_candidate,
)

# ── EV 计算 ────────────────────────────────────────────────


def test_ev_positive_when_model_prob_exceeds_market():
    """模型 0.55 vs 市场 0.50，赔率 1.91 -> EV > 0。

    0.55 * 1.91 - 1 = 0.0505 > 0
    """
    ev = compute_ev(0.55, 1.91)
    assert ev > 0
    assert abs(ev - 0.0505) < 1e-12


def test_ev_formula_matches_manual_calc():
    """EV 公式必须精确等于 model_prob * odds - 1（误差 < 1e-9）。"""
    for model_prob, odds in ((0.55, 1.91), (0.42, 2.30), (0.60, 1.75), (0.5, 2.0)):
        expected = model_prob * odds - 1.0
        assert abs(compute_ev(model_prob, odds) - expected) < 1e-9


def test_ev_is_negative_when_model_prob_below_market():
    """模型概率低于市场隐含概率 -> EV < 0。"""
    assert compute_ev(0.45, 1.91) < 0


def test_compute_ev_rejects_non_positive_odds():
    with pytest.raises(ValueError):
        compute_ev(0.55, 1.0)
    with pytest.raises(ValueError):
        compute_ev(0.55, 0.9)


# ── 门槛判定 ────────────────────────────────────────────────


def _candidate(**overrides):
    """构造一个默认「过门槛」的候选参数。"""
    kwargs = dict(
        game_id="0022600123",
        side="over",
        line=218.5,
        odds=1.91,
        book="pinnacle",
        model_prob=0.55,
        market_prob=0.50,
        model_prob_stdev=0.03,
    )
    kwargs.update(overrides)
    return kwargs


def test_decision_is_pass_when_ev_below_threshold():
    """EV = 0.02 < 3% 门槛 -> decision == "pass"。"""
    # model_prob * odds - 1 = 0.02 -> model_prob = 1.02 / 1.91
    model_prob = 1.02 / 1.91
    score = score_candidate(**_candidate(model_prob=model_prob, market_prob=0.50))
    assert score.ev < DEFAULT_EV_THRESHOLD
    assert score.decision == "pass"


def test_decision_is_bet_when_ev_above_threshold():
    """EV = 0.0505 > 3% 门槛，且 edge = 5% >= 1% -> decision == "bet"。"""
    score = score_candidate(**_candidate())
    assert score.ev > DEFAULT_EV_THRESHOLD
    assert score.edge >= DEFAULT_EDGE_THRESHOLD
    assert score.decision == "bet"


def test_bet_requires_edge_threshold():
    """模型优势 < 1% -> 即使 EV 高也必须 pass。

    ## 为什么 odds 取 2.10

    本用例要测的是「**EV 够但 edge 不够**」这个边界 ——
    只有 EV 门槛先过、edge 门槛成为约束条件时，
    才能证明 edge 门槛真的在起作用。

    ```
    model_prob = 0.505, market_prob = 0.50  ->  edge = 0.005 < 0.01
    odds = 2.10                              ->  EV   = 0.505 * 2.10 - 1
                                                     = +0.0605 > 0.03
    ```

    ⚠️ 早先这里用的是 `odds = 1.95`，那个值算出来 EV = -1.52%，
    EV 门槛**先**就挂了，edge 门槛根本没机会被检验 ——
    用例名不副实。改成 2.10 后 EV 先过、卡在 edge，才真正测到目标语义。
    """
    model_prob = 0.505
    market_prob = 0.50
    odds = 2.10
    score = score_candidate(**_candidate(
        model_prob=model_prob, market_prob=market_prob, odds=odds
    ))
    # EV 门槛已过 —— 否则这个用例测不到 edge 门槛
    assert score.ev > DEFAULT_EV_THRESHOLD
    # edge 门槛没过 —— 这才是本用例的约束条件
    assert score.edge < DEFAULT_EDGE_THRESHOLD
    assert score.decision == "pass"


def test_only_over_or_under_side_emitted():
    """side 只能是 over / under，绝不能出现 spread。"""
    score = score_candidate(**_candidate(side="over"))
    assert score.side in {"over", "under"}
    assert score.side == "over"

    under_score = score_candidate(**_candidate(
        side="under", model_prob=0.45, market_prob=0.50, odds=1.91
    ))
    assert under_score.side == "under"
    assert under_score.side in {"over", "under"}


def test_score_candidate_rejects_spread_side():
    """传入 spread 这类非法 side 必须显式报错，而不是默默放行。"""
    with pytest.raises(ValueError):
        score_candidate(**_candidate(side="spread"))


def test_edge_is_model_prob_minus_market_prob():
    """edge = 模型概率 - 市场去水概率。"""
    score = score_candidate(**_candidate(model_prob=0.55, market_prob=0.50))
    assert abs(score.edge - 0.05) < 1e-12


def test_value_score_is_edge_over_stdev():
    """value_score = edge / max(stdev, 1e-6) —— 标准化的优势（Kelly 思路）。"""
    score = score_candidate(**_candidate(
        model_prob=0.55, market_prob=0.50, model_prob_stdev=0.025
    ))
    assert abs(score.value_score - 0.05 / 0.025) < 1e-9


def test_value_score_uses_floor_when_stdev_is_zero():
    """stdev 为 0 时用 1e-6 兜底，避免除零。"""
    score = score_candidate(**_candidate(
        model_prob=0.55, market_prob=0.50, model_prob_stdev=0.0
    ))
    assert abs(score.value_score - 0.05 / 1e-6) < 1e-3


def test_value_score_is_frozen():
    """ValueScore 是 frozen dataclass —— 不可变，避免下游误改。"""
    score = score_candidate(**_candidate())
    assert isinstance(score, ValueScore)
    with pytest.raises(dataclasses.FrozenInstanceError):
        score.ev = 0.0  # type: ignore[misc]


def test_reason_explains_pass_reason():
    """pass 时 reason 必须说明原因，不能是空串。"""
    score = score_candidate(**_candidate(
        model_prob=1.02 / 1.91, market_prob=0.50
    ))
    assert score.decision == "pass"
    assert score.reason
    assert len(score.reason) > 0


def test_reason_explains_edge_shortfall():
    """edge 不足时 reason 要提到 edge。

    同样用 `odds = 2.10`（EV = +6.05% 过门槛，edge = 0.5% 不过门槛），
    这样卡住的一定是 edge 门槛，reason 才可能（也必须）点名 edge。
    """
    score = score_candidate(**_candidate(
        model_prob=0.505, market_prob=0.50, odds=2.10
    ))
    assert score.decision == "pass"
    assert score.ev > DEFAULT_EV_THRESHOLD
    assert score.edge < DEFAULT_EDGE_THRESHOLD
    assert "edge" in score.reason.lower()


def test_probabilities_must_be_in_unit_interval():
    with pytest.raises(ValueError):
        score_candidate(**_candidate(model_prob=1.5))
    with pytest.raises(ValueError):
        score_candidate(**_candidate(market_prob=-0.1))
