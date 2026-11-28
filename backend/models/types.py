"""自定义 SQLAlchemy 类型。

## 为什么需要 UtcDateTime

**SQLite 的 `DateTime(timezone=True)` 不会保留时区信息。**

实测：存入 `datetime(2026,1,1,5,0,tzinfo=timezone.utc)`，读回来是
`datetime.datetime(2026, 1, 1, 5, 0)` —— `tzinfo is None`。

SQLite 底层只存字符串 `'2026-01-01 05:00:00'`（UTC 墙钟值是对的，
但时区标记丢了）。这会**静默破坏本项目的核心不变量**：

- `to_utc()` 对 naive datetime 直接抛 `ValueError`
- 就算绕过，naive 与 aware 混用正是前视偏差（look-ahead bias）最常见的来源
  —— 差 12 小时足以让回测结果完全失真

**解法**：`UtcDateTime` 用 TypeDecorator 强制语义：
- 写入时：naive 一律拒绝（视为编程错误）；aware 一律转 UTC
- 读取时：一律补上 `timezone.utc`

这样不变量由**类型层**保证，而不是靠每个调用点自觉。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime
from sqlalchemy.types import TypeDecorator


class UtcDateTime(TypeDecorator):
    """保证进出数据库的时间戳都是 aware UTC。"""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Optional[datetime], dialect):
        """写入前：naive 拒绝，aware 转 UTC。"""
        if value is None:
            return None
        if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
            raise ValueError(
                "naive datetime not allowed: 所有时间戳必须是 aware UTC。"
                f"Got {value!r}。用 utc_now() 或 parse_iso() 构造。"
            )
        return value.astimezone(timezone.utc)

    def process_result_value(self, value: Optional[datetime], dialect):
        """读取后：补上 UTC 时区。"""
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
