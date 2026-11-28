"""Analyst 测试 —— LLM 只做叙述，不做预测。

## 本项目的核心不变量

> **LLM 不产出数字。**

所有 EV、概率、得分预测都由代码算出来。LLM 的唯一职责是
把这些数字「翻译」成人话，解释为什么。

这不是风格偏好，是正确性要求：LLM 一旦开始预测数字，
就会出现「245 分」这种幻觉数字，而这类数字看起来完全合理。
Judge 能拦住它，但更好的做法是从源头不让它产生。

## 测试方式

测试**不真调 LLM** —— 通过注入一个假的 generate 函数，
验证「我们传给 LLM 的 prompt 约束」和「LLM 输出被如何处理」。
"""

from __future__ import annotations

import pytest

from backend.ai.analyst import Analyst
from backend.ai.types import ValueScoreLike


@pytest.fixture
def value_score() -> ValueScoreLike:
    """标准 value score。"""
    return ValueScoreLike(
        game_id="0022500123",
        side="over",
        line=221.5,
        odds=1.909,
        ev=0.043,
        value_score=68.2,
        decision="bet",
    )


@pytest.fixture
def features() -> dict:
    """标准特征字典。"""
    return {
        "consensus_line": 221.5,
        "market_p_over": 0.5235,
        "p10": 205.3,
        "p25": 213.8,
        "p50": 221.0,
        "p75": 228.4,
        "p90": 236.7,
        "implied_prob": 0.5412,
        "no_vig_over_prob": 0.5235,
        "n_books": 7,
        "line_delta": -1.5,
        "book": "pinnacle",
    }


def test_analyst_output_never_contains_numeric_forecasts(
    features: dict, value_score: ValueScoreLike
) -> None:
    """LLM 输出里不能出现「预计 XXX 分」这类预测断言。

    用注入的假 LLM 返回一段典型的幻觉文案：
    「预计本场总分会达到 245 分」。
    Judge 之后会拒它，但 Analyst 本身不该放这种句子出去 ——
    更好的做法是检测到后直接降级到模板文案。
    """

    def fake_generate(prompt: str) -> str:
        return "预计本场总分会达到 245 分，建议追大分。"

    analyst = Analyst(generate=fake_generate)
    text = analyst.generate_narrative(features=features, value_score=value_score)

    assert "245" not in text
    assert "预计" not in text


def test_analyst_uses_fallback_when_no_api_key(
    features: dict, value_score: ValueScoreLike
) -> None:
    """llm_api_key 缺失 -> 直接走模板降级，不抛异常。"""

    def fake_generate(prompt: str) -> str:
        raise AssertionError("没有 API Key 时不应该调用 LLM")

    analyst = Analyst(api_key=None, generate=fake_generate)
    text = analyst.generate_narrative(features=features, value_score=value_score)

    assert "结论" in text
    assert "盘口" in text


def test_analyst_falls_back_when_llm_raises(
    features: dict, value_score: ValueScoreLike
) -> None:
    """LLM 调用抛异常 -> 降级，不让异常冒到推送层。"""

    def fake_generate(prompt: str) -> str:
        raise RuntimeError("upstream 500")

    analyst = Analyst(api_key="sk-test", generate=fake_generate)
    text = analyst.generate_narrative(features=features, value_score=value_score)

    assert "结论" in text
    assert "221.5" in text


def test_analyst_prompt_forbids_new_numbers(
    features: dict, value_score: ValueScoreLike
) -> None:
    """prompt 必须明确禁止 LLM 引入任何新数字。"""
    captured: list[str] = []

    def fake_generate(prompt: str) -> str:
        captured.append(prompt)
        return "这是一段合规的叙述，只引用给定数据。"

    analyst = Analyst(api_key="sk-test", generate=fake_generate)
    analyst.generate_narrative(features=features, value_score=value_score)

    assert captured, "generate 未被调用"
    prompt = captured[0]
    assert "不得" in prompt
    assert "数字" in prompt
    # prompt 里必须带上真实数据，LLM 才能引用
    assert "221.5" in prompt


def test_analyst_returns_llm_narrative_when_valid(
    features: dict, value_score: ValueScoreLike
) -> None:
    """LLM 输出合规时，原样返回（Judge 会另行把关）。"""
    narrative = "共识线 221.5，市场定价合理，模型价值分 68.2 偏高。"

    analyst = Analyst(api_key="sk-test", generate=lambda prompt: narrative)
    text = analyst.generate_narrative(features=features, value_score=value_score)

    assert text == narrative


def test_analyst_accepts_structured_llm_client(
    features: dict, value_score: ValueScoreLike
) -> None:
    """generate 支持返回 (prompt) -> str 的可注入函数。"""
    calls: list[str] = []

    def fake_generate(prompt: str) -> str:
        calls.append(prompt)
        return "合规叙述。"

    analyst = Analyst(api_key="sk-test", generate=fake_generate)
    analyst.generate_narrative(features=features, value_score=value_score)

    assert len(calls) == 1
