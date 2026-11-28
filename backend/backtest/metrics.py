"""回测指标 —— 诚实报告模型价值的那把尺子。

## 为什么 CLV 是北极星指标

命中率会骗人：
- 样本量 200 注、命中率 53% -> 统计上和抛硬币没区别
- 短期运气可以覆盖任何模型
- 「命中率 55%」不告诉你**赔了多少钱**

**CLV（closing line value）** 是模型概率与收盘盘口 no-vig 概率之差：

```
CLV = p_model - p_closing_no_vig
```

CLV 为正说明模型比收盘市场更准 —— 收盘线是**信息最全**的市场共识
（所有博彩公司、锐盘、散户资金都反映在最后那一刻）。
如果你在收盘前就比它准，那你抓到了真实的市场优势。

**即使短期输钱，CLV 为正也说明模型有价值。**
反过来，CLV 为负但短期赢钱，说明赢的是运气。

这比命中率诚实得多，也比命中率难得多。

## 指标清单

| 指标 | 含义 | 越低越好？ |
|---|---|---|
| Brier score | 概率预测误差（越小越好） | 是 |
| Log loss | 对数损失（越小越好） | 是 |
| CLV | 比收盘线好多少（均值 > 0 才有价值） | 越大越好 |
| ROI | 投注回报率 | 越大越好 |
| Max drawdown | 最大回撤 | 越小越好 |

## 口径约定

- `y_true` = 1 表示 over 赢，0 表示 under 赢
- `y_prob` = 模型给出的 **over** 概率
- 赔率一律**十进制**（decimal）
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Optional

import numpy as np


@dataclass(frozen=True)
class BetResult:
    """一注投注的结果。

    Attributes:
        won: 是否赢盘。
        odds: 十进制赔率（含本金，如 1.91）。
        stake: 投注额（默认 1 单位）。
        model_prob: 下注时模型给出的 over 概率（可选，用于算 CLV）。
        closing_prob: 收盘 no-vig over 概率（可选，用于算 CLV）。
    """

    won: bool
    odds: float
    stake: float = 1.0
    model_prob: Optional[float] = None
    closing_prob: Optional[float] = None

    @property
    def profit(self) -> float:
        """净盈亏（十进制赔率下：赢 -> stake*(odds-1)，输 -> -stake）。"""
        if self.won:
            return self.stake * (self.odds - 1.0)
        return -self.stake


def _as_arrays(
    y_true: np.ndarray, y_prob: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """把输入转成 float64 一维数组并校验长度。

    Raises:
        ValueError: 长度不一致或为空。
    """
    true_arr = np.asarray(y_true, dtype=np.float64).reshape(-1)
    prob_arr = np.asarray(y_prob, dtype=np.float64).reshape(-1)

    if len(true_arr) != len(prob_arr):
        raise ValueError(
            f"y_true and y_prob length mismatch: {len(true_arr)} vs {len(prob_arr)}"
        )
    if len(true_arr) == 0:
        raise ValueError("cannot score empty arrays")
    return true_arr, prob_arr


def brier_score(y_true: np.ndarray, y_prob: np.ndarray) -> float:
    """Brier score —— 概率预测的均方误差。

    ```
    Brier = mean((p - y)^2)
    ```

    取值 0 ~ 1（越低越好）。完美预测 = 0，完全颠倒 = 1。
    基准：始终猜 0.5 -> 0.25。

    Args:
        y_true: 真实标签（1 = over 赢，0 = under 赢）。
        y_prob: 模型给出的 over 概率。

    Returns:
        Brier score。

    Raises:
        ValueError: 长度不一致或数组为空。
    """
    true_arr, prob_arr = _as_arrays(y_true, y_prob)
    return float(np.mean((prob_arr - true_arr) ** 2))


def log_loss(y_true: np.ndarray, y_prob: np.ndarray, eps: float = 1e-15) -> float:
    """对数损失（交叉熵）。

    ```
    logloss = -mean(y*ln(p) + (1-y)*ln(1-p))
    ```

    对**错误且自信**的预测惩罚极重 —— 这是它比 Brier 更严格的地方。

    ## `eps` 的作用

    `p=0` 且 `y=1` 时数学上是 `+inf`。这里不抛异常而是**裁剪概率**：
    `p` 下限 `eps`，`1-p` 下限 `eps`。结果是 `inf`（真的无信息）
    或一个极大但有限的数（几乎肯定错）。

    不抛异常的理由：回测要**跑完整批次**才能报告完整指标，
    因为一条坏样本就中断整场回测是不可接受的。
    想知道有没有极端样本，看 `np.isinf(result)`。

    Args:
        y_true: 真实标签。
        y_prob: 模型给出的 over 概率。
        eps: 概率裁剪下限。

    Returns:
        对数损失；极端情况下为 `inf`。

    Raises:
        ValueError: 长度不一致或数组为空。
    """
    true_arr, prob_arr = _as_arrays(y_true, y_prob)

    clipped = np.clip(prob_arr, eps, 1.0 - eps)
    losses = -(true_arr * np.log(clipped) + (1.0 - true_arr) * np.log(1.0 - clipped))

    # 原本就是 p=0 且 y=1（或 p=1 且 y=0）的情况 -> 真正的无穷
    infinite = ((prob_arr <= 0.0) & (true_arr > 0.5)) | (
        (prob_arr >= 1.0) & (true_arr < 0.5)
    )
    if infinite.any():
        return float("inf")
    return float(np.mean(losses))


def clv(model_prob: float, closing_no_vig_prob: float) -> float:
    """CLV —— 模型概率减去收盘盘口的 no-vig 概率。

    ```
    CLV = p_model - p_closing_no_vig
    ```

    ## 读法

    - `CLV > 0` —— 模型比收盘市场更准。**这是模型有价值的证据。**
    - `CLV < 0` —— 模型比收盘市场更差（哪怕短期赢钱）。
    - `CLV ≈ 0` —— 模型和市场等价，没有增量。

    ## 为什么用 no-vig 概率而不是赔率

    赔率含水（vig），直接比赔率会把「水钱变化」误当成模型能力。
    去水后的概率才是同一口径的比较。

    Args:
        model_prob: 模型给出的 over 概率。
        closing_no_vig_prob: 收盘盘口去水后的 over 概率。

    Returns:
        CLV 差值。
    """
    return float(model_prob) - float(closing_no_vig_prob)


def roi(bets: Sequence[BetResult]) -> float:
    """投注 ROI（回报率）。

    ```
    ROI = 总盈亏 / 总投注额
    ```

    等价于 `win_rate * (odds - 1) - (1 - win_rate)`（赔率恒定时）。

    空投注列表返回 0.0（而不是 NaN）—— 没下注就没有 ROI。

    Args:
        bets: 投注结果列表。

    Returns:
        ROI（1.0 = 100% 回报，-1.0 = 全输）。
    """
    if not bets:
        return 0.0

    total_stake = sum(b.stake for b in bets)
    if total_stake <= 0:
        raise ValueError("total stake must be > 0")
    total_profit = sum(b.profit for b in bets)
    return float(total_profit / total_stake)


def win_rate(bets: Sequence[BetResult]) -> float:
    """胜率（0 ~ 1）。空列表返回 0.0。"""
    if not bets:
        return 0.0
    return float(sum(1 for b in bets if b.won) / len(bets))


def max_drawdown(equity_curve: Sequence[float]) -> float:
    """最大回撤（正数，表示下跌比例）。

    ```
    drawdown_t = (peak_t - equity_t) / peak_t
    max_drawdown = max(drawdown_t)
    ```

    用**比例**而不是绝对值 —— 不同资金规模下比例才可比。

    Args:
        equity_curve: 按时间顺序的净值序列（首元素通常是初始资金）。

    Returns:
        最大回撤（0.0 ~ 1.0）。少于 2 个点时返回 0.0。
    """
    if len(equity_curve) < 2:
        return 0.0

    peak = float("-inf")
    worst = 0.0
    for value in equity_curve:
        peak = max(peak, float(value))
        if peak > 0:
            worst = max(worst, (peak - float(value)) / peak)
    return float(worst)


def mean_clv(model_probs: Sequence[float], closing_probs: Sequence[float]) -> float:
    """一批样本的平均 CLV。

    这是判断模型价值的核心数字：> 0 说明模型在收盘前就比市场准。

    Raises:
        ValueError: 长度不一致或为空。
    """
    model_list = list(model_probs)
    closing_list = list(closing_probs)
    if len(model_list) != len(closing_list):
        raise ValueError(
            f"model_probs and closing_probs length mismatch: "
            f"{len(model_list)} vs {len(closing_list)}"
        )
    if not model_list:
        raise ValueError("cannot compute mean CLV of empty arrays")

    values = [clv(m, c) for m, c in zip(model_list, closing_list)]
    return float(sum(values) / len(values))


def calibration_error(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    n_bins: int = 10,
) -> float:
    """校准误差（分箱 ECE）。

    把预测概率分成 n_bins 个桶，每个桶内比较「平均预测概率」
    和「实际命中率」，再按桶内样本量加权平均。

    ECE = 0 说明「说 70% 就真的发生 70%」—— 概率可用于算 EV 的前提。

    Args:
        y_true: 真实标签。
        y_prob: 模型给出的 over 概率。
        n_bins: 分箱数量。

    Returns:
        ECE（0 ~ 1，越小越好）。
    """
    true_arr, prob_arr = _as_arrays(y_true, y_prob)
    if n_bins < 1:
        raise ValueError("n_bins must be >= 1")

    edges = np.linspace(0.0, 1.0, n_bins + 1)
    total = 0.0
    n = len(true_arr)
    for i in range(n_bins):
        low, high = edges[i], edges[i + 1]
        # 最后一个桶闭合右端点，确保 p=1.0 被计入
        mask = (prob_arr >= low) & (
            prob_arr <= high if i == n_bins - 1 else prob_arr < high
        )
        count = int(mask.sum())
        if count == 0:
            continue
        avg_pred = float(prob_arr[mask].mean())
        actual = float(true_arr[mask].mean())
        total += (count / n) * abs(avg_pred - actual)
    return float(total)


def _finite_or_none(value: float) -> Optional[float]:
    """inf/NaN 转 None —— 便于 JSON 序列化。"""
    if value is None or math.isnan(value) or math.isinf(value):
        return None
    return float(value)
