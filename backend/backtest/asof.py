"""前视偏差守卫 —— 本项目的第一道防线。

## 为什么这是「地基」而不是「工具」

回测里最容易犯、也最致命的错误是**用到当时还不可得的数据**：

- 用了比赛结束后的 boxscore 去预测该场比赛
- 用了收盘线去预测「收盘前」该下注的时刻
- 训练集里混进了验证集时间段的数据

这类错误让回测结果**虚高**，而且**不会报错** —— 数字看起来很漂亮，
代码也能跑，等你上线才发现模型是假的。

## 两条防线

1. `as_of_filter(rows, as_of)` —— 只保留 `available_at <= as_of` 的行。
   **每条特征行必须带 `available_at` 时间戳** —— 这是防前视偏差的地基。
   没有时间戳的字段在物理上无法判断它何时可得。

2. `assert_no_future_leakage(train_max_ts, valid_min_ts)` ——
   训练集最大时间戳必须**严格小于**验证集最小时间戳，否则 `LookAheadError`。

   注意是「严格小于」而非「小于等于」：同一时刻的数据同时出现在
   训练集和验证集，本质上就是泄漏。

## 时间口径

所有时间戳必须是 **aware UTC**。naive datetime 一律拒绝
（`backend.core.timeutil.to_utc` 是唯一入口）。
猜错时区（ET vs UTC 差 4-5 小时）是前视偏差最常见的来源。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol

from backend.core.timeutil import to_utc


class LookAheadError(AssertionError):
    """检测到前视偏差（训练集包含验证集时间段的数据）。

    继承 `AssertionError` 是为了让「这是断言失败，不是运行时故障」
    在测试和监控里一眼可辨。
    """


class HasAvailableAt(Protocol):
    """带 `available_at` 时间戳的行。

    用 Protocol 而不是具体 dataclass，是为了让调用方可以传自己的行类型
    （数据库 ORM 行、字典包装的样本、训练样本……）而不用做无谓的转换。
    """

    @property
    def available_at(self) -> datetime:  # pragma: no cover - 协议声明
        ...


def _available_at(row: Any) -> datetime:
    """取出行的时间戳并做 aware 校验。

    支持 `row.available_at` 属性或 `row["available_at"]` 字典键。

    Raises:
        ValueError: 行没有 `available_at`，或它是 naive datetime。
    """
    if isinstance(row, dict):
        if "available_at" not in row:
            raise ValueError(
                "row is missing 'available_at': every feature row must carry the "
                "timestamp at which it became knowable. Without it, look-ahead "
                "bias cannot be ruled out."
            )
        value = row["available_at"]
    else:
        if not hasattr(row, "available_at"):
            raise ValueError(
                f"row {type(row).__name__} is missing 'available_at': every feature "
                "row must carry the timestamp at which it became knowable."
            )
        value = row.available_at

    if not isinstance(value, datetime):
        raise ValueError(
            f"'available_at' must be a datetime, got {type(value).__name__}: {value!r}"
        )
    # naive datetime 一律拒绝
    return to_utc(value)


def as_of_filter(
    rows: Sequence[HasAvailableAt],
    as_of: datetime,
) -> list[Any]:
    """只保留 `available_at <= as_of` 的行。

    ## 边界是**闭区间**（`<=`）

    某行恰好在 `as_of` 这一刻变得可知 —— 它**是**可用的。
    用 `<` 会白白丢掉截止时刻才发布的数据（比如收盘那一刻的赔率），
    在按日聚合的场景下会整场漏掉比赛。

    ## Args:
        rows: 带 `available_at` 的行序列。
        as_of: 截止时刻，必须是 aware datetime。

    Returns:
        过滤后的行（保持原顺序）。

    Raises:
        ValueError: `as_of` 或某行的 `available_at` 是 naive datetime，
            或行缺少 `available_at`。
    """
    cutoff = to_utc(as_of)
    return [row for row in rows if _available_at(row) <= cutoff]


def assert_no_future_leakage(
    train_max_ts: datetime,
    valid_min_ts: datetime,
) -> None:
    """断言训练集没有泄漏到验证集时间段。

    ## 不变量

    ```
    train_max_ts < valid_min_ts
    ```

    **严格小于**。相等也不放过 —— 同一时刻的数据同时出现在
    训练集和验证集，模型可能「见过」验证样本。

    Args:
        train_max_ts: 训练集里最大的时间戳。
        valid_min_ts: 验证集里最小的时间戳。

    Raises:
        LookAheadError: 训练集包含验证集时间段（或更晚）的数据。
        ValueError: 任一时间戳是 naive datetime。
    """
    train_max = to_utc(train_max_ts)
    valid_min = to_utc(valid_min_ts)

    if train_max >= valid_min:
        raise LookAheadError(
            "look-ahead leakage detected: training data reaches into the "
            f"validation window (train_max={train_max.isoformat()}, "
            f"valid_min={valid_min.isoformat()}). "
            "train_max_ts must be strictly less than valid_min_ts."
        )


def max_timestamp(rows: Sequence[HasAvailableAt]) -> datetime:
    """取一组行的最大 `available_at`。

    空序列抛错 —— 空训练集是错误状态，不是「最大时间戳 = 负无穷」。
    """
    if not rows:
        raise ValueError("cannot compute max timestamp of empty rows")
    return max(_available_at(row) for row in rows)


def min_timestamp(rows: Sequence[HasAvailableAt]) -> datetime:
    """取一组行的最小 `available_at`。"""
    if not rows:
        raise ValueError("cannot compute min timestamp of empty rows")
    return min(_available_at(row) for row in rows)
