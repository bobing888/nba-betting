"""Analyst —— LLM 文案生成。

## 核心不变量

> **LLM 不产出数字。**

所有 EV、概率、得分预测都由代码算出来（分位回归 + 去水赔率），
LLM 的唯一职责是把这些数字翻译成人话。

这不是风格偏好，是正确性要求。LLM 一旦开始「预测」，
就会生成「预计总分会到 245 分」这种**幻觉数字** ——
它读起来完全合理，但源数据里根本没有 245。

## 三道防线

| 层 | 作用 | 失败时的行为 |
|---|---|---|
| Prompt | 明确禁止引入新数字 | — |
| 本模块的forecast 检测 | 识别「预计 X 分」类断言 | 降级到模板文案 |
| `Judge` | 逐个数字校验可追溯性 | 降级到模板文案 |

三道防线是**冗余**的：任一层生效即可拦住幻觉数字。
冗余在这里是优点 —— 单一防线总有漏网的时候。

## LLM 不可用时的降级

`llm_api_key` 缺失、调用超时、返回异常、输出含幻觉数字 ——
以上任何一种都**降级到 `fallback.render_template()`**，不抛异常。
推送链路不能因为上游抖动而断掉。
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional

from backend.ai.fallback import render_template
from backend.ai.judge import Judge
from backend.core.logging import get_logger

logger = get_logger(__name__)

# 数字预测断言的识别模式。
#
# 目的是抓「LLM 开始自己预测」这类越权行为。判定依据是
# **预测性动词 + 数字**的组合，而不是单纯的数字出现 ——
# 因为「共识线 221.5 分」是合法的引用，「预计总分会到 245 分」才是越权。
_FORECAST_PATTERNS = (
    # 预计 / 预估 / 预期 / 预测 + ... + 数字
    re.compile(r"(?:预计|预估|预期|预测|料将|看高到|冲到|能达到|可到)[^\d]{0,12}\d"),
    # 数字 + 分（当句子里同时有预测动词时才算）
    re.compile(r"\d+(?:\.\d+)?\s*分(?=[^\n]{0,20}(?:会|将|应该|大概率|有望))"),
)

# LLM 输出的 section 标题（去掉 markdown 标记后）
_MD_PREFIX_RE = re.compile(r"^[#*\s>\-]+", re.MULTILINE)


SYSTEM_PROMPT = """你是一名 NBA 大小分盘口分析助手。你只做「解读」，不做「预测」。

## 绝对规则

1. 你只能引用给定数据中的数字，**不得引入任何新数字**。
   包括但不限于：总分预测、概率预测、期望值、新的赔率、新的盘口线。
2. 你可以复述给定数据里的数字（如共识线、EV、价值分、分位数），
   也可以解释它们之间的关系。
3. 若某个数据字段缺失，就不要提它 —— 不要编一个数字填上去。
4. 只讨论 over / under 两侧，不要讨论让分、胜负、球员个人数据。

## 输出格式

用中文输出一段简短的分析，包含以下五部分（用【】标注）：

【结论】买还是不买，买哪一侧
【盘口】推荐的那条线和赔率，以及与市场共识的关系
【模型】模型给出的分位区间
【理由】3 条，依据给定数据
【风险】模型局限性与注意事项

## 示例风格

「共识线 221.5 分，模型 P50 落在区间内，市场定价基本充分。
价值分 68.2 处于可下注区间，主要来自隐含概率与市场去水概率的差。」

