"""归档调度器 —— 定时轮询各数据源，写入 append-only 快照。

## 为什么需要它

theoddsgap 免费层只有「最近一周」的历史。free 层的赛程一周就翻页，
**一旦错过就永久丢失**。所以必须自建归档 —— 这是本项目**长期独家资产**的来源。

## 核心设计

1. **append-only**：`OddsSnapshot` 每次插新行，绝不 UPDATE。
   这样才能回放盘口移动轨迹、算出「市场共识漂移速度」。

2. **一个源失败不影响其他源**：源 A 抛异常时源 B 继续跑，
   错误记日志不中断整个轮询。

3. **磁盘闸门**：本机磁盘常年只剩 10-12 GiB（95% 已用）。
   归档前检查剩余空间，不足则跳过并告警 ——
   宁可少存数据，也不能把磁盘写满影响整机。

4. **去重**：同 `(game_id, book, captured_at)` 已存在则跳过
   （DB 唯一约束兜底）。
"""

from __future__ import annotations

import shutil
import time
from collections.abc import Sequence
from datetime import datetime
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.collectors.base import Collector
from backend.core.logging import get_logger
from backend.core.timeutil import utc_now
from backend.models.totals import OddsSnapshot

logger = get_logger(__name__)


class InsufficientDiskSpace(Exception):
    """剩余磁盘不足，拒绝写入。"""


def check_free_disk(min_free_gib: float = 2.0, path: str = ".") -> float:
    """检查剩余磁盘（GiB）。

    Returns:
        剩余空间（GiB）

    Raises:
        InsufficientDiskSpace: 低于阈值。
    """
    usage = shutil.disk_usage(path)
    free_gib = usage.free / (1024 ** 3)
    if free_gib < min_free_gib:
        raise InsufficientDiskSpace(
            f"剩余磁盘 {free_gib:.2f} GiB < 阈值 {min_free_gib:.2f} GiB，拒绝归档"
        )
    return free_gib


class ArchiveScheduler:
    """轮询各采集器并把盘口写入 append-only 快照表。"""

    def __init__(
        self,
        collectors: Sequence[Collector],
        session_factory: sessionmaker,
        poll_interval_seconds: int = 600,
        min_free_disk_gib: float = 2.0,
        disk_path: str = ".",
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], datetime] = utc_now,
    ):
        self.collectors = list(collectors)
        self.session_factory = session_factory
        self.poll_interval_seconds = poll_interval_seconds
        self.min_free_disk_gib = min_free_disk_gib
        self.disk_path = disk_path
        self._sleep = sleep_fn
        self._now = now_fn

    # ── 单轮 ──────────────────────────────────────────────

    def poll_once(self) -> dict[str, int]:
        """执行一轮采集。

        Returns:
            {源名: 写入条数}

        注意：**一个源失败不会中断其他源**。
        """
        results: dict[str, int] = {}

        for collector in self.collectors:
            name = getattr(collector, "name", collector.__class__.__name__)
            try:
                results[name] = self._poll_collector(collector)
            except Exception as exc:  # noqa: BLE001
                logger.error("collector %s failed: %s", name, exc, exc_info=True)
                results[name] = 0

        return results

    def _poll_collector(self, collector: Collector) -> int:
        """跑一个采集器并落库。返回写入的快照条数。"""
        # 磁盘闸门：不足则跳过这个源
        try:
            free = check_free_disk(self.min_free_disk_gib, self.disk_path)
        except InsufficientDiskSpace as exc:
            logger.warning("skipping %s: %s", getattr(collector, "name", "?"), exc)
            return 0
        logger.debug("free disk %.2f GiB", free)

        rows = self._collect_rows(collector)
        if not rows:
            return 0

        with self.session_factory() as session:
            return self._write_snapshots(session, rows)

    def _collect_rows(self, collector: Collector) -> list[dict]:
        """从采集器拿待写入的快照行。

        采集器可以提供 `snapshot_rows()` 方法返回待写入数据；
        没有则回退到 `poll()`（只计数，不落盘口明细）。
        """
        snapshot_rows = getattr(collector, "snapshot_rows", None)
        if callable(snapshot_rows):
            return list(snapshot_rows())

        poll = getattr(collector, "poll", None)
        if callable(poll):
            poll()
        return []

    def _write_snapshots(self, session: Session, rows: list[dict]) -> int:
        """写入快照（去重）。返回实际写入条数。"""
        captured_at = self._now()
        written = 0

        for row in rows:
            game_id = row.get("game_id")
            book = row.get("book")
            if not game_id or not book:
                continue

            exists = session.scalar(
                select(OddsSnapshot.id).where(
                    OddsSnapshot.game_id == game_id,
                    OddsSnapshot.book == book,
                    OddsSnapshot.captured_at == captured_at,
                )
            )
            if exists is not None:
                continue

            session.add(
                OddsSnapshot(
                    game_id=game_id,
                    captured_at=captured_at,
                    source=row.get("source", "unknown"),
                    book=book,
                    line=row.get("line"),
                    opening_line=row.get("opening_line"),
                    odds=row.get("odds"),
                    opening_odds=row.get("opening_odds"),
                    trend=row.get("trend"),
                )
            )
            written += 1

        session.commit()
        return written

    # ── 循环 ──────────────────────────────────────────────

    def run_forever(self, max_iterations: Optional[int] = None) -> None:
        """持续轮询。max_iterations 仅用于测试。"""
        iteration = 0
        while max_iterations is None or iteration < max_iterations:
            results = self.poll_once()
            logger.info("poll round %s: %s", iteration + 1, results)
            iteration += 1
            if max_iterations is not None and iteration >= max_iterations:
                break
            self._sleep(self.poll_interval_seconds)
