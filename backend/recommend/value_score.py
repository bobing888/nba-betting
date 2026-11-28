"""ValueScore —— 把「模型概率 vs 市场概率」变成买/不买的决策。

## 三个数分别是什么

| 指标 | 公式 | 含义 |
|---|---|---|
| `edge` | `model_prob - market_prob` | 模型比市场看好多少（百分点） |
| `ev` | `model_prob * decimal_odds - 1` | 押 1 单位的期望收益 |
| `value_score` | `edge / max(stdev, 1e-6)` | 标准化优势（Kelly 思路） |

## 为什么 EV 门槛之外还要 edge 门槛

只卡 EV 会漏掉一类危险信号：**高方差幻觉**。

模型给出一个很极端的概率（比如 over = 0.75），EV 自然很高，
但这个极端概率往往来自模型的不确定性，而不是真正的信息优势。
真正稳定的优势必须同时满足：

```
ev   >= 3%   且   edge >= 1%
```

- EV 门槛：保证赔率层面的收益值得承担波动。
- edge 门槛：保证优势的方向和幅度本身站得住。

两个条件是**与**关系 —— 任一不满足都是 `pass`。

## 为什么 value_score 要除以 stdev

同样是 edge = 5%，模型分布很窄（stdev 1%）和很宽（stdev 10%）
是完全不同的两回事。前者是稳定信号，后者是运气。

`edge / stdev` 相当于把优势换算成「多少个标准差」，
和 Kelly 公式的精神一致 —— 按优势的确定性来分配仓位。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# ── 硬门槛 ─────────────────────────────────────────────────

#: EV 门槛：期望收益至少 3%。
#:
#: 为什么是 3%：NBA 大小分的常规水钱约 4.5%（vig），
#: 再加上模型误差（实测分位模型的区间覆盖率约 80%，
#: 意味着概率本身带 ±2-3% 的误差），
#: 低于 3% 的 EV 在噪声里站不住。
DEFAULT_EV_THRESHOLD = 0.03

#: edge 门槛：模型比市场去水概率至少高 1 个百分点。
#:
#: 为什么是 1%：模型概率的经验误差量级就是 1-3%，
#: 低于 1% 的优势无法和模型噪声区分开。
DEFAULT_EDGE_THRESHOLD = 0.01

#: value_score 计算时 stdev 的下限，避免除零。
STDEV_FLOOR = 1e-6

#: 允许的 side —— **只做 over / under**，绝不做让分盘。
VALID_SIDES = ("over", "under")


@dataclass(frozen=True)
class ValueScore:
    """一条候选盘口的完整评估结果。

    ## 为什么要 frozen

    这条记录会被推送到 API、落库、发飞书/钉钉。
    任何一处中途改字段都会让「推出去的」和「落库的」对不上，
    事后复盘时无法确定当时到底推的是什么。
    """

    game_id: str
    side: str  # "over" | "under"
    line: float
    odds: float  # 十进制赔率
    book: str
    model_prob: float
    market_prob: float  # 去水后
    edge: float
    ev: float
    value_score: float
    decision: str  # "bet" | "pass"
    reason: str


def compute_ev(model_prob: float, decimal_odds: float) -> float:
    """期望收益：`model_prob * decimal_odds - 1`。

    押 1 单位，赢了拿 `decimal_odds`，输了归零，
    所以期望 = `model_prob * decimal_odds`。

    Args:
        model_prob: 模型给这一侧的概率 ∈ [0, 1]。
        decimal_odds: 十进制赔率 > 1.0。

    Returns:
        EV。> 0 表示正期望。

    Raises:
        ValueError: 赔率 <= 1.0（无效报价）。
    """
    if decimal_odds <= 1.0:
        raise ValueError(f"decimal odds must be > 1.0, got {decimal_odds}")
    return model_prob * decimal_odds - 1.0


def score_candidate(
    game_id: str,
    side: str,
    line: float,
    odds: float,
    book: str,
    model_prob: float,
    market_prob: float,
    model_prob_stdev: Optional[float] = None,
    ev_threshold: float = DEFAULT_EV_THRESHOLD,
    edge_threshold: float = DEFAULT_EDGE_THRESHOLD,
) -> ValueScore:
    """给一条候选盘口打分并判定买/不买。

    Args:
        game_id: NBA 官方 game_id。
        side: "over" 或 "under" —— 其他值一律拒绝。
        line: 盘口线（如 218.5）。
        odds: 十进制赔率。
        book: 博彩公司名。
        model_prob: 模型给这一侧的概率。
        market_prob: 市场去水后给这一侧的概率。
        model_prob_stdev: 模型概率的标准差。用于算标准化优势
            （value_score）。None 时按 0 处理 —— 此时 value_score
            退化成 edge / 1e-6，非常大，但**门槛判定不受影响**
            （门槛只看 edge 和 ev）。
        ev_threshold: EV 门槛。
        edge_threshold: edge 门槛。

    Returns:
        ValueScore。

    Raises:
        ValueError: side 非法、概率不在 [0, 1]、赔率非法。
    """
    if side not in VALID_SIDES:
        raise ValueError(
            f"side must be one of {VALID_SIDES} (totals only, never spread), got {side!r}"
        )
    if not 0.0 <= model_prob <= 1.0:
        raise ValueError(f"model_prob must be in [0, 1], got {model_prob}")
    if not 0.0 <= market_prob <= 1.0:
        raise ValueError(f"market_prob must be in [0, 1], got {market_prob}")

    odds = float(odds)
    ev = compute_ev(float(model_prob), odds)
    edge = float(model_prob) - float(market_prob)

    stdev = float(model_prob_stdev) if model_prob_stdev is not None else 0.0
    value_score = edge / max(stdev, STDEV_FLOOR)

    decision, reason = _judge(ev, edge, ev_threshold, edge_threshold)

    return ValueScore(
        game_id=game_id,
        side=side,
        line=float(line),
        odds=odds,
        book=book,
        model_prob=float(model_prob),
        market_prob=float(market_prob),
        edge=edge,
        ev=ev,
        value_score=value_score,
        decision=decision,
        reason=reason,
    )


def _judge(
    ev: float,
    edge: float,
    ev_threshold: float,
    edge_threshold: float,
) -> tuple[str, str]:
    """门槛判定 + 生成可读理由。

    ## 为什么理由要写清「哪一条没过」

    被否的候选会被落库，事后要靠 reason 判断门槛是不是定得太严。
    只写「不达标」等于没写 —— 复盘时无从下手。

    两条门槛要**分别点名**：
    - EV 不足 -> reason 里出现 "EV"
    - edge 不足 -> reason 里出现 "edge"

    复盘时需要一眼看出「卡在哪一条」，而不是自己猜。
    """
    if ev < ev_threshold:
        return (
            "pass",
            f"EV {ev * 100:.1f}% 低于门槛 {ev_threshold * 100:.1f}%",
        )
    if edge < edge_threshold:
        return (
            "pass",
            f"EV {ev * 100:.1f}% 达标，但 edge 优势 {edge * 100:.1f}% "
            f"低于门槛 {edge_threshold * 100:.1f}%"
            f"（优势可能来自模型方差而非信息优势）",
        )
    return (
        "bet",
        f"EV {ev * 100:.1f}% ≥ {ev_threshold * 100:.1f}%，"
        f"edge 优势 {edge * 100:.1f}% ≥ {edge_threshold * 100:.1f}%",
    )
