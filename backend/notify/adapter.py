"""适配层 —— 把 API 层的 `RecommendationOut` 桥接成推送层的字段契约。

## 为什么需要这个

并行开发导致两个模块对「一条推荐长什么样」的理解出现了偏差：

| 字段 | `backend.api.RecommendationOut`（TASK 15） | `backend.notify.RecommendationLike`（TASK 16） |
|---|---|---|
| 对阵 | `game_pair`（单个字符串 `"客队 @ 主队"`） | `away_team` + `home_team`（两个字段） |
| 赔率 | `odds` = **十进制**（`1.91`） | `odds` = **美式**（`-110`） |
| 去水概率 | 无 | `no_vig_prob` |
| 风险 / CLV / 叙事 | 无 | `risk` / `clv` / `narrative` |

渲染器是 TASK 16 独立写的，它的测试用的是自造 dataclass（美式赔率 + 两个队名字段），
所以**不能**直接改渲染器去迁就 API 层 —— 那会破坏 TASK 16 的既有测试语义。

正确做法是**在边界上做转换**：渲染器保持「只懂自己的契约」，
由本模块把 `RecommendationOut` 翻译成渲染器认识的形状。

## 赔率口径为什么必须转

内部 `Recommendation.odds` 存的是**十进制**（`1.909`），
而博彩公司和用户看的是**美式**（`-110`）。卡片直接显示十进制会变成
`@ 1.9` —— 用户看不懂，也不符合博彩场景的表达习惯。

转换用项目已有的 `backend/features/market.py::decimal_to_american`，
不重复实现口径（AGENTS.md 规则 3：不允许同一概念两套实现）。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Optional

from backend.features.market import decimal_to_american
from backend.notify.base import get_field


def split_game_pair(game_pair: str) -> tuple[str, str]:
    """把 `"客队 @ 主队"` 拆成 `(away_team, home_team)`。

    Args:
        game_pair: 对阵字符串，如 `"Pistons @ Celtics"`。

    Returns:
        `(away_team, home_team)`；无法拆分时返回 `("", "")`。
    """
    if not game_pair or "@" not in game_pair:
        return "", ""
    away, _, home = game_pair.partition("@")
    return away.strip(), home.strip()


def to_american_odds(odds: Any) -> Optional[float]:
    """十进制赔率 -> 美式赔率。

    ## 怎么区分两种口径

    这是个真实的坑：**不能**用 `abs(value) > 1.0` 判断「是不是美式」，
    因为十进制赔率（如 `1.91`）也满足这个条件 —— 那样会把十进制
    原样透传，卡片就会显示 `@ 1.9`（用户看不懂）。

    区分规则（两者取值范围不重叠）：

    | 口径 | 取值范围 |
    |---|---|
    | 十进制 | `(1.0, 100)` —— 恒大于 1，实际远小于 100 |
    | 美式 | `<= -100` 或 `>= +100`（整数，|值| 通常 >= 100） |

    所以：`value > 1.0` 且 `value < 100` -> 十进制，要转；
    否则原样返回（已经是美式，或本就不是这两种口径，交给上层处理）。

    Args:
        odds: 赔率数值，或 None。

    Returns:
        美式赔率；无法转换时返回 None。
    """
    if odds is None:
        return None
    try:
        value = float(odds)
    except (TypeError, ValueError):
        return None

    # 已经是美式（-110 / +130）：不动
    if value <= -100.0 or value >= 100.0:
        return value

    # 十进制：转成美式
    if value > 1.0:
        try:
            return decimal_to_american(value)
        except (ValueError, ZeroDivisionError):
            return None

    return value


def adapt_recommendation(reco: Any) -> Any:
    """把任意推荐对象适配成渲染器认识的形状。

    兼容两种输入：
    1. API 层的 `RecommendationOut` —— 有 `game_pair` / 十进制 `odds`
    2. 推送层自己的对象 —— 有 `away_team` / `home_team` / 美式 `odds`

    不做 isinstance 检查，全靠属性存在性判断（与渲染器的鸭子类型风格一致）。

    Args:
        reco: 原始推荐对象。

    Returns:
        一个适配后的对象，渲染器可以直接消费。
    """
    game_pair = get_field(reco, "game_pair", "")
    if game_pair:
        away, home = split_game_pair(str(game_pair))
    else:
        away = str(get_field(reco, "away_team", ""))
        home = str(get_field(reco, "home_team", ""))

    return _Adapted(
        away_team=away,
        home_team=home,
        side=str(get_field(reco, "side", "")),
        line=get_field(reco, "line"),
        odds=to_american_odds(get_field(reco, "odds")),
        book=str(get_field(reco, "book", "") or ""),
        p10=get_field(reco, "p10"),
        p50=get_field(reco, "p50"),
        p90=get_field(reco, "p90"),
        no_vig_prob=get_field(reco, "no_vig_prob"),
        edge=get_field(reco, "edge"),
        ev=get_field(reco, "ev"),
        decision=str(get_field(reco, "decision", "") or ""),
        reason=str(get_field(reco, "reason", "") or ""),
        risk=str(get_field(reco, "risk", "") or ""),
        clv=str(get_field(reco, "clv", "") or ""),
        narrative=str(get_field(reco, "narrative", "") or ""),
        extra_reasons=get_field(reco, "extra_reasons", ()) or (),
    )


class _Adapted:
    """适配后的推荐对象（属性访问，与渲染器契约一致）。"""

    __slots__ = (
        "away_team",
        "home_team",
        "side",
        "line",
        "odds",
        "book",
        "p10",
        "p50",
        "p90",
        "no_vig_prob",
        "edge",
        "ev",
        "decision",
        "reason",
        "risk",
        "clv",
        "narrative",
        "extra_reasons",
    )

    def __init__(self, **kwargs: Any) -> None:
        for name in self.__slots__:
            setattr(self, name, kwargs.get(name))

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return (
            f"_Adapted({self.away_team} @ {self.home_team}, "
            f"{self.side} {self.line} @ {self.odds})"
        )


def adapt_recommendations(recommendations: Sequence[Any]) -> list[Any]:
    """批量适配（保持顺序）。

    Args:
        recommendations: 原始推荐序列。

    Returns:
        适配后的列表。
    """
    return [adapt_recommendation(reco) for reco in recommendations or []]


def render_card_for(
    recommendations: Sequence[Any],
    generated_at: datetime,
) -> str:
    """适配 + 渲染，一步到位。

    这是给外部调用方（CLI / API）的**推荐入口**：
    传 API 层的对象进来，出来就是能直接推送的卡片。

    Args:
        recommendations: 推荐序列（任意形状）。
        generated_at: 生成时间，aware UTC。

    Returns:
        自包含纯文本卡片。
    """
    from backend.notify.renderer import render_card

    return render_card(adapt_recommendations(recommendations), generated_at)
