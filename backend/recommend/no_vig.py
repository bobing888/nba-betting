"""推荐层去水 —— **薄封装**，不重复实现。

## 为什么要有这个模块

推荐层需要「去水后的市场概率」来算 edge。但去水公式已经在
`backend/features/market.py` 里实现过了。如果推荐层再抄一遍，
两边就会各自漂移 —— 特征层改了公式，推荐层没改，
推荐出来的 edge 和模型训练时用的市场概率对不上，
且这种错误**不会报错**，只会安静地让所有推荐失真。

所以这里的唯一职责是：**显式地把权威实现转出来**，
让「推荐层用了哪套去水」这件事在代码里一眼可见。

## 调用示例

```python
from backend.recommend.no_vig import implied_prob_no_vig, implied_prob_from_american

# 从美式赔率直接拿含水概率
p_raw = implied_prob_from_american(-115.0)

# 从两侧十进制赔率拿去水概率（over 侧）
p_over = implied_prob_no_vig(1.8695652173913042, 1.9090909090909092)
```
"""

from __future__ import annotations

from backend.features.market import (
    american_to_decimal,
    implied_probability,
    no_vig_probabilities,
)


def implied_prob_from_american(american: float) -> float:
    """美式赔率 -> 含水的隐含概率。

    ## 口径说明

    这是**含水**概率（overround 还在里面），不是去水概率。
    单侧赔率无法去水 —— 去水需要两侧报价。
    要去水请用 `implied_prob_no_vig`。

    ```
    -115 -> 1 / (1 + 100/115) = 0.5349
    +130 -> 1 / (1 + 100/130) = 0.5652
    ```

    Args:
        american: 美式赔率（负数 = 热门）。

    Returns:
        隐含概率 ∈ (0, 1)。

    Raises:
        ValueError: american 为 0（无意义报价）。
    """
    decimal_odds = american_to_decimal(float(american))
    return implied_probability(decimal_odds)


def implied_prob_no_vig(
    over_odds: float,
    under_odds: float,
) -> tuple[float, float]:
    """去水后的市场概率 (over 概率, under 概率)。

    ## 为什么要去水

    直接拿 `1 / decimal_odds` 当 over 概率，会系统性高估 2-5%
    —— 因为两侧概率之和 > 1，多出来的就是水钱。
    这个方向性偏差足以吃掉全部 edge，让模型永远看空 over。

    ## 实现约定

    **直接复用 `backend.features.market.no_vig_probabilities`**，
    不在这里另写一份公式 —— 见模块 docstring。

    返回类型与 `features.market.no_vig_probabilities` **完全一致**
    （`(p_over, p_under)` 元组），这样调用方可以无差别地换用
    两个模块，不会有「一个是 float、一个是 tuple」的惊喜。

    Args:
        over_odds: over 侧十进制赔率。
        under_odds: under 侧十进制赔率。

    Returns:
        (p_over, p_under)，两者之和为 1.0。

    Raises:
        ValueError: 赔率非法（<= 1.0）。
    """
    return no_vig_probabilities(float(over_odds), float(under_odds))


def implied_prob_no_vig_side(
    over_odds: float,
    under_odds: float,
    side: str = "over",
) -> float:
    """去水后的**单侧**市场概率。

    便利封装：内部仍然走 `features.market` 的权威实现，
    只是省掉调用方解包元组。

    Args:
        over_odds: over 侧十进制赔率。
        under_odds: under 侧十进制赔率。
        side: 取哪一侧（"over" / "under"）。只允许这两者 ——
               本项目绝不做让分盘。

    Returns:
        去水后的概率 ∈ (0, 1)。

    Raises:
        ValueError: 赔率非法，或 side 不是 over / under。
    """
    if side not in ("over", "under"):
        raise ValueError(f"side must be 'over' or 'under', got {side!r}")

    p_over, p_under = implied_prob_no_vig(over_odds, under_odds)
    return p_over if side == "over" else p_under
