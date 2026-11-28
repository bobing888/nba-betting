"""Judge —— 数字校验器。

## 为什么必须有这一层

LLM 是概率模型，它**会编数字**，而且编得很像真的：

```
「共识线 221.5 分，预计总分会到 245 分」
```

这句话读起来完全合理，但 `245` 在源数据里根本不存在。
一旦这类数字进了推送文案，用户会当成模型结论去下注 ——
后果是实打实的资金损失。

所以本项目的架构是：**所有数字由代码算，LLM 只负责叙述**，
Judge 负责验证 LLM 复述的数字是否真的来自源数据。

## 校验规则

1. **可追溯性**：文案里的每个数字都必须在 `source_data` 的扁平化值集合里
   （允许百分比 ↔ 小数的等价匹配，如 `52.35%` ↔ `0.5235`；
   允许符号省略，如源数据 `-1.5` 匹配文案「下调 1.5 分」）
2. **概率范围**：概率语境下的数字必须在合法区间内
   （百分比 ≤ 100，小数 ≤ 1）
3. **默认保守**：没有任何白名单豁免 —— 与其漏过一个编造的数字，
   不如误伤一个罕见但真实的表述。

## 什么**不是**数字

判定「哪些字符序列是数字」时必须扣掉三类结构噪声，
否则会把**标签**当成**数据**来校验（这是最容易误伤的地方）：

| 噪声 | 例子 | 为什么不是数字 |
|---|---|---|
| 分位标签 | `P10` / `P25` / `P90` | 是区间结构标记，不是数值 |
| 区间连接号 | `205.30-236.70` | 中间的 `-` 是「到」，不是负号 |
| 章节编号 | `1)` `2)` `3)` | 列表序号，不是数据 |

扣掉这些之后，Judge 检查的才是**真正携带数据含义的数字**。

## 为什么不做「语义级」校验

有人会问：能不能判断「245 分」是不是一个合理的总分预测？
不能，也不该。Judge 的职责**不是**判断数字合不合理，
而是判断数字**有没有出处**。合理性判断是模型（分位回归）的活，
把两件事混在一起会让两边都不可靠。
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from backend.core.logging import get_logger

logger = get_logger(__name__)

# 数字 token：可选负号 + 整数或小数
#
# 负号要求前面不是数字或小数点 —— 否则「205.30-236.70」里的
# 连字符会被读成 236.70 的负号。真正的负数（行首或空格后）仍然匹配。
_NUMBER_RE = re.compile(r"(?<![\d.])-?\d+(?:\.\d+)?")

# 分位标签（P10 / P90 / p25 ...）—— 结构标记，不是数据
_QUANTILE_LABEL_RE = re.compile(r"\b[Pp]\s?\d{1,3}\b")

# 列表序号（`1)` `2.` `3）`）—— 不是数据
#
# 关键约束：序号后面**不能紧跟数字**，否则「概率 1.2」里的
# 「1.」会被误判成列表序号，把小数吃掉。
_LIST_INDEX_RE = re.compile(r"(?m)(?:^|[\s;；、])(\d{1,2})\s*[\)\.、）](?!\d)")

# 概率语境关键词（用于范围校验）
_PROBABILITY_KEYWORDS = (
    "概率",
    "机率",
    "胜率",
    "置信",
    "prob",
    "probability",
    "confidence",
)

# 数字与概率关键词之间允许的分隔字符（不含字母/数字）
_CONNECTOR_RE = re.compile(r"^[\s，,。、：:（(【\[「\-—%]*")

# 数字与关键词之间的最大「距离」（字符数）
_MAX_PROBABILITY_DISTANCE = 8

# 数值比较容差：源数据里的浮点可能是 0.5234999999999999
_EPSILON = 1e-9


@dataclass(frozen=True)
class JudgeVerdict:
    """校验结论。

    Attributes:
        ok: 是否通过。False 时 `reasons` 一定非空。
        reasons: 拒绝原因列表（人类可读，可直接展示给用户）。
    """

    ok: bool
    reasons: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        """`if verdict:` 走的是「通过」语义。"""
        return self.ok


def _flatten_numbers(value: Any, out: list[float]) -> None:
    """递归地把 source_data 里的所有数值收集到 `out`。

    只收集**真正的数字**（int / float），布尔值不算
    （`True` 是 1，会造成莫名其妙的误匹配）。
    """
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        if math.isfinite(float(value)):
            out.append(float(value))
        return
    if isinstance(value, dict):
        for item in value.values():
            _flatten_numbers(item, out)
        return
    if isinstance(value, (list, tuple, set, frozenset)):
        for item in value:
            _flatten_numbers(item, out)
        return
    # 其他类型（str / None / 对象）不参与数值匹配


def _numbers_match(candidate: float, allowed: Iterable[float]) -> bool:
    """候选数字是否能在允许集合里找到（带容差）。

    符号**可省略** —— 中文叙述里「下调 1.5 分」表达的是 `|−1.5|`，
    源数据里存的是 `-1.5`。这是表述差异，不是数据不一致。
    """
    for value in allowed:
        if abs(value - candidate) <= _EPSILON:
            return True
        if abs(abs(value) - abs(candidate)) <= _EPSILON:
            return True
    return False


def _strip_structural_noise(text: str) -> str:
    """扣掉结构噪声（分位标签 / 列表序号），保留字符位置。

    用**等长空白**替换而不是删除，这样 match 的位置仍然对得上原文，
    概率语境的上下文查找才不会错位。
    """
    cleaned = _QUANTILE_LABEL_RE.sub(lambda m: " " * len(m.group()), text)
    cleaned = _LIST_INDEX_RE.sub(
        lambda m: m.group().replace(m.group(1), " " * len(m.group(1))),
        cleaned,
    )
    return cleaned


def _find_probability_context(text: str, match: re.Match) -> bool:
    """判断这个数字是否处在「概率语境」中。

    判定方式：数字**紧邻**概率关键词（中间只允许标点/空白/百分号）。

    - 「概率 120%」-> 数字**前**有「概率」-> 是
    - 「120% 的概率」-> 数字**后**有「概率」-> 是
    - 「模型隐含概率 54.12%」-> 是

    为什么要求「紧邻」：如果只按「附近有概率二字」判断，
    一句里的所有数字都会被误判成概率，整段文案的校验就废了。
    """
    before = text[: match.start()]
    after = text[match.end() :]

    # 数字前面：关键词必须在 8 个字符内，且紧邻部分不能含数字/字母
    tail = before[-_MAX_PROBABILITY_DISTANCE:]
    for keyword in _PROBABILITY_KEYWORDS:
        idx = tail.lower().rfind(keyword)
        if idx < 0:
            continue
        gap = tail[idx + len(keyword) :]
        if _CONNECTOR_RE.match(gap) and not any(ch.isalnum() for ch in gap):
            return True

    # 数字后面
    head = after[:_MAX_PROBABILITY_DISTANCE]
    if head and _CONNECTOR_RE.match(head):
        for keyword in _PROBABILITY_KEYWORDS:
            if keyword in head.lower():
                return True

    return False


def _is_percentage(text: str, match: re.Match) -> bool:
    """数字后面紧跟 `%` 或 `％` 则视为百分比。"""
    rest = text[match.end() :]
    return rest[:1] in ("%", "％")


class Judge:
    """校验 LLM 生成的文案：所有数字必须能在 source_data 里找到。

    ## 用法

    ```python
    judge = Judge(source_data={
        "consensus_line": 221.5,
        "market_p_over": 0.5235,
        ...
    })
    verdict = judge.check(narrative)
    if not verdict.ok:
        for reason in verdict.reasons:
            logger.warning(reason)
    ```
    """

    def __init__(self, source_data: dict) -> None:
        """初始化 Judge。

        Args:
            source_data: 文案数字的唯一出处。可以是嵌套 dict，
                内部数值会被递归扁平化。
        """
        self._source_data = dict(source_data or {})
        numbers: list[float] = []
        _flatten_numbers(self._source_data, numbers)
        # 去重，保留原顺序便于调试
        seen: set[float] = set()
        self._allowed: list[float] = []
        for value in numbers:
            if value not in seen:
                seen.add(value)
                self._allowed.append(value)

    @property
    def allowed_numbers(self) -> tuple[float, ...]:
        """源数据里所有可追溯的数值。"""
        return tuple(self._allowed)

    def check(self, narrative: str) -> JudgeVerdict:
        """校验一段文案。

        Args:
            narrative: LLM 生成的文案。

        Returns:
            JudgeVerdict。`ok=False` 时 `reasons` 非空。
        """
        if not narrative or not narrative.strip():
            return JudgeVerdict(ok=True, reasons=())

        # 先扣掉结构噪声，位置保持不变
        text = _strip_structural_noise(narrative)

        reasons: list[str] = []
        seen_numbers: set[str] = set()

        for match in _NUMBER_RE.finditer(text):
            raw = match.group()
            # 同一个数字重复出现时只报一次（避免 reasons 里刷屏）
            if raw in seen_numbers:
                continue
            seen_numbers.add(raw)

            value = float(raw)
            is_pct = _is_percentage(text, match)
            in_prob_ctx = _find_probability_context(text, match)

            # ── 规则 1：概率范围 ──
            if in_prob_ctx:
                if is_pct and value > 100.0:
                    reasons.append(f"概率 {raw}% 超出合法区间（0-100%）")
                    continue
                if not is_pct and value > 1.0:
                    reasons.append(f"概率 {raw} 超出合法区间（0-1 的小数）")
                    continue

            # ── 规则 2：可追溯性 ──
            if self._is_traceable(value, is_pct):
                continue

            reasons.append(self._untraceable_reason(raw, value, is_pct))

        if reasons:
            logger.warning("Judge 拒绝文案：%s", "；".join(reasons))
            return JudgeVerdict(ok=False, reasons=tuple(reasons))

        return JudgeVerdict(ok=True, reasons=())

    def _is_traceable(self, value: float, is_pct: bool) -> bool:
        """这个数字能否追溯到源数据。

        匹配方式：
        1. 原值直接命中（`221.5` 命中源数据里的 `221.5`）
        2. 百分比 ↔ 小数互换（`52.35%` 命中 `0.5235`；
           反过来 `0.5235` 也应能匹配源数据里的 `52.35`）
        3. 符号可省略（源数据 `-1.5` 匹配文案「下调 1.5 分」）
        """
        if _numbers_match(value, self._allowed):
            return True

        if is_pct:
            # 52.35% -> 0.5235
            if _numbers_match(value / 100.0, self._allowed):
                return True
        else:
            # 0.5235 -> 52.35
            if _numbers_match(value * 100.0, self._allowed):
                return True

        return False

    def _untraceable_reason(self, raw: str, value: float, is_pct: bool) -> str:
        """生成「无法追溯」的原因文案。"""
        if is_pct:
            candidates = (value / 100.0, value)
        else:
            candidates = (value, value * 100.0)

        shown = "、".join(f"{c:g}" for c in candidates)
        return f"文案中的数字 {raw} 在源数据中不存在（已尝试匹配 {shown}）"


__all__ = ["Judge", "JudgeVerdict"]
