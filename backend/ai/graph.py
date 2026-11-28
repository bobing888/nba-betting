"""LangGraph 编排 —— 把「生成 -> 校验 -> 降级」串成一条有向流程。

## 为什么用 LangGraph 而不是直接写函数

流程有**分支**（校验通过 / 不通过 -> 走不同出口），
而且未来会插入新节点（重试、格式化、多语言）。
LangGraph 把这些表达成显式的图，状态可观测、节点可单测，
比一串 if/else 更容易扩展。

## 流程

```
        ┌───────────┐
   ┌───▶│  analyst  │  生成文案（LLM 不可用时内部已降级）
   │    └─────┬─────┘
   │          │ narrative
   │    ┌─────▼─────┐
   │    │   judge   │  数字校验
   │    └─────┬─────┘
   │          │ verdict
   │          ▼
   │    ┌───────────┐
   │    │  fallback │  仅在 verdict 不通过时执行
   │    └─────┬─────┘
   │          │
   ▼          ▼
   ┌────────────────┐
   │  final 节点    │  输出最终文案
   └────────────────┘
```

## 为什么 final 节点不做校验

`fallback` 本身保证数字全部可追溯（见 `fallback.py` 的约束说明），
而 `analyst` 的成功路径已经过了 `judge`。再校验一次是冗余开销，
且会让「LLM 生成的合规文案」和「模板文案」走出不同的判定口径。

## 状态设计

用 `TypedDict` 而非 pydantic：状态只是节点之间传数据的容器，
不需要运行时校验（输入在进入图之前已经由 recommend 层校验过）。
"""

from __future__ import annotations

from typing import Any, Optional, TypedDict

from backend.ai.analyst import Analyst
from backend.ai.fallback import render_template
from backend.ai.judge import Judge, JudgeVerdict
from backend.core.logging import get_logger

logger = get_logger(__name__)


class GraphState(TypedDict, total=False):
    """图内流转的状态。

    Attributes:
        features: 特征字典。
        value_score: 价值评分对象（鸭子类型）。
        narrative: 当前文案。
        verdict: 数字校验结论。
        used_fallback: 是否走了降级路径。
    """

    features: dict
    value_score: Any
    narrative: str
    verdict: JudgeVerdict
    used_fallback: bool


def _source_data(features: dict, value_score: Any) -> dict:
    """构造 judge 用的源数据（特征 + 价值评分字段）。"""
    data = dict(features or {})
    data.update(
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
    return data


def build_graph(analyst: Optional[Analyst] = None) -> Any:
    """构建并编译 LangGraph。

    Args:
        analyst: 文案生成器。为 None 时用默认 Analyst
            （无 API Key 时自动走模板降级）。

    Returns:
        编译后的 LangGraph 对象，可 `.invoke(state)`。
    """
    from langgraph.graph import END, StateGraph

    analyst = analyst or Analyst()

    def node_analyst(state: GraphState) -> GraphState:
        """生成文案。"""
        features = state.get("features", {})
        value_score = state.get("value_score")
        narrative = analyst.generate_narrative(
            features=features, value_score=value_score
        )
        return {"narrative": narrative}

    def node_judge(state: GraphState) -> GraphState:
        """数字校验。"""
        features = state.get("features", {})
        value_score = state.get("value_score")
        verdict = Judge(source_data=_source_data(features, value_score)).check(
            state.get("narrative", "")
        )
        return {"verdict": verdict}

    def node_fallback(state: GraphState) -> GraphState:
        """降级文案（只在校验不通过时进入）。"""
        features = state.get("features", {})
        value_score = state.get("value_score")
        narrative = render_template(features=features, value_score=value_score)
        return {"narrative": narrative, "used_fallback": True}

    def node_final(state: GraphState) -> GraphState:
        """出口节点：只做日志，不改数据。"""
        verdict = state.get("verdict")
        used_fallback = state.get("used_fallback", False)
        if used_fallback or (verdict is not None and not verdict.ok):
            logger.info("AI 文案走降级路径（LLM 不可用或未通过数字校验）")
        return {}

    builder = StateGraph(GraphState)
    builder.add_node("analyst", node_analyst)
    builder.add_node("judge", node_judge)
    builder.add_node("fallback", node_fallback)
    builder.add_node("final", node_final)

    builder.set_entry_point("analyst")
    builder.add_edge("analyst", "judge")
    # 校验通过 -> 直接到 final；不通过 -> 先补模板文案再 final
    builder.add_conditional_edges(
        "judge",
        lambda state: (
            "fallback"
            if state.get("verdict") is not None and not state["verdict"].ok
            else "final"
        ),
        {"fallback": "fallback", "final": "final"},
    )
    builder.add_edge("fallback", "final")
    builder.add_edge("final", END)

    return builder.compile()


def generate_narrative(
    features: dict,
    value_score: Any,
    analyst: Optional[Analyst] = None,
) -> str:
    """走完整流程拿一段文案（便捷入口）。

    Args:
        features: 特征字典。
        value_score: 价值评分对象（鸭子类型）。
        analyst: 可注入的 Analyst（测试用）。

    Returns:
        最终文案。
    """
    graph = build_graph(analyst=analyst)
    state = graph.invoke(
        {"features": dict(features or {}), "value_score": value_score}
    )
    return state.get("narrative", "")


__all__ = ["GraphState", "build_graph", "generate_narrative"]
