"""fallback 测试 —— LLM 不可用时的确定性降级文案。

## 为什么降级文案必须「看起来完整」

推送是给用户做下注决策看的。如果 LLM 挂了就推一句「服务异常」，
用户拿不到任何信息；更糟的是用户可能以为系统没跑。

所以降级文案必须**结构完整、数字真实、语气一致** ——
和 LLM 版本用同一套数据源，只是表达更模板化。

## 为什么不能有占位符

「TODO」「None」「N/A」出现在推送里是事故：
- 「None 分」→ 用户不知道是数据缺失还是模型没跑
- 看起来像半成品，会让用户对整条推送失去信任

所以模板里任何字段缺失都要走**明确的降级表述**（如「暂无」），
而不是让 Python 的 repr 漏出来。
"""

from __future__ import annotations

import pytest

from backend.ai.fallback import render_template
from backend.ai.types import ValueScoreLike


@pytest.fixture
def value_score() -> ValueScoreLike:
    """标准 value score（over 侧，建议买）。"""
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


def test_fallback_template_contains_required_sections(
    features: dict, value_score: ValueScoreLike
) -> None:
    """模板文案必须含「结论 / 盘口 / 模型 / 风险」四段。"""
    text = render_template(features=features, value_score=value_score)

    for section in ("结论", "盘口", "模型", "风险"):
        assert section in text, f"模板缺少「{section}」段落"


def test_fallback_template_contains_key_numbers(
    features: dict, value_score: ValueScoreLike
) -> None:
    """模板必须写出真实的盘口数字（线和赔率）。

    降级文案的数字全部来自 value_score / features，
    绝不能凭空捏造 —— 否则 Judge 也会把它拒掉。
    """
    text = render_template(features=features, value_score=value_score)

    assert "221.5" in text
    assert "over" in text


def test_fallback_does_not_contain_placeholder_text(
    features: dict, value_score: ValueScoreLike
) -> None:
    """模板不含占位符。"""
    text = render_template(features=features, value_score=value_score)

    for placeholder in ("TODO", "FIXME", "N/A", "None", "{}", "xxx"):
        assert placeholder not in text, f"模板含占位符：{placeholder}"


def test_fallback_handles_missing_optional_features(value_score: ValueScoreLike) -> None:
    """可选特征缺失时不能崩，也不能漏出 None。"""
    text = render_template(features={}, value_score=value_score)

    assert "结论" in text
    assert "None" not in text
    assert "TODO" not in text


def test_fallback_pass_decision_says_do_not_bet(value_score: ValueScoreLike) -> None:
    """decision=pass 时结论必须明确说「不建议下注」。"""
    from dataclasses import replace

    pass_score = replace(value_score, decision="pass")

    text = render_template(features={}, value_score=pass_score)

    assert "不建议" in text


def test_fallback_under_side_is_labelled_correctly(value_score: ValueScoreLike) -> None:
    """under 侧要显示成 under，不能写死 over。"""
    from dataclasses import replace

    under_score = replace(value_score, side="under")

    text = render_template(features={}, value_score=under_score)

    assert "under" in text
    assert "over" not in text


def test_fallback_contains_three_reasons(features: dict, value_score: ValueScoreLike) -> None:
    """理由段至少列 3 条 —— 用户需要看到判断依据。"""
    text = render_template(features=features, value_score=value_score)

    assert "理由" in text
    # 编号理由 1) 2) 3)
    for marker in ("1)", "2)", "3)"):
        assert marker in text, f"理由段缺少第 {marker} 条"


def test_fallback_contains_three_reasons_with_empty_features(
    value_score: ValueScoreLike,
) -> None:
    """特征全缺时理由也要凑满 3 条。

    理由不足会让文案显得像半成品 —— 用户会怀疑系统是不是没跑完。
    """
    text = render_template(features={}, value_score=value_score)

    for marker in ("1)", "2)", "3)"):
        assert marker in text, f"理由段缺少第 {marker} 条"


def test_fallback_numbers_are_traceable_to_source(
    features: dict, value_score: ValueScoreLike
) -> None:
    """模板里的每个数字都必须在源数据里 —— 即模板能过 Judge。

    这是降级文案的硬约束：模板自己生成的数字如果 Judge 拒了，
    那这套校验就没意义了。
    """
    from backend.ai.judge import Judge

    source = dict(features)
    source.update(
        {
            "game_id": value_score.game_id,
            "side": value_score.side,
            "line": value_score.line,
            "odds": value_score.odds,
            "ev": value_score.ev,
            "value_score": value_score.value_score,
            "decision": value_score.decision,
        }
    )

    text = render_template(features=features, value_score=value_score)

    verdict = Judge(source_data=source).check(text)

    assert verdict.ok is True, f"模板文案未通过 Judge：{verdict.reasons}"
