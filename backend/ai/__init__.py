"""AI 层 —— LLM 文案生成与校验。

## 分层

```
graph.py     编排：analyst -> judge -> （必要时）fallback
analyst.py   生成文案（LLM 只叙述，不预测）
judge.py     数字校验（可追溯性 + 概率范围）
fallback.py  降级文案（LLM 不可用时的确定性模板）
types.py     共享类型（ValueScoreLike —— 与 recommend 层解耦）
```

## 核心不变量

> **LLM 不产出数字。**

所有 EV、概率、得分预测由代码计算。LLM 只负责把数字翻译成文字。
`Judge` 是防线：文案里每个数字都必须能在源数据里找到。
"""

from __future__ import annotations

from backend.ai.analyst import Analyst
from backend.ai.fallback import render_template
from backend.ai.judge import Judge, JudgeVerdict
from backend.ai.types import ValueScoreLike

__all__ = [
    "Analyst",
    "Judge",
    "JudgeVerdict",
    "ValueScoreLike",
    "render_template",
]
