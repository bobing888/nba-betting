"""跨任务接口契约测试 —— AI 层与 recommend 层（TASK 12）的对接。

## 为什么要有这个测试

TASK 12（`backend/recommend/value_score.py`）和 TASK 14（`backend/ai/`）
是**并行开发**的两条任务线。TASK 14 用「鸭子类型」接收 value_score，
不 import TASK 12 的类 —— 好处是两条线不互相阻塞。

但鸭子类型有个风险：**没有编译期检查**。如果 TASK 12 最终把字段名
改成 `expected_value` 而不是 `ev`，AI 层不会报错，只会在运行时
悄悄拿到 `None`，然后输出一堆「暂无」。

这个测试文件就是那道护栏：它用一个**字段名与 TASK 12 一致、但类名不同**
的替身来模拟 TASK 12，断言 AI 层四个模块都能正常消费它。

## 什么时候删

TASK 12 落地后，把这个测试里的替身换成真 `ValueScore`，
或者直接删除本文件并在 `backend/ai/types.py` 里改成硬 import。
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.ai.analyst import Analyst
from backend.ai.fallback import render_template
from backend.ai.graph import generate_narrative
from backend.ai.judge import Judge


@dataclass(frozen=True)
class FakeTask12ValueScore:
    """模拟 TASK 12 的 `ValueScore`。

    字段名与 AI 层期望的一致（`game_id` / `side` / `line` / `odds` /
    `ev` / `value_score` / `decision`），并**额外带几个 TASK 12 可能
    有的字段** —— 用来验证 AI 层不会因为多出来的字段而出错。
    """

    game_id: str
    side: str
    line: float
    odds: float
    ev: float
    value_score: float
    decision: str
    confidence: float = 0.8
    tier: str = "A"


FEATURES = {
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


def test_fallback_accepts_foreign_value_score_type() -> None:
    """fallback 能消费 TASK 12 风格的 value_score（不要求 isinstance）。"""
    vs = FakeTask12ValueScore(
        game_id="0022500123",
        side="over",
        line=221.5,
        odds=1.909,
        ev=0.043,
        value_score=68.2,
        decision="bet",
    )

    text = render_template(features=FEATURES, value_score=vs)

    assert "221.50" in text
    assert "over" in text


def test_analyst_accepts_foreign_value_score_type() -> None:
    """analyst 能消费 TASK 12 风格的 value_score。"""
    vs = FakeTask12ValueScore(
        game_id="0022500123",
        side="over",
        line=221.5,
        odds=1.909,
        ev=0.043,
        value_score=68.2,
        decision="bet",
    )

    analyst = Analyst(
        api_key="sk-test",
        generate=lambda prompt: "共识线 221.5 分，价值分 68.2 偏高。",
    )
    text = analyst.generate_narrative(features=FEATURES, value_score=vs)

    assert "221.5" in text
    assert "68.2" in text


def test_graph_accepts_foreign_value_score_type() -> None:
    """graph 能消费 TASK 12 风格的 value_score。

    用一个会抛异常的 generate 触发降级路径 —— 验证图在
    LLM 不可用时仍能正确输出模板文案。
    """

    def boom(prompt: str) -> str:
        raise RuntimeError("LLM 不可用")

    vs = FakeTask12ValueScore(
        game_id="0022500123",
        side="under",
        line=218.0,
        odds=1.87,
        ev=0.021,
        value_score=55.5,
        decision="pass",
    )

    analyst = Analyst(api_key="sk-test", generate=boom)
    text = generate_narrative(
        features=FEATURES, value_score=vs, analyst=analyst
    )

    assert "under" in text
    assert "218" in text


def test_judge_traces_foreign_value_score_fields() -> None:
    """judge 的源数据可以由 TASK 12 风格的字段拼出来。"""
    vs = FakeTask12ValueScore(
        game_id="0022500123",
        side="over",
        line=221.5,
        odds=1.909,
        ev=0.043,
        value_score=68.2,
        decision="bet",
    )

    source = dict(FEATURES)
    source.update(
        {
            "game_id": vs.game_id,
            "side": vs.side,
            "line": vs.line,
            "odds": vs.odds,
            "ev": vs.ev,
            "value_score": vs.value_score,
            "decision": vs.decision,
        }
    )

    text = render_template(features=FEATURES, value_score=vs)
    verdict = Judge(source_data=source).check(text)

    assert verdict.ok is True, f"降级文案未通过 Judge：{verdict.reasons}"


def test_analyst_prompt_includes_value_score_fields() -> None:
    """prompt 必须带上 value_score 的关键字段，否则 LLM 无从引用。"""
    vs = FakeTask12ValueScore(
        game_id="0022500123",
        side="over",
        line=221.5,
        odds=1.909,
        ev=0.043,
        value_score=68.2,
        decision="bet",
    )

    captured: list[str] = []
    analyst = Analyst(
        api_key="sk-test",
        generate=lambda prompt: (captured.append(prompt), "合规叙述。")[1],
    )
    analyst.generate_narrative(features=FEATURES, value_score=vs)

    assert captured
    prompt = captured[0]
    assert "221.5" in prompt
    assert "0.043" in prompt
    assert "68.2" in prompt
