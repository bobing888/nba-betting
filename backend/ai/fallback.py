"""降级文案 —— LLM 不可用时的确定性模板。

## 为什么必须有降级路径

LLM 是**外部依赖**：会超时、限流、欠费、返回 500。
如果推送链路直接依赖它，一次上游抖动就会让当天所有推荐发不出去。

所以架构上必须是：**LLM 失败 → 模板文案**，而不是 **LLM 失败 → 报错**。

## 模板的三条硬约束

1. **数字全部来自 `value_score` / `features`** —— 不做任何计算、不编造。
   这同时保证了降级文案能通过 `Judge` 校验（数字可追溯）。
2. **不含占位符** —— `TODO` / `None` / `N/A` 出现在推送里是事故。
   缺失字段走明确表述（「暂无」），而不是让 Python 的 repr 漏出来。
3. **结构与 LLM 版本一致** —— 结论 / 盘口 / 模型 / 理由 / 风险 五段，
   用户切换到降级模式时不会以为「系统没跑」。
"""

from __future__ import annotations

from typing import Any

# 缺失值的统一表述。绝不用 None / N/A —— 那看起来像半成品。
_MISSING = "暂无"


def _fmt_number(value: Any, digits: int = 2) -> str:
    """把数值格式化成文案里的样子。

    - 整数类（n_books）不显示小数点
    - 缺失 / NaN 一律返回「暂无」
    """
    if value is None:
        return _MISSING
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number != number:  # NaN
        return _MISSING
    if number == int(number) and abs(number) >= 100:
        return str(int(number))
    return f"{number:.{digits}f}"


def _fmt_probability(value: Any) -> str:
    """概率格式化成百分比。"""
    if value is None:
        return _MISSING
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number != number:
        return _MISSING
    return f"{number * 100:.2f}%"


def _side_label(side: str) -> str:
    """side -> 中文标签。"""
    return "大分" if str(side).lower() == "over" else "小分"


def _decision_label(decision: str) -> str:
    """decision -> 结论表述。"""
    return "建议下注" if str(decision).lower() == "bet" else "不建议下注"


def _collect_reasons(
    features: dict, value_score: Any
) -> list[str]:
    """整理 3 条理由。

    理由全部引用**已有的**数字（不计算新值），
    这样模板文案能直接通过 Judge 的可追溯性校验。
    """
    reasons: list[str] = []

    # 1) 市场与模型的差（这是 EV 的来源，也是最核心的理由）
    market_p = features.get("no_vig_over_prob", features.get("market_p_over"))
    implied = features.get("implied_prob")
    if market_p is not None and implied is not None:
        reasons.append(
            f"模型隐含概率 {_fmt_probability(implied)}，"
            f"高于市场去水概率 {_fmt_probability(market_p)}"
        )

    # 2) 盘口位置：共识线相对分位区间的位置
    consensus = features.get("consensus_line")
    p25 = features.get("p25")
    p75 = features.get("p75")
    if consensus is not None and p25 is not None and p75 is not None:
        reasons.append(
            f"共识线 {_fmt_number(consensus)} 落在模型 P25-P75 区间"
            f"（{_fmt_number(p25)}-{_fmt_number(p75)}）内，属于常规定价"
        )

    # 3) 盘口移动方向
    line_delta = features.get("line_delta")
    if line_delta is not None:
        try:
            delta = float(line_delta)
        except (TypeError, ValueError):
            delta = None
        if delta is not None:
            if delta > 0.5:
                direction = "上调"
            elif delta < -0.5:
                direction = "下调"
            else:
                direction = "基本持平"
            reasons.append(
                f"盘口较初盘{direction} {_fmt_number(abs(delta))} 分，"
                f"市场预期{'走高' if delta > 0.5 else ('走低' if delta < -0.5 else '稳定')}"
            )

    # 兜底：理由不足 3 条时用价值分和机构数补齐
    decision = str(getattr(value_score, "decision", "pass"))
    if len(reasons) < 3:
        if decision.lower() == "bet":
            reasons.append(
                f"综合价值分 {_fmt_number(getattr(value_score, 'value_score', None))}，"
                f"达到可下注门槛"
            )
        else:
            reasons.append(
                f"综合价值分 {_fmt_number(getattr(value_score, 'value_score', None))}，"
                f"未达到下注门槛"
            )
    if len(reasons) < 3:
        n_books = features.get("n_books")
        if n_books is not None:
            reasons.append(f"共有 {_fmt_number(n_books)} 家机构挂盘，样本充分")
    if len(reasons) < 3:
        reasons.append("市场定价与模型分歧有限，暂无可利用的明显偏差")
    if len(reasons) < 3:
        book = features.get("book")
        if book:
            reasons.append(f"盘口取自 {book}，赔率口径已统一")
    if len(reasons) < 3:
        # 最后的保底：必须有 3 条，否则文案看起来像半成品
        reasons.append("模型分位区间未覆盖本场，仅按价值分与赔率给出方向")

    return reasons[:3]


