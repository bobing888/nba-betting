"""推荐卡片渲染 —— 纯文本，无 IO。

## 卡片必须自包含（决策 3）

卡片里**不能有 http/https 外链**。原因：
用户在飞书/钉钉里是「一眼扫过」的阅读场景，点链接跳转回来
是额外的认知负担，而且落地页未必能复现当时那刻的盘口快照。

所以卡片要把「为什么值得买」讲完：盘口、模型分位、去水概率、
优势、EV、结论、理由、风险、CLV。

## 为什么用纯文本而不是 markdown / 卡片 JSON

两家 IM 的富文本卡片（飞书 interactive、钉钉 actionCard）
协议不通用，同一份内容要写两遍。纯文本两边都能直接渲染，
一份实现打天下，格式统一。

## 纯函数

渲染器不碰网络、不读配置、不读数据库 —— 输入相同则输出相同。
这样卡片文案可以随便重跑对比，也便于单测。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from backend.notify.base import get_field

# 分隔线 —— 用 U+2500 盒线，比 ASCII 横杠在 IM 里更好看
SEPARATOR = "────────────"

# 允许的方向。不变量：只做 over/under 大小分。
VALID_SIDES = ("over", "under")

# 方向 -> 中文
SIDE_CN = {"over": "大", "under": "小"}

# 结论文案
DECISION_CN = {
    "bet": "✅ 值得买",
    "pass": "⏸ 观望",
}


def _fmt_pct(value: Any, digits: int = 1) -> str:
    """小数 -> 百分比字符串。

    输入 `0.512` -> `"51.2%"`。非数字/None -> `"-"`。
    """
    if value is None:
        return "-"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "-"
    return f"{number * 100:.{digits}f}%"


def _fmt_signed_pct(value: Any, digits: int = 1) -> str:
    """带符号的百分比。

    优势要显式带 `+`/`-`，否则 `-3.8%` 和 `3.8%` 视觉上分不清方向。
    """
    if value is None:
        return "-"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "-"
    return f"{number * 100:+.{digits}f}%"


def _fmt_odds(value: Any) -> str:
    """赔率格式化。

    美式赔率整数显示（`-110`），小数保留一位（`-107.5`）。
    """
    if value is None:
        return "-"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return str(int(number))
    return f"{number:.1f}"


def _fmt_num(value: Any, digits: int = 1) -> str:
    """数字格式化（线、分位数等）。"""
    if value is None:
        return "-"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number == int(number):
        return str(int(number))
    return f"{number:.{digits}f}"


def _fmt_percentiles(reco: Any) -> str:
    """模型分位行：`P10 208 / P50 221 / P90 234`。"""
    p10 = _fmt_num(get_field(reco, "p10"))
    p50 = _fmt_num(get_field(reco, "p50"))
    p90 = _fmt_num(get_field(reco, "p90"))
    return f"P10 {p10} / P50 {p50} / P90 {p90}"


def _fmt_reasons(reco: Any) -> list[str]:
    """理由行列表。

    主理由 `reason` 一定在；`extra_reasons` 是补充。
    叙事 `narrative` 放在最后 —— 它是 LLM 生成的，权重最低。
    """
    lines: list[str] = []
    reason = str(get_field(reco, "reason", "") or "").strip()
    if reason:
        lines.append(reason)

    extra = get_field(reco, "extra_reasons", ()) or ()
    if isinstance(extra, str):
        extra = [extra]
    for item in extra:
        text = str(item).strip()
        if text:
            lines.append(text)

    narrative = str(get_field(reco, "narrative", "") or "").strip()
    if narrative:
        lines.append(narrative)

    return lines


def _validate_side(side: str) -> str:
    """校验方向。

    Raises:
        ValueError: 方向不是 over/under。
            这条路径被静默渲染成「大/小」会让用户误判盘口方向，
            比直接报错危险得多。
    """
    if side not in VALID_SIDES:
        raise ValueError(
            f"invalid side {side!r}: only over/under are supported "
            f"(got {VALID_SIDES})"
        )
    return side


def render_recommendation(reco: Any, index: int) -> str:
    """渲染单条推荐为多行文本。

    Args:
        reco: 任何具备 `RecommendationLike` 字段属性的对象。
        index: 从 1 开始的序号。

    Returns:
        卡片正文片段（多行）。
    """
    side = _validate_side(str(get_field(reco, "side", "")))
    side_cn = SIDE_CN[side]

    away = str(get_field(reco, "away_team", "?"))
    home = str(get_field(reco, "home_team", "?"))
    line = _fmt_num(get_field(reco, "line"))
    odds = _fmt_odds(get_field(reco, "odds"))
    book = str(get_field(reco, "book", "") or "-")

    edge = _fmt_signed_pct(get_field(reco, "edge"))
    ev = _fmt_signed_pct(get_field(reco, "ev"))
    decision = str(get_field(reco, "decision", "") or "")
    decision_cn = DECISION_CN.get(decision, decision or "-")

    risk = str(get_field(reco, "risk", "") or "").strip()
    clv = str(get_field(reco, "clv", "") or "").strip()

    lines = [
        f"{index}. {away} @ {home}",
        # side 同时给中英文：用户看「大/小」，机器/日志看 over/under。
        # 只给中文会让 CLI 落盘的 txt 里查不到 'over'，下游对不上。
        f"   盘口：{side_cn}[{side}] {line} @ {odds} ({book})",
        f"   模型：{_fmt_percentiles(reco)}",
        f"   市场（去水后）：P({side_cn}) {_fmt_pct(get_field(reco, 'no_vig_prob'))}",
        f"   优势：{edge}   EV：{ev}   结论：{decision_cn}",
    ]

    reasons = _fmt_reasons(reco)
    if reasons:
        lines.append("   理由：")
        for item in reasons:
            lines.append(f"     · {item}")

    lines.append(f"   风险：{risk or '（未标注）'}")
    lines.append(f"   CLV：{clv or '（未标注）'}")

    return "\n".join(lines)


def render_card(recommendations: Sequence[Any], generated_at: datetime) -> str:
    """渲染完整卡片。

    Args:
        recommendations: 推荐条目序列（任何具备 `RecommendationLike`
            字段属性的对象都行 —— 不做 isinstance 检查）。
        generated_at: 生成时间，**aware UTC**。

    Returns:
        自包含纯文本卡片（不含 http/https 外链）。

    Raises:
        ValueError: 某条推荐的 side 不是 over/under。
    """
    stamp = generated_at.strftime("%Y-%m-%d %H:%M UTC")

    header = f"🏀 NBA 大小分推荐 · {generated_at.strftime('%Y-%m-%d')}\n生成时间：{stamp}"

    items = list(recommendations or [])
    if not items:
        # 空清单要给明确文案。空白卡片会让用户以为推送坏了。
        return f"{header}\n\n{SEPARATOR}\n今日无满足门槛的盘口"

    body = "\n\n".join(
        f"{SEPARATOR}\n{render_recommendation(reco, i)}"
        for i, reco in enumerate(items, start=1)
    )
    return f"{header}\n\n{body}"
