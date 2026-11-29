"""「主队大热门 → Over」筛选策略。

## 这条 edge 的实证依据

2026-11-28，用 2025-26 全赛季 1,315 场（Kaggle fixture）实测：

| 开盘主队让分 | n | 实际 Over 命中率 | 市场收盘概率 | edge | 单位注 ROI |
|---|---|---|---|---|---|
| ≥ +4 | 313 | 55.3% | — | — | — |
| ≥ +5 | 254 | 56.69% | 49.98% | +6.71% | — |
| ≥ +6 | 213 | 56.81% | 49.98% | +6.83% | +13.66% |
| ≥ +7 | 175 | 58.29% | 50.00% | +8.28% | — |
| ≥ +8 | 134 | 58.96% | 49.97% | +8.98% | — |

逐月 ROI 6/7 为正（唯一负的是 2026-01，-29%）。
控制月份效应后仍显著（t = 3.22，Cohen's d = 0.24）。

## 机制

主队大热门 → 第三节碾压 → 垃圾时间刷分 → 总分超预期，
而**收盘线完全没给这个机制定价** —— 热门组收盘 over 概率几乎正好 50%。

主客不对称：客队大热门组效应为 -1.07（方向相反），所以只做主队热门。

## 与「训练概率模型」的根本区别

这条策略**不比市场更准**，它找的是**市场系统性漏定价的机制**。
所以判定门槛不是「概率优势」，而是「这个机制是否被市场定价」——
若收盘概率已经很看好大分（> 58%），说明市场给这机制定价了，edge 已被吃掉。

## 防前视

必须用**开盘**让分（`open_ts` 时刻的线）。
收盘让分是赛后信息，用它筛选等于用结果下注。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

# 市场收盘 over 概率超过这个值 -> 认为市场已给「大热门碾压」机制定价，edge 被吃掉
MAX_CLOSE_OVER_PROB = 0.58

# 默认让分门槛（+6 是实测 edge 稳定为正且样本量够的档位）
DEFAULT_MIN_MARGIN = 6.0


@dataclass(frozen=True)
class TotalsPick:
    """一条可下注的大小分推荐。"""

    game_id: str
    home: str
    away: str
    side: str  # "over" | "under"
    line: float
    favorite_margin: float
    open_line: float
    close_line: float
    reason: str


def select_favorite_totals(
    games: Sequence[dict[str, Any]],
    min_margin: float = DEFAULT_MIN_MARGIN,
    max_close_over_prob: float = MAX_CLOSE_OVER_PROB,
) -> list[TotalsPick]:
    """筛出「主队大热门 → Over」的场次。

    ## 筛选条件

    1. **开盘**主队让分 ≥ `min_margin`（正数 = 主队热门）
    2. 收盘线存在（没盘口无从下注）
    3. 收盘 over 概率 ≤ `max_close_over_prob`
       —— 市场已经看好大分时，这个机制已被定价，edge 不在了

    ## Args:
        games: 每项需含
            - game_id / home / away
            - open_favorite_margin: 开盘主队让分（正 = 主队热门）
            - close_total: 收盘总分线
            - close_over_prob: 收盘 over 概率
            - open_total: 开盘总分线（可选，用于复盘）
        min_margin: 让分门槛。
        max_close_over_prob: 市场已定价的上限。

    Returns:
        推荐列表，按让分幅度降序（幅度越大 edge 越强）。
    """
    picks: list[TotalsPick] = []

    for g in games:
        margin = g.get("open_favorite_margin")
        close_total = g.get("close_total")
        close_prob = g.get("close_over_prob")
        open_total = g.get("open_total")

        if margin is None or close_total is None:
            continue
        if margin < min_margin:
            continue
        if close_prob is not None and close_prob > max_close_over_prob:
            continue

        picks.append(
            TotalsPick(
                game_id=str(g.get("game_id", "")),
                home=str(g.get("home", "")),
                away=str(g.get("away", "")),
                side="over",
                line=float(close_total),
                favorite_margin=float(margin),
                open_line=float(open_total) if open_total is not None else float("nan"),
                close_line=float(close_total),
                reason=(
                    f"开盘主队让分 {margin:+.1f}（热门）-> "
                    f"碾压后垃圾时间刷分风险，收盘线 {float(close_total):.1f} 未定价"
                ),
            )
        )

    picks.sort(key=lambda p: p.favorite_margin, reverse=True)
    return picks
