"""UTC 时间工具 —— 本项目时间的唯一真源。

## 不变量

1. **所有存库的时间戳必须是 aware UTC。** naive datetime 一律拒绝。
   理由：naive 与 aware 混用是前视偏差（look-ahead bias）最常见的来源 ——
   采集器给的 `2026-10-20T19:00:00` 到底是指 UTC 还是 ET，猜错就是 12 小时的偏差。

2. **比赛日期用 ET（美东）**。NBA 官方 API 的 `gameDate` 是 ET，
   而 theoddsgap 的 `commence_time` 是 UTC。两者混用会导致「同一天的比赛」
   被分到不同日期，破坏按日聚合。

3. **夏令时要正确处理**。ET 冬季 UTC-5、夏季 UTC-4。
   固定偏移会把 6-11 月的比赛日期算错一天。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Optional

# 美国东部时间与 UTC 的偏移。用 zoneinfo 需要 tzdata（本机有），
# 但用固定偏移会踩夏令时的坑，所以这里用 zoneinfo。
try:
    from zoneinfo import ZoneInfo

    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - 兜底：无 tzdata 时用固定 UTC-5
    ET = timezone(timedelta(hours=-5), "EST")


def utc_now() -> datetime:
    """当前 UTC 时间（aware）。"""
    return datetime.now(timezone.utc)


def to_utc(dt: datetime) -> datetime:
    """把任意 aware datetime 转成 UTC。naive datetime 直接拒绝。

    Raises:
        ValueError: dt 无时区信息。
    """
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValueError(
            "naive datetime not allowed: all timestamps must be timezone-aware. "
            f"Got {dt!r}. Use utc_now() or parse_iso() instead."
        )
    return dt.astimezone(timezone.utc)


def parse_iso(value: str) -> datetime:
    """解析 ISO8601 字符串为 aware UTC。

    源数据的时间戳有三种形态，都在这里归一：
    - `2026-09-28T15:00:24Z`  -> UTC
    - `2026-10-20T19:00:00+08:00` -> 转 UTC
    - `2026-10-20T19:00:00`  -> 无时区后缀，**按 UTC 处理**（源数据语义如此）

    Raises:
        ValueError: 字符串无法解析。
    """
    if value is None:
        raise ValueError("cannot parse None as datetime")
    text = value.strip()
    if not text:
        raise ValueError("cannot parse empty string as datetime")

    # Python 3.9 的 fromisoformat 不认 'Z' 后缀，手动替换
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"

    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"cannot parse datetime from {value!r}") from exc

    if parsed.tzinfo is None:
        # 源数据语义：裸时间戳即 UTC
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def game_date_et(dt: datetime) -> date:
    """把 UTC 时间戳转成美东（ET）当天的日期。

    NBA 官方按 ET 记录比赛日期。用 UTC 算会让「晚上 7 点 ET 开的球」
    在东部以外时区算成第二天。

    夏令时通过 zoneinfo 自动处理。
    """
    aware = to_utc(dt)
    return aware.astimezone(ET).date()


def et_date_to_utc_start(day: date) -> datetime:
    """ET 日期 -> 当天 00:00 ET 对应的 UTC 时间。

    用于按 ET 日期过滤数据库。
    """
    return datetime(day.year, day.month, day.day, tzinfo=ET).astimezone(timezone.utc)


def optional_parse_iso(value: Optional[str]) -> Optional[datetime]:
    """parse_iso 的可选版本：空值/None 返回 None。"""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    return parse_iso(text)
