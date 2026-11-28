"""推送层的基础协议。

## 两个 Protocol 的分工

| Protocol | 作用 | 谁实现 |
|---|---|---|
| `Notifier` | 推送后端的契约（谁能发消息） | FeishuNotifier / DingTalkNotifier |
| `RecommendationLike` | 渲染器需要的推荐字段子集 | `backend.api` 的 `RecommendationOut`（TASK 15） |

## 为什么用 Protocol 而不是 ABC

`RecommendationOut` 由 API 层定义，推送层要读它的字段。
如果推送层 `import` API 层，就形成 `notify -> api` 的反向依赖：
API 层改字段名 → 推送层 ImportError / AttributeError → 整条流水线炸。

改用 `Protocol`（结构化子类型）后：
- 推送层只声明「我要这些字段」，不 import 任何具体类
- API 层传真对象进来能工作，测试传轻量 dataclass 也能工作
- 运行时用属性访问取字段，**不做 isinstance 检查**

## 字段契约（供 `backend.api.RecommendationOut` 对齐）

| 字段 | 类型 | 必填 | 含义 |
|---|---|---|---|
| `away_team` | `str` | 是 | 客队名 |
| `home_team` | `str` | 是 | 主队名 |
| `side` | `str` | 是 | `"over"` / `"under"`（不变量：只做大小分） |
| `line` | `float` | 是 | 总分盘口线，如 `218.5` |
| `odds` | `float` | 是 | **美式**赔率，如 `-110.0` |
| `book` | `str` | 是 | 博彩公司名，如 `"DraftKings"` |
| `p10` | `Optional[float]` | 否 | 模型总分 P10 分位 |
| `p50` | `Optional[float]` | 否 | 模型总分 P50（中位数） |
| `p90` | `Optional[float]` | 否 | 模型总分 P90 分位 |
| `no_vig_prob` | `Optional[float]` | 否 | 去水后该侧概率，**小数**（`0.512`） |
| `edge` | `float` | 是 | 优势（小数，`0.038` = 3.8%） |
| `ev` | `float` | 是 | 期望值（小数，`0.062` = 6.2%） |
| `decision` | `str` | 是 | `"bet"` / `"pass"` |
| `reason` | `str` | 是 | 主理由（必填文案） |
| `risk` | `str` | 否 | 风险提示（可为空串） |
| `clv` | `str` | 否 | CLV 说明（可为空串） |
| `narrative` | `str` | 否 | LLM 叙述（可为空串） |
| `extra_reasons` | `Sequence[str]` | 否 | 补充理由列表（可为空） |

`no_vig_prob` / `edge` / `ev` 用**小数**而非百分数：
内部一律小数，展示时才乘 100 —— 与 `backend/features/market.py`
的去水口径保持一致。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Optional, Protocol, runtime_checkable


@runtime_checkable
class Notifier(Protocol):
    """推送后端协议。

    实现方约定：**失败不抛异常，返回 False**。
    推送是下游「锦上添花」的环节，出单成功才是主目标，
    不该因为 IM 挂了就把整条流水线带崩。
    """

    def send(self, card: str) -> bool:
        """把卡片文本推出去。

        Args:
            card: 已渲染好的纯文本卡片。

        Returns:
            True = 推送成功；False = 未配置或推送失败。
        """
        ...  # pragma: no cover - 协议声明


class RecommendationLike(Protocol):
    """渲染器需要的推荐字段子集。

    运行时不做 isinstance 检查 —— 任何「有这些属性」的对象都能传进来。
    """

    # ── 对阵 ──
    away_team: str
    home_team: str

    # ── 盘口 ──
    side: str
    line: float
    odds: float
    book: str

    # ── 模型分位（可缺省） ──
    p10: Optional[float]
    p50: Optional[float]
    p90: Optional[float]

    # ── 市场（可缺省） ──
    no_vig_prob: Optional[float]

    # ── 评估 ──
    edge: float
    ev: float
    decision: str

    # ── 文案 ──
    reason: str
    risk: str
    clv: str
    narrative: str
    extra_reasons: Sequence[str]


def get_field(obj: Any, name: str, default: Any = None) -> Any:
    """安全取属性。

    为什么需要这个：渲染器面对的是**外部传入**的对象，
    字段可能缺失（老数据 / 不同版本的 API 响应）。
    直接 `obj.foo` 会 AttributeError 让整张卡片渲染失败，
    而缺一个次要字段不该导致「今天没有推荐可看」。
    """
    value = getattr(obj, name, default)
    return default if value is None else value
