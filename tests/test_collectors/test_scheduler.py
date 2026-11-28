"""归档调度器测试。

重点验证三件事：
1. **一个源失败不影响其他源** —— 采集是长跑任务，不能因为一次网络抖动就全停。
2. **append-only + 去重** —— 同秒快照不重复写。
3. **磁盘闸门** —— 空间不足时拒绝写入（本机磁盘只剩 11 GiB，必须有闸）。
"""

from datetime import datetime, timezone

import pytest

from backend.collectors.scheduler import (
    ArchiveScheduler,
    InsufficientDiskSpace,
    check_free_disk,
)
from backend.core.db import get_engine, get_session_factory, init_db
from backend.models.game import Game, Team
from backend.models.totals import OddsSnapshot


@pytest.fixture
def session_factory(tmp_db_path):
    engine = get_engine(f"sqlite:///{tmp_db_path}")
    init_db(engine)
    factory = get_session_factory(engine)

    with factory() as s:
        t = Team(team_id=1, tricode="BOS", city="Boston", name="Celtics",
                 conference="East")
        s.add(t)
        s.flush()
        s.add(
            Game(game_id="0022600123", season="2026-27",
                 game_date=datetime(2026, 11, 27).date(),
                 home_team_id=1, away_team_id=1, status="scheduled")
        )
        s.commit()

    yield factory
    engine.dispose()


class FakeCollector:
    """可控的假采集器。"""

    def __init__(self, name, rows=None, error=None):
        self.name = name
        self._rows = rows or []
        self._error = error
        self.calls = 0

    def snapshot_rows(self):
        self.calls += 1
        if self._error:
            raise self._error
        return list(self._rows)


class PollOnlyCollector:
    """只实现 poll() 的采集器（没有 snapshot_rows）。"""

    name = "poll_only"

    def __init__(self):
        self.calls = 0

    def poll(self):
        self.calls += 1
        return {"games": 3}


def _row(book="draftkings", line=218.5, odds=1.87):
    return {
        "game_id": "0022600123",
        "source": "espn_core",
        "book": book,
        "line": line,
        "opening_line": 220.5,
        "odds": odds,
        "opening_odds": 1.91,
        "trend": "down",
    }


# ── 基本轮询 ───────────────────────────────────────────────


def test_scheduler_polls_configured_sources(session_factory):
    a = FakeCollector("a", rows=[_row()])
    b = FakeCollector("b", rows=[_row(book="fanduel")])

    scheduler = ArchiveScheduler([a, b], session_factory, disk_path="/")
    results = scheduler.poll_once()

    assert a.calls == 1
    assert b.calls == 1
    assert set(results) == {"a", "b"}


def test_scheduler_writes_snapshots_to_db(session_factory):
    collector = FakeCollector("a", rows=[_row(book="draftkings"),
                                         _row(book="fanduel")])

    scheduler = ArchiveScheduler([collector], session_factory, disk_path="/")
    results = scheduler.poll_once()

    assert results["a"] == 2

    with session_factory() as s:
        assert s.query(OddsSnapshot).count() == 2


def test_scheduler_records_snapshot_fields(session_factory):
    collector = FakeCollector("a", rows=[_row()])

    ArchiveScheduler([collector], session_factory, disk_path="/").poll_once()

    with session_factory() as s:
        row = s.query(OddsSnapshot).one()
        assert row.game_id == "0022600123"
        assert row.book == "draftkings"
        assert row.line == 218.5
        assert row.opening_line == 220.5
        assert row.odds == 1.87
        assert row.source == "espn_core"


def test_scheduler_captured_at_is_aware_utc(session_factory):
    collector = FakeCollector("a", rows=[_row()])

    ArchiveScheduler([collector], session_factory, disk_path="/").poll_once()

    with session_factory() as s:
        row = s.query(OddsSnapshot).one()
        assert row.captured_at.tzinfo is not None
        assert row.captured_at.utcoffset().total_seconds() == 0


def test_scheduler_skips_rows_without_game_id_or_book(session_factory):
    collector = FakeCollector("a", rows=[
        {"game_id": None, "book": "dk", "odds": 1.9},
        {"game_id": "0022600123", "book": None, "odds": 1.9},
        _row(),
    ])

    results = ArchiveScheduler([collector], session_factory, disk_path="/").poll_once()

    assert results["a"] == 1


def test_scheduler_falls_back_to_poll_only_collector(session_factory):
    """只实现 poll() 的采集器也能跑（只是不落明细）。"""
    collector = PollOnlyCollector()

    results = ArchiveScheduler([collector], session_factory, disk_path="/").poll_once()

    assert collector.calls == 1
    assert results["poll_only"] == 0


