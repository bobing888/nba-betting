"""回测指标的测试。

其中 CLV（closing line value）是这个项目的**北极星指标**：

```
CLV = 模型概率 - 收盘 no-vig 概率
```

CLV 为正说明模型比市场更早/更准 —— 即使短期输钱也说明模型有价值。
这比命中率诚实得多，也比命中率难得多。
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from backend.backtest.metrics import (
    BetResult,
    brier_score,
    calibration_error,
    clv,
    log_loss,
    max_drawdown,
    mean_clv,
    roi,
)

# ── Brier score ───────────────────────────────────────────────


def test_brier_score_is_zero_for_perfect_predictions():
    """全对 -> Brier = 0.0。"""
    y_true = np.array([1, 0, 1, 0], dtype=np.float64)
    y_prob = np.array([1.0, 0.0, 1.0, 0.0], dtype=np.float64)

    assert brier_score(y_true, y_prob) == 0.0


def test_brier_score_known_value():
    """手算值：y_true=[1,0], y_prob=[0.9,0.2] -> (0.01 + 0.04)/2 = 0.025。"""
    y_true = np.array([1, 0], dtype=np.float64)
    y_prob = np.array([0.9, 0.2], dtype=np.float64)

    assert brier_score(y_true, y_prob) == pytest.approx(0.025)


def test_brier_score_rejects_length_mismatch():
    """长度不一致必须显式报错。"""
    with pytest.raises(ValueError):
        brier_score(np.array([1, 0]), np.array([0.5]))


# ── Log loss ───────────────────────────────────────────────────


def test_log_loss_handles_probability_zero():
    """p=0 且 y_true=1 -> log loss = inf，但**不抛异常**。

    注：p=0 且 y_true=0 不是 inf —— 预测「不发生」而它真的没发生，
    这是**完美预测**，loss = 0。只在「自信且错」时才无穷。
    """
    y_true = np.array([1], dtype=np.float64)
    y_prob = np.array([0.0], dtype=np.float64)

    value = log_loss(y_true, y_prob)

    assert math.isinf(value)


def test_log_loss_zero_probability_with_correct_outcome_is_zero():
    """p=0 且 y_true=0 -> loss = 0（完美预测，不是 inf）。"""
    y_true = np.array([0], dtype=np.float64)
    y_prob = np.array([0.0], dtype=np.float64)

    assert log_loss(y_true, y_prob) == pytest.approx(0.0)


def test_log_loss_known_value():
    """y_true=[1], y_prob=[0.8] -> -ln(0.8) = 0.2231..."""
    y_true = np.array([1], dtype=np.float64)
    y_prob = np.array([0.8], dtype=np.float64)

    assert log_loss(y_true, y_prob) == pytest.approx(0.22314355131420976)


def test_log_loss_is_finite_for_valid_probabilities():
    """eps 裁剪后不会溢出。"""
    y_true = np.array([1, 0], dtype=np.float64)
    y_prob = np.array([0.999, 0.001], dtype=np.float64)

    value = log_loss(y_true, y_prob)

    assert math.isfinite(value)


# ── CLV ────────────────────────────────────────────────────────


def test_clv_compares_closing_prob_to_market():
    """模型 0.55 vs 收盘 no-vig 0.50 -> CLV > 0。"""
    assert clv(0.55, 0.50) == pytest.approx(0.05)
    assert clv(0.55, 0.50) > 0


def test_clv_is_negative_when_model_underrates_market():
    """模型概率低于市场 -> CLV < 0（模型没价值）。"""
    assert clv(0.45, 0.50) < 0


def test_clv_zero_when_model_matches_market():
    """完全一致 -> CLV = 0。"""
    assert clv(0.50, 0.50) == 0.0


# ── ROI ────────────────────────────────────────────────────────


def test_roi_from_bets():
    """win_rate=0.55, odds=1.91 -> ROI = 0.55*0.91 - 0.45 = 0.0505。"""
    bets = [
        BetResult(won=True, odds=1.91),
        BetResult(won=False, odds=1.91),
    ]

    # 手算：1 胜 1 负，赔率相同 -> ROI = (1*0.91 - 1)/2 = -0.045
    assert roi(bets) == pytest.approx(-0.045)


def test_roi_matches_win_rate_formula():
    """ROI = win_rate * (odds - 1) - (1 - win_rate)。"""
    # 10 注全赢，赔率 1.91 -> ROI = 0.91
    bets = [BetResult(won=True, odds=1.91) for _ in range(10)]
    assert roi(bets) == pytest.approx(0.91)

    # 10 注全输 -> ROI = -1.0
    losses = [BetResult(won=False, odds=1.91) for _ in range(10)]
    assert roi(losses) == pytest.approx(-1.0)


def test_roi_of_empty_bets_is_zero():
    """没有下注 -> ROI = 0（不是 NaN）。"""
    assert roi([]) == 0.0


# ── 最大回撤 ───────────────────────────────────────────────────


def test_max_drawdown_is_positive_fraction():
    """累计收益曲线 100 -> 120 -> 80 -> 90 -> 回撤 = (120-80)/120 = 0.3333。

    注意峰值取的是**历史最高点**（120），不是初始值（100）。
    """
    curve = [100.0, 120.0, 80.0, 90.0]

    assert max_drawdown(curve) == pytest.approx(40.0 / 120.0)


def test_max_drawdown_of_monotonic_growth_is_zero():
    """一路上涨 -> 无回撤。"""
    assert max_drawdown([100.0, 110.0, 120.0]) == 0.0


# ── 平均 CLV ───────────────────────────────────────────────────


def test_mean_clv_accepts_numpy_arrays():
    """numpy 数组输入必须可用 —— 之前 `if not model_probs` 会抛
    「truth value is an array is ambiguous」。"""
    model_probs = np.array([0.55, 0.45, 0.60])
    closing_probs = np.array([0.50, 0.50, 0.55])

    assert mean_clv(model_probs, closing_probs) == pytest.approx(
        (0.05 + (-0.05) + 0.05) / 3.0
    )


def test_mean_clv_rejects_length_mismatch():
    """长度不一致必须显式报错。"""
    with pytest.raises(ValueError):
        mean_clv([0.5, 0.6], [0.5])


def test_mean_clv_rejects_empty():
    """空数组无法算均值 —— 显式报错，不返回 NaN。"""
    with pytest.raises(ValueError):
        mean_clv([], [])


# ── 校准误差 ───────────────────────────────────────────────────


def test_calibration_error_is_zero_for_perfectly_calibrated():
    """说 70% 的那批真的发生 70% -> ECE = 0。"""
    y_true = np.array([1] * 70 + [0] * 30, dtype=np.float64)
    y_prob = np.array([0.7] * 100, dtype=np.float64)

    assert calibration_error(y_true, y_prob, n_bins=10) == pytest.approx(0.0)


def test_calibration_error_detects_overconfidence():
    """说 90% 但只发生 50% -> ECE > 0。"""
    y_true = np.array([1] * 50 + [0] * 50, dtype=np.float64)
    y_prob = np.array([0.9] * 100, dtype=np.float64)

    assert calibration_error(y_true, y_prob, n_bins=10) > 0.3
