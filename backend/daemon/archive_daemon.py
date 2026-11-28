"""M0 归档守护进程 —— 自适应频率轮询盘口，落 append-only 快照。

## 为什么要有这个

theoddsgap 免费层只有「最近一周」的历史。free 层的赛程一周就翻页，
**一旦错过就永久丢失**。所以必须自建归档 —— 这是本项目**长期独家资产**的来源。

## 为什么频率要自适应

固定频率两头不讨好：

| 阶段 | 固定 5 分钟的问题 | 自适应 |
|---|---|---|
| 休赛期 / 远期比赛 | 盘口一天可能不动几分钟 —— 纯浪费请求 | 30 分钟 |
| 赛前 1 小时 | 盘口开始动，正是最有价值的采样窗口 | 5 分钟 |
| 赛前 10 分钟 | 临场定价冲刺，CLV 最关键 | 1 分钟 |

免费源有速率限制，**请求越多越容易被限流** —— 所以要「该密的密、该疏的疏」。

## 频率判定（取最紧急的那一档）

    pre_game_10m  (≤10 分钟)  → 60 秒
    pre_game_1h   (≤1 小时)   → 300 秒
    off_season                   → 1800 秒

**关键**：判定依据是**离开赛最近的那场未完赛比赛**。有一场 5 分钟后开赛，
就要按 5 分钟档轮询 —— 那一场的临场定价轨迹比另外 20 场空闲比赛重要得多。

## 失败处理

- 一个源失败不影响其他源（`ArchiveScheduler.poll_once` 已实现）
- 连续失败只降级不退出：记录日志，等下一轮重试
- 磁盘不足（< 2 GiB）跳过写入但不退出 —— 数据可以等，进程不能死
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import select

from backend.collectors.scheduler import ArchiveScheduler
from backend.core.logging import get_logger, setup_logging
from backend.core.timeutil import utc_now
from backend.models.game import Game

logger = get_logger(__name__)

# 频率档位（秒）—— 与 docs/design/nba-betting-architecture.md 的 schedule 对齐
INTERVAL_PRE_GAME_10M = 60
INTERVAL_PRE_GAME_1H = 300
INTERVAL_OFF_SEASON = 1800

# 距开赛多少秒进入加密档
THRESHOLD_PRE_GAME_10M = 10 * 60
THRESHOLD_PRE_GAME_1H = 60 * 60


def decide_interval(seconds_to_tipoff: Optional[float]) -> tuple[int, str]:
    """按最近开赛时间决定轮询间隔。

    Args:
        seconds_to_tipoff: 距最近一场开赛的秒数；None = 没有未开赛的比赛

    Returns:
        (间隔秒数, 档位名)
    """
    if seconds_to_tipoff is None:
        return INTERVAL_OFF_SEASON, "off_season"
    if seconds_to_tipoff <= THRESHOLD_PRE_GAME_10M:
        return INTERVAL_PRE_GAME_10M, "pre_game_10m"
    if seconds_to_tipoff <= THRESHOLD_PRE_GAME_1H:
        return INTERVAL_PRE_GAME_1H, "pre_game_1h"
    return INTERVAL_OFF_SEASON, "off_season"


def next_tipoff(session) -> Optional[datetime]:
    """查最近一场未完赛比赛的 UTC 开赛时间。

    只看 `status != 'final'` 的比赛 —— 已结束的盘口没有轮询价值。

    ## 为什么要查外部赛程

    DB 里的比赛都是**已入库**的。休赛期时新赛季的比赛还没入库，
    `game` 表全是 `status='final'` 的旧比赛 → 这里永远返回 None → 频率永远
    停在最疏的 30 分钟档。

    而**开赛前的加密轮询才是归档价值最高的时候**（临场定价轨迹）。
    所以必须去官方赛程看「下一场什么时候开」——
    否则自适应永远退化成固定频率，等于白写。

    Returns:
        最近一场未开赛比赛的 UTC 开赛时间；没有则 None。
    """
    # ── 先看 DB（已入库但还没结束的）──
    rows = session.execute(
        select(Game.commence_time)
        .where(Game.status != "final")
        .where(Game.commence_time.isnot(None))
        .order_by(Game.commence_time.asc())
        .limit(1)
    ).scalars().all()

    if rows and rows[0] is not None:
        tipoff = rows[0]
        return tipoff if tipoff.tzinfo else tipoff.replace(tzinfo=timezone.utc)

    # ── DB 没有未开赛比赛 → 查官方赛程 ──
    return _next_tipoff_from_schedule()


def _next_tipoff_from_schedule() -> Optional[datetime]:
    """从 NBA 官方赛程找最近一场未开赛比赛的开赛时刻。

    官方赛程包含整个赛季（含未来比赛），所以休赛期也能拿到
    「新赛季第一场什么时候开」—— 这正是加密轮询的触发点。
    """
    try:
        from backend.collectors.backfill import parse_schedule
        from backend.collectors.nba_cdn import NbaCdnCollector

        payload = NbaCdnCollector().http.get_json(
            "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2_1.json"
        )
        schedule = parse_schedule(payload)
    except Exception as exc:  # noqa: BLE001
        # 赛程拉不到不该让守护进程崩 —— 退化成休赛期频率即可
        logger.warning("failed to fetch schedule for tipoff lookup: %s", exc)
        return None

    now = utc_now()
    upcoming = [g.commence_time for g in schedule if g.commence_time > now]
    if not upcoming:
        return None

    earliest = min(upcoming)
    return earliest if earliest.tzinfo else earliest.replace(tzinfo=timezone.utc)


def build_scheduler(session_factory, poll_interval: int) -> ArchiveScheduler:
    """组装调度器（当前只接 theoddsgap 主源）。"""
    from backend.collectors.oddsgap import OddsGapCollector

    return ArchiveScheduler(
        collectors=[OddsGapCollector()],
        session_factory=session_factory,
        poll_interval_seconds=poll_interval,
        min_free_disk_gib=2.0,
        disk_path=str(Path.cwd()),
    )


def _write_state(path: Path, state: dict) -> None:
    """原子写状态文件（避免监控读到半个 JSON）。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.warning("failed to write state file: %s", exc)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="M0 盘口归档守护进程")
    parser.add_argument(
        "--interval", type=int, default=0,
        help="固定轮询间隔秒数；0 = 自适应（默认）",
    )
    parser.add_argument(
        "--max-iterations", type=int, default=0,
        help="最多跑多少轮；0 = 无限（测试用）",
    )
    parser.add_argument("--database-url", default=None, help="覆盖数据库 URL")
    parser.add_argument(
        "--state-file", default="data/archive_state.json",
        help="状态文件路径（记录轮次与健康度）",
    )
    args = parser.parse_args(argv)

    # 必须配好 logging —— 否则 logger.info 全部丢失，
    # systemd 重定向到日志文件后就是一片空白（本地实测踩过）
    setup_logging("INFO")

    from backend.cli.commands import _session_factory

    factory = _session_factory(args.database_url)
    state_path = Path(args.state_file)
    state_path.parent.mkdir(parents=True, exist_ok=True)

    iteration = 0
    total_written = 0
    consecutive_failures = 0

    # 优雅退出：收到 SIGTERM/SIGINT 就停（systemd stop 会发 SIGTERM）
    stopping = {"flag": False}

    def _handle_signal(signum, frame):  # noqa: ARG001
        logger.info("received signal %s, shutting down", signum)
        stopping["flag"] = True

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info(
        "archive daemon started (interval=%s, db=%s)",
        "adaptive" if args.interval == 0 else args.interval,
        args.database_url or "default",
    )

    while not stopping["flag"]:
        interval = INTERVAL_OFF_SEASON
        try:
            # ── 决定本轮间隔 ──
            if args.interval > 0:
                interval, tier = args.interval, "fixed"
            else:
                with factory() as session:
                    tipoff = next_tipoff(session)
                if tipoff is None:
                    interval, tier = INTERVAL_OFF_SEASON, "off_season"
                else:
                    delta = (tipoff - utc_now()).total_seconds()
                    interval, tier = decide_interval(delta)

            scheduler = build_scheduler(factory, interval)
            results = scheduler.poll_once()
            written = sum(results.values())
            total_written += written
            consecutive_failures = 0

            logger.info(
                "round %s done: written=%s tier=%s interval=%ss detail=%s",
                iteration + 1, written, tier, interval, results,
            )
        except Exception as exc:  # noqa: BLE001
            consecutive_failures += 1
            logger.error(
                "round %s failed (consecutive=%s): %s",
                iteration + 1, consecutive_failures, exc, exc_info=True,
            )
            # 不退出 —— 等下一轮重试。连续失败则退避，避免打死数据源
            interval = min(3600, max(60, 60 * consecutive_failures))

        iteration += 1

        _write_state(state_path, {
            "last_run_utc": utc_now().isoformat(),
            "iterations": iteration,
            "total_written": total_written,
            "consecutive_failures": consecutive_failures,
        })

        if args.max_iterations and iteration >= args.max_iterations:
            break

        # 睡眠要能被信号打断 —— 用 1 秒片段循环
        slept = 0.0
        while slept < interval and not stopping["flag"]:
            chunk = min(1.0, interval - slept)
            time.sleep(chunk)
            slept += chunk

    logger.info(
        "archive daemon stopped after %s rounds, %s snapshots written",
        iteration, total_written,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
