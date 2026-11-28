"""推荐服务 —— 组装候选、排序、渲染。

## 职责边界

这一层**不做数学**。所有概率、EV、门槛判定都在
`value_score` 里完成，服务只负责：

1. 把候选整理成清单（按价值排序）
2. 渲染成人类可读 / 可推送的文本

这样分层的好处是：TASK 14 的 LLM 分析层、TASK 15 的 API 层、
TASK 16 的推送层都只需要消费同一份 `ValueScore`，不会各自算一套。

## 为什么被否的候选也返回

被否候选是**评估门槛的唯一依据**。如果只返回「买」的推荐，
事后复盘时无法判断门槛是不是太严、误杀了多少好机会。
所以清单里全部候选都保留，用 `decision` 区分。

## 排序为什么用 value_score 而不是 ev

EV 受赔率绝对水平影响 —— 高赔率盘口的 EV 天然更容易做大，
但风险也更高。value_score（edge / stdev）是标准化的优势，
跨盘口可比 —— 「哪条线的机会最干净」应该用它排序。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from backend.recommend.value_score import ValueScore

# ── 渲染常量 ───────────────────────────────────────────────

_SEPARATOR = "─" * 40
_DECISION_LABEL = {"bet": "✅ 值得买", "pass": "⛔ 不买"}


class RecommendationService:
    """推荐清单的组装与渲染。

    ## 为什么是 class 而不是纯函数

    后续任务（TASK 15 的 API、TASK 16 的推送）会把服务实例化后复用，
    并注入配置（门槛、渲染模板）。用 class 留出扩展位，
    现在仍保持无状态。
    """

    def render(self, scores: Sequence[ValueScore]) -> list[dict[str, Any]]:
        """把候选整理成可序列化的字典列表（按 value_score 降序）。

        Args:
            scores: 候选评分列表。

        Returns:
            字典列表，每项含 game_id / side / line / odds / book /
            model_prob / market_prob / edge / ev / value_score /
            decision / reason。

        Raises:
            TypeError: 混入非 ValueScore 对象 —— 防止裸 dict 绕过门槛判定。
        """
        for score in scores:
            if not isinstance(score, ValueScore):
                raise TypeError(
                    f"expected ValueScore, got {type(score).__name__}; "
                    "raw dicts must go through score_candidate() first"
                )

        # 稳定排序：value_score 降序。相同分数保持输入顺序，
        # 这样同分候选的先后是可预期的（不会每次渲染都换顺序）。
        ordered = sorted(scores, key=lambda s: s.value_score, reverse=True)

        return [
            {
                "game_id": s.game_id,
                "side": s.side,
                "line": s.line,
                "odds": s.odds,
                "book": s.book,
                "model_prob": s.model_prob,
                "market_prob": s.market_prob,
                "edge": s.edge,
                "ev": s.ev,
                "value_score": s.value_score,
                "decision": s.decision,
                "reason": s.reason,
            }
            for s in ordered
        ]

    def bet_candidates(self, scores: Sequence[ValueScore]) -> list[ValueScore]:
        """只要「买」的候选（已排序）。

        推送层通常只推 bet —— 被否候选留档但不必推给用户。
        """
        rows = self.render(scores)
        bets = [s for s in scores if s.decision == "bet"]
        # 用 render 的排序结果重排，保证两个入口顺序一致
        order = {row["game_id"]: idx for idx, row in enumerate(rows)}
        return sorted(bets, key=lambda s: order.get(s.game_id, 0))


def render_recommendations(
    scores: Sequence[ValueScore],
    title: str = "NBA 大小分推荐",
) -> str:
    """把候选渲染成纯文本卡片。

    ## 硬约束：自包含

    输出**不含任何外链**（http/https）。推送内容一旦依赖点链接，
    就既无法在飞书/钉钉卡片里保证可读性，也无法离线复盘。

    Args:
        scores: 候选评分列表。
        title: 卡片标题。

    Returns:
        纯文本。
    """
    service = RecommendationService()
    rows = service.render(scores)

    if not rows:
        return f"{title}\n\n今日无满足门槛的盘口。"

    lines: list[str] = [title, ""]
    for idx, row in enumerate(rows, start=1):
        label = _DECISION_LABEL.get(row["decision"], row["decision"])
        side_cn = "大" if row["side"] == "over" else "小"
        lines.append(_SEPARATOR)
        lines.append(f"{idx}. {row['game_id']}")
        # 中英文 side 同时给出：中文给读者看，英文给下游（TASK 15 API /
        # TASK 16 推送 / 落库）保留原始字段，两边不会对不上。
        lines.append(
            f"   盘口：{side_cn}[{row['side']}] {row['line']} "
            f"@ {row['odds']:.3f}（{row['book']}）"
        )
        lines.append(
            f"   模型：{row['model_prob'] * 100:.1f}%　"
            f"市场（去水后）：{row['market_prob'] * 100:.1f}%"
        )
        lines.append(
            f"   优势：{row['edge'] * 100:+.1f}%　"
            f"EV：{row['ev'] * 100:+.1f}%　"
            f"价值分：{row['value_score']:.2f}"
        )
        lines.append(f"   结论：{label}")
        lines.append(f"   理由：{row['reason']}")

    return "\n".join(lines)
