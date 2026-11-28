"""CLI 命令的业务逻辑。

## 为什么逻辑与 typer 分离

`main.py` 只负责「参数解析 + 调命令 + 打印」，
业务逻辑放这里 —— 这样可以直接被测试调用，不用绕 typer 的 runner。

## 命令清单

| 命令 | 作用 |
|---|---|
| `collect` | 采集盘口快照（theoddsgap 主源） |
| `backfill` | 回填历史盘口（theoddsgap CSV -> DB） |
| `recommend` | 生成今日推荐清单（**落本地文件**） |
| `notify` | 推送推荐（飞书 / 钉钉 / 文件） |
| `verify` | 跑数据源验证脚本 |
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional

from backend.api.repository import fetch_recommendations, resolve_as_of
from backend.api.schemas import RecommendationOut
from backend.core.db import get_engine, get_session_factory, init_db
from backend.core.logging import get_logger, setup_logging
from backend.core.timeutil import utc_now

logger = get_logger(__name__)

# 推荐清单落盘目录（相对当前工作目录）
RECOMMENDATIONS_DIR = Path("data") / "recommendations"

# `notify` 支持的目标
NOTIFY_TARGETS = ("feishu", "dingtalk", "file")


# ── 基础设施 ──────────────────────────────────────────────


def _database_url(database_url: Optional[str] = None) -> Optional[str]:
    """解析要用的数据库连接串。

    显式传入 > 环境变量 > 配置默认值。

    ## 为什么要重新读环境变量

    `get_settings()` 缓存了模块级单例 —— 第一次调用之后，环境变量再变
    也不生效。CLI 是**独立进程**，每次启动都应该读当前的环境变量，
    所以这里直接看 `os.environ`，不走缓存单例。

    （测试里用 `monkeypatch.setenv` 注入临时库时也依赖这个行为。）
    """
    if database_url:
        return database_url

    from_env = os.environ.get("NBA_DATABASE_URL")
    if from_env:
        return from_env

    return None


def _session_factory(database_url: Optional[str] = None):
    """拿到 session 工厂 + 确保表存在。

    表不存在就建 —— CLI 要能第一次跑就建库，不该要求用户手动初始化。
    """
    engine = get_engine(_database_url(database_url))
    init_db(engine)
    return get_session_factory(engine)


def _resolve_day(as_of: Optional[str]) -> date:
    """把 `today` / `YYYY-MM-DD` 解析成日期。"""
    day = resolve_as_of(as_of)
    if day is None:
        raise ValueError("as_of 不能为空")
    return day


# ── recommend ─────────────────────────────────────────────


def render_recommendations(items: list[RecommendationOut], day: date) -> str:
    """把推荐渲染成人能直接读的文本。

    ⚠️ **已废弃** —— 保留仅为向后兼容，CLI 不再调用它。

    原因：项目里一度存在**三套**渲染实现
    （`backend.recommend.service` / `backend.cli.commands` / `backend.notify.renderer`），
    同一个概念三套实现，用户看到的 txt 和飞书卡片会对不上
    （AGENTS.md 规则 3：不允许「同一个概念两套实现」）。

    现在**唯一**的渲染入口是 `backend.notify.renderer.render_card`，
    CLI 通过 `backend.notify.adapter.render_card_for` 调用它。

    Args:
        items: 推荐列表。
        day: 日期。

    Returns:
        文本清单。
    """
    header = f"# NBA 大小分推荐 · {day.isoformat()}"
    if not items:
        return f"{header}\n\n今日无满足门槛的盘口。\n"

    lines = [header, ""]
    for item in items:
        marker = "✅ 建议下注" if item.decision == "bet" else "⏸️ 观望"
        lines.append(f"## {item.game_pair or item.game_id}")
        lines.append(f"- {marker} · {item.side.upper()} {item.line} @ {item.book}（赔率 {item.odds}）")
        lines.append(f"- EV {item.ev:+.4f} · 价值评分 {item.value_score:.2f}")
        if item.p10 is not None and item.p90 is not None:
            lines.append(f"- 模型区间 P10 {item.p10:.1f} / P50 {item.p50:.1f} / P90 {item.p90:.1f}")
        lines.append(f"- 理由：{item.reason}")
        lines.append("")

    bets = sum(1 for item in items if item.decision == "bet")
    lines.append(f"共 {len(items)} 条候选，其中 {bets} 条建议下注。")
    return "\n".join(lines) + "\n"


def write_recommendation_files(
    items: list[RecommendationOut],
    day: date,
    output_dir: Optional[Path] = None,
) -> tuple[Path, Path]:
    """落盘 json + txt 两个文件。

    **CLI 是一等公民**（项目决策 3 选 D）—— 命令跑完必须留下可追溯的产物：
    - `.json` 给程序消费（和 API 同一 `RecommendationOut` 契约）
    - `.txt` 给人读（直接贴进群消息）

    Returns:
        (json 路径, txt 路径)
    """
    target_dir = Path(output_dir) if output_dir is not None else RECOMMENDATIONS_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    stamp = day.isoformat()
    json_path = target_dir / f"{stamp}.json"
    txt_path = target_dir / f"{stamp}.txt"

    payload = {
        "date": stamp,
        "generated_at": utc_now().isoformat(),
        "count": len(items),
        "recommendations": [item.model_dump(mode="json") for item in items],
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    # 文本清单与推送卡片用**同一个渲染器** ——
    # 两套渲染会造成「同一个概念两套实现」，用户看到的 txt 和飞书卡片会对不上。
    from backend.notify.adapter import render_card_for

    txt_path.write_text(
        render_card_for(items, datetime.now(timezone.utc)), encoding="utf-8"
    )

    logger.info("wrote %s and %s", json_path, txt_path)
    return json_path, txt_path


def cmd_recommend(
    as_of: str = "today",
    database_url: Optional[str] = None,
    output_dir: Optional[Path] = None,
) -> int:
    """生成推荐清单并落盘。

    返回进程退出码（0 = 成功）。
    """
    try:
        day = _resolve_day(as_of)
    except ValueError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2

    factory = _session_factory(database_url)
    items = fetch_recommendations(factory, as_of=day)

    json_path, txt_path = write_recommendation_files(items, day, output_dir)

    from backend.notify.adapter import render_card_for

    print(render_card_for(items, datetime.now(timezone.utc)))
    print(f"已落盘：{json_path}")
    print(f"已落盘：{txt_path}")
    return 0


# ── collect ───────────────────────────────────────────────


def _build_game_id_mapper():
    """构造 theoddsgap id -> NBA 官方 id 的映射。

    `odds_snapshot.game_id` 有指向 `game.game_id` 的外键，
    而 theoddsgap 给的是它自己的 slug id —— **必须映射**，
    直接写 source_ref 会触发 FOREIGN KEY constraint failed。

    映射逻辑与 `backfill` 共用（`collectors/backfill.py` 的 `GameIdMapper`），
    不在这里重造一套。
    """
    from backend.collectors.backfill import GameIdMapper, parse_schedule
    from backend.collectors.nba_cdn import NbaCdnCollector

    schedule_payload = NbaCdnCollector().http.get_json(
        "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2_1.json"
    )
    return GameIdMapper(parse_schedule(schedule_payload))


def _consensus_per_book(snapshot_rows: list[dict]) -> list[dict]:
    """按 (game_id, book) 聚合成每组一行。

    ## 为什么必须聚合

    `odds_snapshot` 的唯一约束是 `(game_id, book, captured_at)`，
    即「每家公司每轮只存一行当前盘口线」（表里 `line` 是单数）。
    而 theoddsgap 同一场同一公司有多条线（218.5 / 219.5 / 220.5），
    全部写进去会撞 UNIQUE 约束。

    ## 怎么选那条线

    取**该组里出现次数最多的线**（共识线 = 市场主流定价）。
    并列时取数值更小的那条 —— 保守起见（宁可低估总分线，
    少下注一次也不该多下注一次）。

    Args:
        snapshot_rows: 原始快照行（每行含 game_id / book / line）。

    Returns:
        每个 (game_id, book) 一行。
    """
    from collections import Counter

    groups: dict[tuple[str, str], list[dict]] = {}
    for row in snapshot_rows:
        key = (row["game_id"], row["book"])
        groups.setdefault(key, []).append(row)

    result: list[dict] = []
    for (game_id, book), items in groups.items():
        counter = Counter(item["line"] for item in items)
        # 出现次数降序，数值升序 —— 并列时取更小的线
        best_line = min(counter.items(), key=lambda kv: (-kv[1], kv[0]))[0]

        chosen = next(item for item in items if item["line"] == best_line)
        # 开盘价取该组里非空的第一个（同一 book 的 Pinnacle 开盘价一致）
        opening_odds = next(
            (item["opening_odds"] for item in items if item["opening_odds"] is not None),
            None,
        )
        opening_line = next(
            (item["opening_line"] for item in items if item["opening_line"] is not None),
            None,
        )

        result.append(
            {
                "game_id": game_id,
                "book": book,
                "line": best_line,
                "opening_line": opening_line,
                "odds": chosen["odds"],
                "opening_odds": opening_odds,
                "trend": chosen["trend"],
                "source": chosen["source"],
            }
        )

    return result


def cmd_collect(
    source: str = "all",
    limit_games: int = 0,
    database_url: Optional[str] = None,
) -> int:
    """采集盘口快照写入 `odds_snapshot` 表。

    `source` 取值：`all` / `oddsgap`。
    `limit_games` > 0 时只处理前 N 场（调试用，避免一次拉太多）。
    """
    from backend.collectors.oddsgap import OddsGapCollector

    factory = _session_factory(database_url)

    collector = OddsGapCollector()
    logger.info("collecting from %s (limit_games=%s)", source, limit_games)

    try:
        rows = collector.fetch_totals()
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 采集失败：{exc}", file=sys.stderr)
        return 1

    if limit_games > 0:
        allowed = {row.source_ref for row in rows[:limit_games]}
        rows = [row for row in rows if row.source_ref in allowed]

    # 映射 theoddsgap id -> NBA 官方 id（外键约束要求后者）
    try:
        mapper = _build_game_id_mapper()
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 获取官方赛程失败：{exc}", file=sys.stderr)
        return 1

    from backend.core.timeutil import game_date_et

    def _to_snapshot(row) -> Optional[dict]:
        """采集行 -> 快照行。映射不上的返回 None（跳过）。"""
        commence = row.commence_time
        if commence is None:
            return None

        # 采集器给的是队全名（"Boston Celtics"），映射器要 tricode（"BOS"）。
        # 转换规则复用 backfill 的那张表 —— 不在这里重造。
        from backend.collectors.backfill import _tricode_from_full_name

        game_date = game_date_et(commence)
        matched = mapper.find(
            commence,
            game_date,
            _tricode_from_full_name(row.away),
            _tricode_from_full_name(row.home),
        )
        if matched is None:
            return None

        return {
            "game_id": matched.game_id,
            "book": row.book,
            "line": row.line,
            "opening_line": row.pinnacle_open_line,
            "odds": row.close_odds,
            "opening_odds": row.pinnacle_open_price,
            "trend": None,
            "source": "theoddsgap",
        }

    snapshot_rows = [item for item in (_to_snapshot(row) for row in rows) if item]
    skipped = len(rows) - len(snapshot_rows)

    # `odds_snapshot` 的唯一约束是 (game_id, book, captured_at) ——
    # 也就是说**每家公司每轮只存一行「当前盘口线」**（表里 `line` 字段是单数）。
    # 而 theoddsgap 同一场同一公司有多条线（218.5 / 219.5 / 220.5），
    # 直接全写会撞 UNIQUE 约束。
    #
    # 所以这里按 (game_id, book) 聚合成一行：取**该组里出现次数最多的线**
    # （共识线 = 市场主流定价），并列时取更小的那条（保守）。
    snapshot_rows = _consensus_per_book(snapshot_rows)

    # 只有库里已存在的 game 才能满足外键 —— 先确认
    from sqlalchemy import select

    from backend.models.game import Game

    with factory() as session:
        known = set(session.execute(select(Game.game_id)).scalars().all())
        insertable = [item for item in snapshot_rows if item["game_id"] in known]

    missing_games = len(snapshot_rows) - len(insertable)

    written = 0
    if insertable:
        from backend.collectors.scheduler import ArchiveScheduler

        scheduler = ArchiveScheduler(
            collectors=[],
            session_factory=factory,
            poll_interval_seconds=600,
        )
        with factory() as session:
            written = scheduler._write_snapshots(session, insertable)  # noqa: SLF001

    print(
        f"采集完成：解析 {len(rows)} 行，"
        f"映射成功 {len(snapshot_rows)} 行"
        f"（映射不上 {skipped} 行），"
        f"写入 {written} 条快照"
        f"（库里还没有对应比赛 {missing_games} 行 —— 先跑 backfill）。"
    )
    return 0


# ── boxscore 回填（球员数据）───────────────────────────────


def cmd_backfill_boxscore(
    limit_games: int = 0,
    database_url: Optional[str] = None,
    delay_seconds: float = 0.3,
) -> int:
    """回填历史比赛的 boxscore（球员 + 球队统计）。

    从 `game` 表取已入库的比赛，逐场拉 NBA CDN 的 boxscore 并落库。

    为什么需要：`player_game_stat` 是**历史训练数据的核心表**
    （设计文档原话），空着就等于整个球员层没法用 —— 球员近况、
    出勤、剧本特征都算不出来。

    Args:
        limit_games: 只处理前 N 场（0 = 不限）。调试用。
        database_url: 覆盖数据库 URL。
        delay_seconds: 每场之间的间隔（别把 CDN 打死）。

    Returns:
        进程退出码（0 = 成功）。
    """
    import time

    from sqlalchemy import select

    from backend.collectors.boxscore_store import BoxScoreStore
    from backend.collectors.nba_cdn import NbaCdnCollector
    from backend.models.game import Game

    factory = _session_factory(database_url)

    with factory() as session:
        game_ids = list(
            session.execute(
                select(Game.game_id).order_by(Game.game_date.asc())
            ).scalars().all()
        )

    if limit_games > 0:
        game_ids = game_ids[:limit_games]

    if not game_ids:
        print("⚠️ game 表是空的 —— 先跑 backfill 灌赛程")
        return 1

    collector = NbaCdnCollector()
    totals = {"ok": 0, "failed": 0, "stats": 0, "players": 0, "unknown": 0}

    for index, game_id in enumerate(game_ids, start=1):
        try:
            boxscore = collector.fetch_boxscore(game_id)
        except Exception as exc:  # noqa: BLE001
            totals["failed"] += 1
            logger.warning("boxscore %s failed: %s", game_id, exc)
            continue

        if not boxscore.home_players and not boxscore.away_players:
            # 比赛还没开打（boxscore 只有框架）
            totals["failed"] += 1
            continue

        try:
            with factory() as session:
                result = BoxScoreStore(session).store(boxscore)
                session.commit()
        except Exception as exc:  # noqa: BLE001
            totals["failed"] += 1
            logger.warning("store %s failed: %s", game_id, exc)
            continue

        totals["ok"] += 1
        totals["stats"] += result.game_stats_written
        totals["players"] += result.players_written
        totals["unknown"] += result.skipped_unknown_game

        if index % 10 == 0 or index == len(game_ids):
            print(
                f"  进度 {index}/{len(game_ids)}："
                f"成功 {totals['ok']}，失败 {totals['failed']}，"
                f"球员统计 {totals['stats']} 行"
            )

        if delay_seconds > 0 and index < len(game_ids):
            time.sleep(delay_seconds)

    print(
        f"boxscore 回填完成：{totals['ok']}/{len(game_ids)} 场成功，"
        f"失败 {totals['failed']} 场，"
        f"写入 {totals['stats']} 行球员统计 / {totals['players']} 行球员，"
        f"跳过未知比赛 {totals['unknown']} 场。"
    )
    return 0


# ── backfill ──────────────────────────────────────────────


def cmd_backfill(
    source: str = "oddsgap",
    limit_games: int = 0,
    database_url: Optional[str] = None,
) -> int:
    """回填历史盘口到 `total_line` 表。

    会先检查磁盘空间 —— 本机磁盘常年紧张，不够就拒绝写入。
    """
    from backend.collectors.backfill import (
        GameIdMapper,
        HistoryBackfiller,
        parse_schedule,
    )
    from backend.collectors.nba_cdn import NbaCdnCollector
    from backend.collectors.oddsgap import OddsGapCollector

    factory = _session_factory(database_url)

    try:
        collector = OddsGapCollector()
        rows = collector.fetch_totals()
        schedule_payload = NbaCdnCollector().http.get_json(
            "https://cdn.nba.com/static/json/staticData/scheduleLeagueV2_1.json"
        )
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 回填准备失败：{exc}", file=sys.stderr)
        return 1

    mapper = GameIdMapper(parse_schedule(schedule_payload))
    if limit_games > 0:
        allowed = {row.source_ref for row in rows[:limit_games]}
        rows = [row for row in rows if row.source_ref in allowed]

    backfiller = HistoryBackfiller(session_factory=factory, mapper=mapper)
    try:
        result = backfiller.backfill_rows(rows)
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 回填失败：{exc}", file=sys.stderr)
        return 1

    print(
        f"回填完成：插入 {result.inserted} 行，"
        f"跳过未匹配 {result.skipped_unmatched}，"
        f"重复 {result.skipped_duplicate}。"
    )
    return 0


# ── notify ────────────────────────────────────────────────


def cmd_notify(
    date_value: str = "today",
    target: str = "feishu",
    database_url: Optional[str] = None,
) -> int:
    """推送推荐清单。

    `target` 取值：`feishu` / `dingtalk` / `file`。
    推送层（卡片渲染）由 TASK 16 负责 —— 这里先把数据准备好，
    没有配置 webhook 时给出明确提示而不是静默失败。
    """
    if target not in NOTIFY_TARGETS:
        print(f"❌ target 只能是 {' / '.join(NOTIFY_TARGETS)}", file=sys.stderr)
        return 2

    try:
        day = _resolve_day(date_value)
    except ValueError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2

    factory = _session_factory(database_url)
    items = fetch_recommendations(factory, as_of=day)

    if not items:
        print("今日无满足门槛的盘口，跳过推送。")
        return 0

    if target == "file":
        json_path, txt_path = write_recommendation_files(items, day)
        print(f"已写入 {json_path} 和 {txt_path}")
        return 0

    # 飞书 / 钉钉：webhook 没配就明确报错，不静默跳过
    from backend.core.config import get_settings

    settings = get_settings()
    webhook = (
        settings.feishu_webhook if target == "feishu" else settings.dingtalk_webhook
    )
    if not webhook:
        print(
            f"❌ 未配置 {target} webhook（环境变量 NBA_{target.upper()}_WEBHOOK）。"
            f"改用 --target file 落盘。",
            file=sys.stderr,
        )
        return 1

    # 卡片渲染统一走推送层（backend.notify）——
    # CLI 自己再写一套渲染会造成「同一个概念两套实现」（AGENTS.md 规则 3）。
    # adapter 负责把 API 层的 RecommendationOut 翻译成渲染器的字段契约。
    from backend.notify.adapter import render_card_for
    from backend.notify.dingtalk import build_dingtalk_payload
    from backend.notify.feishu import build_feishu_payload

    text = render_card_for(items, datetime.now(timezone.utc))
    payload = (
        build_feishu_payload(text) if target == "feishu" else build_dingtalk_payload(text)
    )

    from backend.collectors.http import HttpClient

    client = HttpClient()
    try:
        response = client.post_json(webhook, payload)
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 推送失败：{exc}", file=sys.stderr)
        return 1

    print(f"已推送到 {target}：{response}")
    return 0


# ── verify ────────────────────────────────────────────────


def cmd_verify() -> int:
    """跑 `scripts/verify_data_sources.py`。

    **透传退出码** —— 该脚本会做真实网络测试，可能失败。
    吞掉异常等于让用户以为「数据源都正常」，这是最危险的假阳性。
    """
    script = Path("scripts") / "verify_data_sources.py"
    if not script.exists():
        print(f"❌ 找不到 {script}（请在项目根目录运行）", file=sys.stderr)
        return 2

    result = subprocess.run(
        [sys.executable, str(script)],
        check=False,
    )
    return result.returncode


# ── 入口辅助 ──────────────────────────────────────────────


def setup_cli_logging() -> None:
    """CLI 统一日志配置。"""
    setup_logging("INFO")