# ── 失败隔离 ───────────────────────────────────────────────


def test_scheduler_continues_after_one_source_fails(session_factory):
    """一个源抛异常，其他源照跑 —— 采集是长跑任务，不能因一次抖动全停。"""
    bad = FakeCollector("bad", error=RuntimeError("network down"))
    good = FakeCollector("good", rows=[_row()])

    results = ArchiveScheduler([bad, good], session_factory, disk_path="/").poll_once()

    assert results["bad"] == 0
    assert results["good"] == 1
    assert good.calls == 1

    with session_factory() as s:
        assert s.query(OddsSnapshot).count() == 1


def test_scheduler_failure_does_not_leave_partial_transaction(session_factory):
    """失败源的半截写入要回滚，不能留下脏数据。"""
    bad = FakeCollector("bad", error=RuntimeError("boom"))

    ArchiveScheduler([bad], session_factory, disk_path="/").poll_once()

    with session_factory() as s:
        assert s.query(OddsSnapshot).count() == 0


# ── 去重 ───────────────────────────────────────────────────


def test_scheduler_does_not_duplicate_snapshot_same_instant(session_factory):
    """同一秒内重复轮询 -> 只写 1 行。"""
    fixed_now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    collector = FakeCollector("a", rows=[_row()])

    scheduler = ArchiveScheduler(
        [collector], session_factory, disk_path="/", now_fn=lambda: fixed_now
    )
    scheduler.poll_once()
    scheduler.poll_once()

    with session_factory() as s:
        assert s.query(OddsSnapshot).count() == 1


def test_scheduler_appends_new_row_each_second(session_factory):
    """append-only：不同时间戳 -> 新行，不 UPDATE。"""
    times = [
        datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc),
        datetime(2026, 11, 28, 12, 1, tzinfo=timezone.utc),
    ]
    collector = FakeCollector("a", rows=[_row()])

    scheduler = ArchiveScheduler(
        [collector], session_factory, disk_path="/", now_fn=lambda: times.pop(0)
    )
    scheduler.poll_once()
    scheduler.poll_once()

    with session_factory() as s:
        assert s.query(OddsSnapshot).count() == 2


# ── 磁盘闸门 ───────────────────────────────────────────────


def test_check_free_disk_returns_gib():
    free = check_free_disk(min_free_gib=0.0, path="/")

    assert free > 0
    assert free < 1000  # 合理范围


def test_check_free_disk_raises_when_below_threshold():
    with pytest.raises(InsufficientDiskSpace, match="拒绝归档"):
        check_free_disk(min_free_gib=99999, path="/")


def test_scheduler_skips_writing_when_disk_full(session_factory, monkeypatch):
    """磁盘不足时不写任何快照，但**不抛异常** —— 只是这轮没数据。"""
    import backend.collectors.scheduler as sched

    monkeypatch.setattr(
        sched, "check_free_disk",
        lambda *a, **kw: (_ for _ in ()).throw(
            InsufficientDiskSpace("剩余磁盘 0.10 GiB < 阈值 2.00 GiB，拒绝归档")
        ),
    )

    collector = FakeCollector("a", rows=[_row()])
    results = ArchiveScheduler(
        [collector], session_factory, disk_path="/"
    ).poll_once()

    assert results["a"] == 0
    with session_factory() as s:
        assert s.query(OddsSnapshot).count() == 0


def test_scheduler_min_free_disk_configurable(session_factory, monkeypatch):
    """阈值可配置 —— 本机磁盘紧张时调高。"""
    calls = []

    def fake_check(min_free_gib=2.0, path="."):
        calls.append(min_free_gib)
        return 100.0

    monkeypatch.setattr("backend.collectors.scheduler.check_free_disk", fake_check)

    collector = FakeCollector("a", rows=[_row()])
    ArchiveScheduler(
        [collector], session_factory, disk_path="/", min_free_disk_gib=5.0
    ).poll_once()

    assert calls == [5.0]


# ── 循环 ───────────────────────────────────────────────────


def test_run_forever_respects_max_iterations(session_factory):
    collector = FakeCollector("a", rows=[_row()])
    slept = []

    scheduler = ArchiveScheduler(
        [collector], session_factory, disk_path="/",
        sleep_fn=slept.append, poll_interval_seconds=10,
    )
    scheduler.run_forever(max_iterations=3)

    assert collector.calls == 3
    assert slept == [10, 10]
