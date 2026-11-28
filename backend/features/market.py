"""特征层 —— 从原始数据算出模型能用的特征。

## 三类特征

| 类别 | 例子 | 来源 |
|---|---|---|
| 市场特征 | 共识线、去水概率、盘口移动、锐盘偏离 | theoddsgap / Kaggle |
| 球队特征 | 近 10 场得分、让分、主客场 | 历史比赛 |
| 剧本特征 | 节奏、效率、垃圾时间 | boxscore |

## 核心概念：去水（no-vig）

博彩公司在 over/under 两侧都收水（vig / juice）。美式赔率 -110 的
真实概率不是 50%，而是：

```
p_raw = 1 / (1 + 110/100) = 0.4762
```

两侧的 p_raw 加起来 > 1（实际约 1.045），多出来的就是水钱。
**去水**就是把两侧概率归一化：

```
p_over_fair = p_raw_over / (p_raw_over + p_raw_under)
```

**为什么必须去水**：直接用 `1/1.9 = 0.526` 当 over 概率，
会系统性高估 2-5%，让模型永远看空 over —— 方向性偏差，
足以吃掉全部 edge。

## 赔率口径

内部**一律十进制**（decimal）。美式转十进制：

```
-110 -> 1 + 100/110 = 1.9091
+130 -> 1 + 100/130 = 1.7692
```
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Optional

# ── 赔率换算 ───────────────────────────────────────────────


def american_to_decimal(american: float) -> float:
    """美式赔率 -> 十进制。"""
    if american == 0:
        raise ValueError("american odds cannot be 0")
    if american > 0:
        return 1.0 + 100.0 / american
    return 1.0 + 100.0 / abs(american)


def decimal_to_american(decimal: float) -> float:
    """十进制赔率 -> 美式。

    ```
    1.9091 -> -110
    1.7692 -> +130
    2.0000 -> +100
    ```
    """
    if decimal <= 1.0:
        raise ValueError(f"decimal odds must be > 1.0, got {decimal}")
    # d < 2.0 时是负赔率（favorite），d >= 2.0 时是正赔率（underdog）
    if decimal >= 2.0:
        return round((decimal - 1.0) * 100)
    return round(-100.0 / (decimal - 1.0))


def implied_probability(decimal_odds: float) -> float:
    """十进制赔率 -> 含水的隐含概率。"""
    if decimal_odds <= 1.0:
        raise ValueError(f"decimal odds must be > 1.0, got {decimal_odds}")
    return 1.0 / decimal_odds


# 「无市场」的哨兵赔率。
#
# theoddsgap 用 **-9900** 表示「这家公司在这条线上没有挂盘」
# （实测：novig / polymarket_us 等 book 大量出现）。
# 这不是真实价格 —— -9900 的隐含概率约 0.99，会把去水结果彻底带偏
# （实测 vig 会飙到 0.98，即 98% 水钱）。
#
# 所以凡是这个值，必须当作「无报价」处理。
SENTINEL_ODDS = {-9900.0, -9999.0}


def is_valid_odds(odds: Optional[float]) -> bool:
    """赔率是否是有效报价（美式）。

    排除：
    - None
    - 哨兵值（-9900 / -9999 = 「没挂盘」）
    - 绝对值太小（|odds| < 2 在大小分市场里不是真实报价；
      极端如 +1 意味着 101 倍赔率，实际是数据错误）
    """
    if odds is None:
        return False
    value = float(odds)
    if value in SENTINEL_ODDS:
        return False
    if value == 0:
        return False
    # 美式赔率至少是 ±100 才算正常（+100 = 公平赔率）
    # 放宽到 ±2 以容忍极端但合法的报价
    if abs(value) < 2:
        return False
    return american_to_decimal(value) > 1.0


def no_vig_probabilities(
    over_odds: float, under_odds: float
) -> tuple[float, float]:
    """去水后的 (over 概率, under 概率)。

    Args:
        over_odds: over 侧十进制赔率。
        under_odds: under 侧十进制赔率。

    Returns:
        (p_over, p_under)，两者之和为 1.0。

    Raises:
        ValueError: 赔率 <= 1.0。
    """
    if over_odds <= 1.0 or under_odds <= 1.0:
        raise ValueError(
            f"decimal odds must be > 1.0, got over={over_odds} under={under_odds}"
        )
    raw_over = implied_probability(over_odds)
    raw_under = implied_probability(under_odds)
    total = raw_over + raw_under
    return raw_over / total, raw_under / total


def vig(over_odds: float, under_odds: float) -> float:
    """博彩公司的水钱（vig / overround）。1.045 = 4.5% 水钱。"""
    if over_odds <= 1.0 or under_odds <= 1.0:
        raise ValueError("decimal odds must be > 1.0")
    return implied_probability(over_odds) + implied_probability(under_odds) - 1.0


# ── 市场共识 ───────────────────────────────────────────────


@dataclass(frozen=True)
class ConsensusLine:
    """市场共识线。

    ## 怎么算

    对同一场比赛的所有博彩公司，取**当前线**的中位数（不是均值 ——
    均值会被极端值拉偏）。

    对每条线的 over/under 赔率先去水，再按线加权平均，
    得到「市场对 over 的隐含概率」，再反推出「市场的等效总分」。

    ## 为什么用中位数

    博彩公司会挂一些「诱饵线」（故意偏离共识来吸引注意力）。
    均值会被这些离群值污染，中位数不会。
    """

    line: float
    p_over: float
    p_under: float
    n_books: int
    # 每家公司的 (line, over_odds, under_odds)
    quotes: tuple[tuple[float, float, float], ...] = ()

    @property
    def spread_from_median(self) -> float:
        """共识线与中位线的差（应恒为 0，留作扩展）。"""
        return 0.0


def _normalize_quotes(
    quotes: Sequence[tuple[float, float, float]],
) -> list[tuple[float, float, float]]:
    """把 (line, over_american, under_american) 归一化成 (line, over_dec, under_dec)。

    过滤掉无效报价（哨兵值 / 非法赔率）。**唯一的转换点** ——
    避免 american -> decimal -> american 的双重转换。
    """
    valid = []
    for line, over_odds, under_odds in quotes:
        if line is None:
            continue
        if not is_valid_odds(over_odds) or not is_valid_odds(under_odds):
            continue
        valid.append((float(line), american_to_decimal(float(over_odds)),
                      american_to_decimal(float(under_odds))))
    return valid


def compute_consensus(
    quotes: Sequence[tuple[float, float, float]],
) -> Optional[ConsensusLine]:
    """从各家盘口算市场共识。

    Args:
        quotes: (line, over_odds, under_odds) 列表，赔率为**美式**
                （如 -110）。

    Returns:
        ConsensusLine；无有效报价时返回 None。
    """
    valid = _normalize_quotes(quotes)
    if not valid:
        return None

    lines = sorted(q[0] for q in valid)
    median_line = lines[len(lines) // 2] if len(lines) % 2 else (
        lines[len(lines) // 2 - 1] + lines[len(lines) // 2]
    ) / 2

    # 每家的 over 去水概率
    p_over_list = [no_vig_probabilities(o, u)[0] for _, o, u in valid]
    mean_p_over = sum(p_over_list) / len(p_over_list)

    return ConsensusLine(
        line=median_line,
        p_over=mean_p_over,
        p_under=1.0 - mean_p_over,
        n_books=len(valid),
        quotes=tuple(valid),
    )


def sharp_consensus(
    quotes: Sequence[tuple[float, float, float]],
    sharp_books: Sequence[str] = ("pinnacle",),
) -> Optional[ConsensusLine]:
    """锐盘共识（默认只看 Pinnacle）。

    锐盘（Pinnacle / Betfair / sharp books）的报价是「市场真相」，
    软盘（博彩公司自己的客户）会跟着锐盘走而不是反过来。

    所以有锐盘数据时，**用锐盘代替整体共识**。

    Args:
        quotes: (line, over_american, under_american) 或
                (book, line, over_american, under_american)。
        sharp_books: 视为锐盘的 book 名（小写匹配）。
    """
    sharp_lower = {b.lower() for b in sharp_books}
    selected = []
    for quote in quotes:
        # quote 可能是 (line, over, under) 或 (book, line, over, under)
        if len(quote) == 4:
            book, line, over_odds, under_odds = quote
            if str(book).lower() not in sharp_lower:
                continue
            selected.append((line, over_odds, under_odds))
        else:
            selected.append(quote)
    if not selected:
        return None
    # compute_consensus 内部统一做 american -> decimal，这里不再预转换
    return compute_consensus(selected)


# ── 盘口移动 ───────────────────────────────────────────────


@dataclass(frozen=True)
class LineMovement:
    """盘口移动特征。"""

    open_line: Optional[float]
    close_line: Optional[float]
    open_p_over: Optional[float]
    close_p_over: Optional[float]

    @property
    def line_delta(self) -> Optional[float]:
        """收盘线 - 开盘线。正 = 总分线上调（市场预期更高分）。"""
        if self.open_line is None or self.close_line is None:
            return None
        return self.close_line - self.open_line

    @property
    def prob_delta(self) -> Optional[float]:
        """收盘 over 概率 - 开盘 over 概率。"""
        if self.open_p_over is None or self.close_p_over is None:
            return None
        return self.close_p_over - self.open_p_over

    @property
    def direction(self) -> str:
        """方向标签：up / down / flat / unknown。"""
        delta = self.line_delta
        if delta is None:
            return "unknown"
        if delta > 0.5:
            return "up"
        if delta < -0.5:
            return "down"
        return "flat"


def sharp_deviation(
    consensus_line: float,
    pinnacle_line: Optional[float],
    tolerance: float = 1.5,
) -> Optional[float]:
    """锐盘与共识线的偏离。

    含义：**软盘比锐盘高**（deviation > 0）-> 软盘在吸引大额注，
    往往过度看好 over；反之可能过度看好 under。

    返回 None 表示没有锐盘数据或偏离在容忍带内。
    """
    if pinnacle_line is None:
        return None
    deviation = consensus_line - pinnacle_line
    if abs(deviation) <= tolerance:
        return None
    return deviation