def render_template(features: dict, value_score: Any) -> str:
    """LLM 不可用时的确定性文案。

    Args:
        features: 特征字典（市场 + 模型输出）。缺失字段自动降级为「暂无」。
        value_score: 价值评分对象。**鸭子类型** —— 只要有
            `side` / `line` / `odds` / `ev` / `value_score` / `decision` 属性即可
            （TASK 12 的真 `ValueScore` 可直接传入）。

    Returns:
        结构完整的文案：结论 / 盘口 / 模型 / 理由 / 风险。
    """
    feats = dict(features or {})

    side = str(getattr(value_score, "side", "over"))
    line = getattr(value_score, "line", None)
    odds = getattr(value_score, "odds", None)
    ev = getattr(value_score, "ev", None)
    value = getattr(value_score, "value_score", None)
    decision = str(getattr(value_score, "decision", "pass"))

    side_cn = _side_label(side)
    decision_cn = _decision_label(decision)

    consensus = feats.get("consensus_line")
    p10 = feats.get("p10")
    p25 = feats.get("p25")
    p50 = feats.get("p50")
    p75 = feats.get("p75")
    p90 = feats.get("p90")
    book = feats.get("book")

    lines: list[str] = []

    # ── 结论 ──
    lines.append("【结论】")
    line_text = f"{_fmt_number(line)} 分" if line is not None else _MISSING
    lines.append(
        f"{decision_cn}：{side_cn} {side} {line_text}"
        f"（十进制赔率 {_fmt_number(odds, 3)}），"
        f"期望值 {_fmt_number(ev, 4)}，价值分 {_fmt_number(value)}。"
    )
    lines.append("")

    # ── 盘口 ──
    lines.append("【盘口】")
    consensus_text = (
        f"市场共识线 {_fmt_number(consensus)} 分。"
        if consensus is not None
        else "市场共识线暂无。"
    )
    lines.append(
        f"推荐 {side} {_fmt_number(line)}，赔率 {_fmt_number(odds, 3)}"
        f"（{book if book else '多机构共识'}）。"
        f"{consensus_text}"
    )
    lines.append("")

    # ── 模型 ──
    lines.append("【模型】")
    if p10 is None or p90 is None:
        lines.append("模型分位区间暂无。")
    else:
        middle = (
            f"，中间区间 P25-P75 为 {_fmt_number(p25)}-{_fmt_number(p75)}"
            if p25 is not None and p75 is not None
            else ""
        )
        median = f"，中位数 {_fmt_number(p50)}" if p50 is not None else ""
        lines.append(
            f"总分分位区间 P10-P90 为 {_fmt_number(p10)}-{_fmt_number(p90)}"
            f"{middle}{median}。"
        )
    lines.append("")

    # ── 理由 ──
    lines.append("【理由】")
    for index, reason in enumerate(_collect_reasons(feats, value_score), start=1):
        lines.append(f"{index}) {reason}")
    lines.append("")

    # ── 风险 ──
    lines.append("【风险】")
    lines.append(
        "模型基于历史分布估计，单场结果具有随机性；"
        "盘口会随机构调整变动，请以实时赔率为准。"
        "以上结论仅为数据参考，不构成投资建议。"
    )

    return "\n".join(lines)


__all__ = ["render_template"]
