"""AI 层共享类型。

## 为什么这里定义一个「本地最小类型」而不是直接用 `backend.recommend.ValueScore`

跨任务依赖问题：`backend/recommend/value_score.py`（TASK 12）定义了
真正的 `ValueScore`，但 AI 层和它**不属于同一个关注点**：

- `ValueScore` 关心的是推荐决策的完整语义（阈值、档位、落库字段）
- AI 层只关心「引用哪几个数字」

所以这里定义一个**结构兼容的最小子集** `ValueScoreLike`，
并让所有 AI 层函数以**鸭子类型**方式接收 value_score：
只读属性，不做 `isinstance` 检查。

这样一来：

1. AI 层**不硬依赖** TASK 12 —— 两条任务线可以并行开发、互不阻塞
2. TASK 12 的真 `ValueScore` 传进来**照样能用**（属性名对得上即可）
3. 如果 TASK 12 后续调整字段名，只需改 `types.py` 一处适配

## 字段对齐表

| 本地字段 | TASK 12 `ValueScore` 对应 | 语义 |
|---|---|---|
| `game_id` | `game_id` | 比赛 ID |
| `side` | `side` | "over" / "under" |
| `line` | `line` | 推荐的那条盘口线 |
| `odds` | `odds` | 十进制赔率 |
| `ev` | `ev` | 期望值 |
| `value_score` | `value_score` | 价值分（0-100） |
| `decision` | `decision` | "bet" / "pass" |

## 为什么不直接用 Protocol 做鸭子类型约束

`typing.Protocol` 需要 `typing_extensions`（3.9 上 `typing.Protocol`
要到 3.8 才有，实际可用，但运行时 `isinstance` 需要 `@runtime_checkable`
且要求非可选属性齐全）。而 `ValueScoreLike` 是**运行时可用的 dataclass**，
既能给测试构造实例，又能当 Protocol 的结构描述，故两者都保留：
类用于构造，函数签名用 `Any` 标注 + 运行时属性访问。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ValueScoreLike:
    """LLM 层只需要的字段子集 —— 避免与 `backend.recommend` 硬耦合。

    这是**结构兼容**而非**类型兼容**的替身：任何拥有同名属性的对象
    （包括 TASK 12 的真 `ValueScore`）都能传给 AI 层函数。
    """

    game_id: str
    side: str  # "over" | "under"
    line: float
    odds: float
    ev: float
    value_score: float
    decision: str  # "bet" | "pass"


__all__ = ["ValueScoreLike"]