注意示例里**只出现输入数据中已有的数字**。照此办理。
"""


def _format_prompt(features: dict, value_score: Any) -> str:
    """把特征和价值评分渲染成 prompt 里的数据段。

    只写**已有的**数值；缺失字段直接不出现（而不是写 None），
    这样 prompt 里就没有「None」这种噪声，也避免 LLM 误读。
    """
    feats = dict(features or {})

    payload: dict[str, Any] = {}
    for key, value in feats.items():
        if value is None:
            continue
        if isinstance(value, float) and value != value:  # NaN
            continue
        payload[key] = value

    data_block = {
        "价值评分": {
            "side": getattr(value_score, "side", None),
            "line": getattr(value_score, "line", None),
            "odds": getattr(value_score, "odds", None),
            "ev": getattr(value_score, "ev", None),
            "value_score": getattr(value_score, "value_score", None),
            "decision": getattr(value_score, "decision", None),
        },
        "特征数据": payload,
    }

    return (
        "以下是本次推荐的完整数据（**唯一的数据来源**）：\n\n"
        "```json\n"
        + json.dumps(data_block, ensure_ascii=False, indent=2, default=str)
        + "\n```\n\n"
        "请基于以上数据撰写分析文案。\n\n"
        "## 绝对规则\n"
        "1. 你只能引用给定数据中的数字，**不得引入任何新数字**。\n"
        "   包括但不限于：总分预测、概率预测、期望值、新的赔率、新的盘口线。\n"
        "2. 可以复述给定数据里的数字，也可以解释它们之间的关系。\n"
        "3. 若某个数据字段缺失，就不要提它 —— 不要编一个数字填上去。\n"
        "4. 只讨论 over / under 两侧。\n"
    )


def _contains_forecast(text: str) -> bool:
    """文案里是否出现了「预测性数字断言」。

    这是 Judge 之外的**前置**防线：与其把带幻觉数字的文案送去做
    逐数校验（然后被拒），不如直接识别出「LLM 开始预测了」并降级。
    """
    for pattern in _FORECAST_PATTERNS:
        if pattern.search(text):
            return True
    return False


class Analyst:
    """LLM 只做剧本解读和理由生成，绝不产出数字。

    ## 用法

    ```python
    analyst = Analyst()  # 从 settings 读 llm_api_key
    narrative = analyst.generate_narrative(features=feats, value_score=vs)
    ```

    测试时注入 `generate` 替换真实 LLM 调用：

    ```python
    analyst = Analyst(api_key="sk-test", generate=lambda prompt: "文案")
    ```
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        generate: Optional[Callable[[str], str]] = None,
        temperature: float = 0.3,
    ) -> None:
        """初始化 Analyst。

        Args:
            api_key: LLM API Key。为 None 时**不读取全局配置**
                （测试隔离性）；构造时传 `None` 且未提供 `generate`
                时，会尝试从 settings 读取。
            model: 模型名。为 None 时从 settings 读。
            generate: 可注入的生成函数 `(prompt) -> str`。
                提供它时不使用真实 LLM（测试用）。
            temperature: 采样温度。低温度让 LLM 更倾向于照抄数据。
        """
        self._api_key = api_key
        self._model = model
        self._generate = generate
        self._temperature = temperature

        if self._api_key is None and self._generate is None:
            # 只有在「既没给 key 也没给注入函数」时才去读全局配置，
            # 避免测试被环境变量污染。
            from backend.core.config import get_settings

            try:
                self._api_key = get_settings().llm_api_key
            except Exception:  # pragma: no cover - 配置异常不应阻塞出单
                logger.warning("读取 llm_api_key 失败，走模板降级", exc_info=True)
                self._api_key = None

        if self._model is None:
            from backend.core.config import get_settings

            try:
                self._model = get_settings().llm_model
            except Exception:  # pragma: no cover
                self._model = "gpt-4o-mini"

    @property
    def is_available(self) -> bool:
        """是否有可用 LLM（key 存在，或注入了 generate）。"""
        return bool(self._api_key) or self._generate is not None

    def generate_narrative(self, features: dict, value_score: Any) -> str:
        """生成分析文案。

        Args:
            features: 特征字典。
            value_score: 价值评分对象（鸭子类型，见
                `backend.ai.types.ValueScoreLike`）。

        Returns:
            分析文案。LLM 不可用、调用失败、或输出被判定为
            含幻觉数字时，返回**模板降级文案**。
        """
        fallback_text = render_template(features=features, value_score=value_score)

        if not self.is_available:
            logger.info("LLM 不可用（无 api_key），使用模板降级文案")
            return fallback_text

        prompt = _format_prompt(features, value_score)

        try:
            narrative = self._call_llm(prompt)
        except Exception as exc:
            logger.warning("LLM 调用失败，使用模板降级文案：%s", exc)
            return fallback_text

        if not narrative or not narrative.strip():
            logger.warning("LLM 返回空内容，使用模板降级文案")
            return fallback_text

        # ── 防线 1：预测性断言检测 ──
        if _contains_forecast(narrative):
            logger.warning("LLM 输出含预测性数字断言，改用模板降级文案")
            return fallback_text

        # ── 防线 2：数字可追溯性 ──
        source_data = dict(features or {})
        source_data.update(
            {
                "game_id": getattr(value_score, "game_id", None),
                "side": getattr(value_score, "side", None),
                "line": getattr(value_score, "line", None),
                "odds": getattr(value_score, "odds", None),
                "ev": getattr(value_score, "ev", None),
                "value_score": getattr(value_score, "value_score", None),
                "decision": getattr(value_score, "decision", None),
            }
        )
        verdict = Judge(source_data=source_data).check(narrative)
        if not verdict.ok:
            logger.warning(
                "LLM 输出未通过数字校验，改用模板降级文案：%s",
                "；".join(verdict.reasons),
            )
            return fallback_text

        return narrative.strip()

    def _call_llm(self, prompt: str) -> str:
        """调用 LLM 生成文案。

        优先用注入的 `generate`；否则走 OpenAI 客户端。
        """
        if self._generate is not None:
            return self._generate(prompt)

        from openai import OpenAI

        client = OpenAI(api_key=self._api_key)
        response = client.chat.completions.create(
            model=self._model or "gpt-4o-mini",
            temperature=self._temperature,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        )
        content = response.choices[0].message.content
        return content or ""


__all__ = ["Analyst", "SYSTEM_PROMPT"]
