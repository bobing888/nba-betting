"""Judge 测试 —— 数字校验是本项目防止 LLM 编造数字的最后一道防线。

## 为什么需要 Judge

LLM 是概率模型。它**会**编数字 —— 而且编得很像真的（"总分会到 245 分"
这种话读起来完全合理）。一旦这类数字进了推送文案，用户会当成模型结论
去下注，后果是实打实的资金损失。

所以本项目的设计原则是：**所有数字由代码算，LLM 只负责叙述**。
Judge 的职责就是验证 LLM 复述的数字是否真的来自源数据。

## 测试策略

每个用例都用**具体的、看起来很合理的**假数字 —— 因为 Judge 的价值
恰恰体现在「看起来合理的错误」上。245 分、218.5 线、120% 概率
都是模型真的会犯的错，不是随手编的边界值。
"""

from __future__ import annotations

import pytest

from backend.ai.judge import Judge

# ── 源数据 ────────────────────────────────────────────────
#
# 真实推荐场景的源数据形状（由 recommend 层提供）：
# 共识线 221.5、EV 0.043、价值分 68.2……
SOURCE_DATA = {
    "game_id": "0022500123",
    "side": "over",
    "line": 221.5,
    "odds": 1.909,
    "ev": 0.043,
    "value_score": 68.2,
    "decision": "bet",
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
}


@pytest.fixture
def judge() -> Judge:
    """用标准源数据构造的 Judge。"""
    return Judge(source_data=SOURCE_DATA)


# ── 数字不在源数据里 → 拒绝 ────────────────────────────────


def test_judge_rejects_number_not_in_source_data(judge: Judge) -> None:
    """LLM 编造了源数据里没有的分数 -> 拒绝。

    「总分会到 245 分」里的 245 在源数据任何位置都找不到
    （源数据最高的是 p90 = 236.7）。这是最典型的 LLM 越权：
    自己脑补一个「合理」的总分。
    """
    narrative = (
        "本场节奏偏快，市场共识线 221.5 分，总分会到 245 分，"
        "看好大分。"
    )

    verdict = judge.check(narrative)

    assert verdict.ok is False
    assert "245" in " ".join(verdict.reasons)


def test_judge_accepts_number_present_in_source_data(judge: Judge) -> None:
    """源数据里有的数字 -> 通过。

    221.5（共识线）和 68.2（价值分）都在源数据里，
    所以这段叙述应该被接受。
    """
    narrative = (
        "共识线 221.5 分，价值分 68.2，处于可接受区间。"
    )

    verdict = judge.check(narrative)

    assert verdict.ok is True
    assert verdict.reasons == ()


def test_judge_accepts_integer_number_present_in_source_data(judge: Judge) -> None:
    """整数形式也要能匹配。

    源数据里 n_books = 7（int），LLM 写「7 家博彩公司」应通过。
    """
    verdict = judge.check("共有 7 家博彩公司挂盘。")

    assert verdict.ok is True


def test_judge_rejects_probability_out_of_range(judge: Judge) -> None:
    """概率超出 [0, 1] -> 拒绝。

    「概率 120%」既是编造的数字（120 不在源数据里），
    也是越界的概率 —— 两种失败都成立，判定必须拒绝。
    """
    narrative = "模型给出 over 概率 120%，远超市场预期。"

    verdict = judge.check(narrative)

    assert verdict.ok is False
    assert verdict.reasons


def test_judge_rejects_probability_over_one_in_decimal_form(judge: Judge) -> None:
    """概率用小数写且 > 1 -> 拒绝。

    「概率 1.2」写成小数形式，同样越界。
    """
    verdict = judge.check("隐含概率 1.2 的情况下仍然看多。")

    assert verdict.ok is False
    assert verdict.reasons


def test_judge_accepts_probability_in_range(judge: Judge) -> None:
    """合法概率（0-100% 且能在源数据里找到）-> 通过。

    源数据 market_p_over = 0.5235，写成百分比是 52.35%。
    """
    verdict = judge.check("市场 over 概率 52.35%，模型略高。")

    assert verdict.ok is True


def test_judge_detects_line_mismatch(judge: Judge) -> None:
    """LLM 说的线和源数据不一致 -> 拒绝。

    LLM 说 218.5，源数据共识线是 221.5。218.5 不在源数据里，
    说明 LLM 引用了一个错误（很可能是幻觉）的盘口线。
    """
    narrative = "盘口开到 218.5，市场已经充分定价。"

    verdict = judge.check(narrative)

    assert verdict.ok is False
    assert "218.5" in " ".join(verdict.reasons)


def test_judge_returns_reasons_list(judge: Judge) -> None:
    """拒绝时 reasons 非空且可读。"""
    verdict = judge.check("总分会到 245 分。")

    assert verdict.ok is False
    assert len(verdict.reasons) >= 1
    # 每条 reason 必须是能直接展示给用户的字符串
    for reason in verdict.reasons:
        assert isinstance(reason, str)
        assert reason.strip()
        assert "245" in reason


def test_judge_returns_multiple_reasons_for_multiple_bad_numbers(judge: Judge) -> None:
    """多个编造数字 -> 每个都报出来。"""
    narrative = "总分会到 245 分，盘口 218.5，概率 120%。"

    verdict = judge.check(narrative)

    assert verdict.ok is False
    joined = " ".join(verdict.reasons)
    assert "245" in joined
    assert "218.5" in joined


def test_judge_handles_empty_narrative(judge: Judge) -> None:
    """空文案没有数字，不该被拒（但也没有内容）。"""
    verdict = judge.check("")

    assert verdict.ok is True


def test_judge_ignores_non_numeric_text(judge: Judge) -> None:
    """纯文字叙述（无数字）-> 通过。"""
    verdict = judge.check("这是一场节奏偏快、攻防效率都不错的比赛。")

    assert verdict.ok is True


def test_judge_matches_number_in_nested_source_data() -> None:
    """源数据里的嵌套结构也要被扁平化后匹配。

    真实源数据会带嵌套 dict（分位数、赔率明细等），
    Judge 必须能翻到里面的数字。
    """
    judge = Judge(
        source_data={
            "game_id": "abc",
            "market": {"consensus_line": 221.5, "n_books": 7},
            "model": {"p50": 221.0},
        }
    )

    verdict = judge.check("共识线 221.5，7 家机构报价。")

    assert verdict.ok is True


def test_judge_matches_negative_number_in_source_data() -> None:
    """负数也要能匹配（line_delta 可能是负的）。"""
    judge = Judge(source_data={"line_delta": -1.5})

    verdict = judge.check("盘口较初盘下调 1.5 分。")

    assert verdict.ok is True


def test_judge_rejects_empty_source_data_with_numbers() -> None:
    """源数据为空但文案里有数字 -> 拒绝。

    没有源数据就等于没有可追溯基准，任何数字都不可信。
    """
    judge = Judge(source_data={})

    verdict = judge.check("总分会到 245 分。")

    assert verdict.ok is False
    assert verdict.reasons
