"""UTC 时间工具测试。

本项目的不变量：**所有存库的时间戳必须是 aware UTC**。
naive datetime 一律拒绝 —— 因为它是前视偏差（look-ahead bias）最常见的来源。
"""

from datetime import datetime, timedelta, timezone

import pytest

from backend.core.timeutil import game_date_et, parse_iso, to_utc, utc_now


def test_utc_now_returns_timezone_aware_utc():
    now = utc_now()

    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_to_utc_rejects_naive_datetime():
    naive = datetime(2026, 1, 1, 12, 0)

    with pytest.raises(ValueError, match="naive"):
        to_utc(naive)


def test_to_utc_converts_offset_datetime():
    # 东部时间 2026-01-01 12:00 = UTC 17:00（EST, UTC-5）
    est = datetime(2026, 1, 1, 12, 0, tzinfo=timezone(timedelta(hours=-5)))

    assert to_utc(est) == datetime(2026, 1, 1, 17, 0, tzinfo=timezone.utc)


def test_to_utc_keeps_utc_datetime_unchanged():
    aware = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    assert to_utc(aware) == aware


def test_parse_iso_parses_z_suffix_as_utc():
    parsed = parse_iso("2026-09-28T15:00:24Z")

    assert parsed == datetime(2026, 9, 28, 15, 0, 24, tzinfo=timezone.utc)
    assert parsed.utcoffset() == timedelta(0)


def test_parse_iso_treats_naive_string_as_utc():
    """源数据里有的时间戳不带时区后缀（如 '2026-10-20T19:00:00'）。"""
    parsed = parse_iso("2026-10-20T19:00:00")

    assert parsed == datetime(2026, 10, 20, 19, 0, tzinfo=timezone.utc)


def test_parse_iso_converts_offset_string():
    parsed = parse_iso("2026-10-20T19:00:00+08:00")

    assert parsed == datetime(2026, 10, 20, 11, 0, tzinfo=timezone.utc)


def test_game_date_et_uses_eastern_time():
    """NBA 官方用 ET。本项目统一把 UTC 时间戳转成 ET 当天日期。

    2026-01-02 03:00 UTC = 2026-01-01 22:00 ET -> 比赛日期是 01-01（不是 01-02）
    """
    late_night = datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)

    assert game_date_et(late_night).isoformat() == "2026-01-01"


def test_game_date_et_uses_eastern_time_in_summer():
    """夏令时期间 ET 是 UTC-4。2026-06-02 03:00 UTC = 2026-06-01 23:00 EDT。"""
    summer = datetime(2026, 6, 2, 3, 0, tzinfo=timezone.utc)

    assert game_date_et(summer).isoformat() == "2026-06-01"
