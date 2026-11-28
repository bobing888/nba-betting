"""前视偏差守卫的测试。

前视偏差（look-ahead bias）是这个项目的头号敌人：
回测里绝不允许用到「当时还不可得」的数据。

这里的守卫是**地基**：
- `as_of_filter` 保证只看到 `available_at <= as_of` 的行
- `assert_no_future_leakage` 保证训练集时间戳严格早于验证集
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from backend.backtest.asof import (
    LookAheadError,
    as_of_filter,
    assert_no_future_leakage,
)


@dataclass
class Row:
    """最小特征行（只需 available_at + 标识）。"""

    game_id: str
    available_at: datetime


def _utc(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 1, day, hour, tzinfo=timezone.utc)


def test_asof_filter_excludes_future_rows():
    """as_of 之后的行必须被排除。"""
    rows = [
        Row("old", _utc(1)),
        Row("future-1", _utc(2)),
        Row("future-2", _utc(3)),
    ]

    kept = as_of_filter(rows, _utc(1, 12))

    assert [r.game_id for r in kept] == ["old"]


def test_asof_raises_on_naive_timestamp():
    """naive datetime 必须被拒绝 —— 猜错时区就是 12 小时的前视偏差。"""
    rows = [Row("a", _utc(1))]

    with pytest.raises(ValueError):
        as_of_filter(rows, datetime(2026, 1, 1, 12))


def test_asof_filter_uses_inclusive_boundary():
    """`available_at == as_of` 的行**包含**在内（<= 而不是 <）。"""
    rows = [
        Row("same", _utc(5, 10)),
        Row("later", _utc(5, 11)),
    ]

    kept = as_of_filter(rows, _utc(5, 10))

    assert [r.game_id for r in kept] == ["same"]


def test_asof_filter_rejects_naive_row_timestamp():
    """行本身的 `available_at` 也必须是 aware —— 不能只校验 as_of。"""
    rows = [Row("naive", datetime(2026, 1, 1))]

    with pytest.raises(ValueError):
        as_of_filter(rows, _utc(2))


def test_assert_no_future_leakage_passes_when_strictly_earlier():
    """训练集最大时间戳严格早于验证集最小时间戳 —— 合法。"""
    assert_no_future_leakage(_utc(1, 23), _utc(2, 1))


def test_assert_no_future_leakage_raises_on_equal_boundary():
    """相等也不行 —— 同一时刻的数据同时出现在训练和验证集，是前视偏差。"""
    with pytest.raises(LookAheadError):
        assert_no_future_leakage(_utc(2, 5), _utc(2, 5))


def test_assert_no_future_leakage_raises_on_overlap():
    """训练集里有比验证集还晚的数据 —— 典型的泄漏。"""
    with pytest.raises(LookAheadError):
        assert_no_future_leakage(_utc(5), _utc(3))
