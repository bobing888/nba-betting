"""回填 2025-26 赛季全部 boxscore（用于球员信号的统计验证）。

## 为什么需要这个

当前 DB 里只有 43 场 2026-27 的 boxscore —— **样本量完全不够**训练
或验证一个能打败市场的模型（要 1,315 场才有统计意义）。

而 `tests/fixtures/kaggle_2025-26.zip` 里有 1,315 场真实比赛（含收盘线），
但**没有球员数据**。两边凑齐才能回答核心问题：

> 加上球员信号后，模型的 Brier / Log loss 能不能压过市场基线？

## 怎么把 Kaggle 的 game_id 换成 NBA CDN 的 game_id

两边**没有共同主键**（Kaggle 是 `rNKHJfD5` 这种随机串，CDN 是
`0022500001` 这种结构化 ID）。但 CDN 的 ID 是**连续的**：
`0022500001` ~ `0022501230` 覆盖整个 2025-26 赛季。

所以做法是：

1. 扫 CDN 的 ID 区间，把每场的 boxscore 抓下来
2. 用 **(ET 日期, 主队, 客队)** 去 Kaggle 里找对应场次
3. 找不到就跳过（不同步的场次：季前赛、表演赛等）

## 关键校验

**比分必须完全一致**才算匹配上。NBA 官方 boxscore 的比分是权威的，
Kaggle 的 `home_score` / `away_score` 来自第三方 —— 对不上说明映射错了，
宁可漏掉也不能错配（错配会往训练集里灌脏数据）。

## 幂等

已经落库的场次跳过。中断后重跑继续。
"""

from __future__ import annotations

import csv
import io
import sys
import time
import zipfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.collectors.boxscore_store import BoxScoreStore  # noqa: E402
from backend.collectors.nba_cdn import NbaCdnCollector  # noqa: E402
from backend.collectors.nba_teams import TEAMS  # noqa: E402
from backend.core.db import get_engine, get_session_factory, init_db  # noqa: E402
from backend.core.logging import get_logger, setup_logging  # noqa: E402
from backend.core.timeutil import game_date_et  # noqa: E402
from backend.models.game import Game  # noqa: E402

logger = get_logger(__name__)

FIXTURE = (
    Path(__file__).resolve().parent.parent
    / "tests"
    / "fixtures"
    / "kaggle_2025-26.zip"
)

# CDN ID 区间（2025-26 赛季）
#
# ⚠️ gameId 是 **10 字符**：赛季前缀 `00225` + **5 位**序号（`00001` ~ `01240`）。
#
# 实测踩过的坑：写成 `00225` + 4 位（`002250001`，9 字符）时，
# CDN 对**不存在的静态文件返回 403 而不是 404**（Akamai 的 AccessDenied）。
# 一度被误判成「Akamai 封禁 IP」，白白绕去研究 ESPN 备用源。
# 症状：ID 第一位就 403、而 `0022500001`（10 字符）正常 200。
SEASON_PREFIX = "00225"
ID_DIGITS = 5
ID_START = 1
# 真实上界：0022501230 存在（200），0022501231 起全部 403（不存在）。
# 注意 ID **不连续** —— 中间有跳号留给季前赛 / 季后赛，所以扫描区间
# 必然有一部分 ID 返回 403，这是正常的，不是限流。
ID_END = 1230

# 请求间隔（秒）—— Akamai 限流防线，不能更快
REQUEST_DELAY = 1.1


def _tricode_from_full_name(name: str) -> str:
    """从 Kaggle 的全名取 tricode（如 'Oklahoma City Thunder' -> 'OKC'）。

    复用 `nba_teams.tricode_from_full_name` —— 不在这里重造（AGENTS.md 规则 3）。
    """
    from backend.collectors.nba_teams import tricode_from_full_name

    return tricode_from_full_name(name)


def load_kaggle_games() -> dict[tuple[date, str, str], dict]:
    """从 Kaggle fixture 读比赛，按 (ET 日期, 主队, 客队) 建索引。

    Returns:
        (日期, 主队 tricode, 客队 tricode) -> 场次信息。
    """
    with zipfile.ZipFile(FIXTURE) as z:
        name = [n for n in z.namelist() if n.endswith(".csv")][0]
        with z.open(name) as f:
            rows = list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8")))

    index: dict[tuple[date, str, str], dict] = {}
    for r in rows:
        try:
            game_date = date.fromisoformat(r["date_et"])
            home = _tricode_from_full_name(r["home_team"])
            away = _tricode_from_full_name(r["away_team"])
            home_score = int(r["home_score"])
            away_score = int(r["away_score"])
        except (ValueError, KeyError):
            continue

        index[(game_date, home, away)] = {
            "game_id": r["game_id"],
            "date_et": r["date_et"],
            "home_team": r["home_team"],
            "away_team": r["away_team"],
            "home_score": home_score,
            "away_score": away_score,
            "close_total": r.get("close_total"),
            "close_over_prob": r.get("close_over_prob"),
            "open_total": r.get("open_total"),
            "overtime": r.get("overtime"),
            "pinnacle_line": r.get("pinnacle_line"),
        }

    return index


def _exists_once(collector: NbaCdnCollector, game_id: str) -> bool:
    """单次请求判定 game_id 是否存在（不重试）。

    ## 为什么需要单独探测

    NBA CDN（Akamai）对**不存在的静态文件返回 403 而不是 404**。
    实测：`boxscore_0022500001.json` -> 200，`boxscore_0022501231.json` -> 403。

    所以 403 有两种含义，必须区分：
    - **ID 不存在** —— ID 序列有空洞（留给季前赛 / 季后赛 / 国际赛），预期内
    - **真被限流** —— 需要退避重试

    `HttpClient` 把 403 一律当可重试（退避 1+2+4+8=15s），
    对前者是纯浪费：1,230 个 ID 里约 200 个是空洞，白白多花 50 分钟。

    这里用 `max_retries=0` 的独立 client 发**一次**请求，
    成功即存在，403 即不存在。
    """
    from backend.collectors.http import HttpClient

    probe = HttpClient(max_retries=0, sleep_fn=lambda _s: None)
    url = (
        "https://cdn.nba.com/static/json/liveData/boxscore/"
        f"boxscore_{game_id}.json"
    )
    try:
        probe.get_json(url)
    except Exception:  # noqa: BLE001
        return False
    return True


def main() -> int:
    setup_logging("INFO")
    engine = get_engine()
    init_db(engine)
    factory = get_session_factory(engine)

    kaggle = load_kaggle_games()
    print(f"Kaggle 场次索引: {len(kaggle)} 场")

    collector = NbaCdnCollector()

    # 已有比赛（跳过）
    with factory() as session:
        existing = {
            g.game_id
            for g in session.execute(
                Game.__table__.select().with_only_columns(Game.game_id)
            ).all()
        }
    print(f"DB 已有 {len(existing)} 场")

    stats = {
        "scanned": 0,
        "fetched": 0,
        "matched": 0,
        "score_mismatch": 0,
        "not_in_kaggle": 0,
        "not_found": 0,
        "failed": 0,
        "stored": 0,
    }

    start_time = time.time()

    for n in range(ID_START, ID_END + 1):
        game_id = f"{SEASON_PREFIX}{n:0{ID_DIGITS}d}"
        stats["scanned"] += 1

        if game_id in existing:
            continue

        # ★ 限速 —— 必须有。
        #
        # 实测：连续快速请求 boxscore，第 2~3 个就开始 403
        # （Akamai 的 AccessDenied）。间隔 1s 就完全正常。
        # 1,230 场 × 1.1s ≈ 23 分钟 —— 可接受，比被打断强。
        time.sleep(REQUEST_DELAY)

        try:
            boxscore = collector.fetch_boxscore(game_id)
        except Exception as exc:  # noqa: BLE001
            # ★ 403 有两种含义，必须区分：
            #   1. ID 不存在（ID 序列有空洞，留给季前赛/季后赛）—— 这是**预期内**的
            #   2. 真的被限流 —— 这才需要退避重试
            #
            # `HttpClient` 把 403 当可重试（每次退避 1+2+4+8=15s），
            # 对「不存在的 ID」是纯浪费 —— 1,230 个 ID 里约 200 个是空洞，
            # 白白多花 50 分钟。
            #
            # 所以：先用**单次**请求（不重试）探存在性，403 直接跳过，
            # 不进入重试循环。
            if not _exists_once(collector, game_id):
                stats["not_found"] += 1
                continue

            stats["failed"] += 1
            if stats["failed"] <= 3:
                logger.warning("fetch %s failed: %s", game_id, exc)
            continue

        if not boxscore.home_players and not boxscore.away_players:
            stats["not_in_kaggle"] += 1
            continue

        stats["fetched"] += 1

        # 用 boxscore 的比分 + 开赛时间反推 ET 日期
        if boxscore.commence_time is None:
            stats["not_in_kaggle"] += 1
            continue
        et_date = game_date_et(boxscore.commence_time)

        home_key = boxscore.home.tricode
        away_key = boxscore.away.tricode
        key = (et_date, home_key, away_key)

        kaggle_game = kaggle.get(key)
        if kaggle_game is None:
            # 主客队方向可能反了 —— 试一次反向
            kaggle_game = kaggle.get((et_date, away_key, home_key))
            if kaggle_game is None:
                stats["not_in_kaggle"] += 1
                continue

        # 比分必须完全一致（防错配）
        if (
            kaggle_game["home_score"] != boxscore.home.score
            or kaggle_game["away_score"] != boxscore.away.score
        ):
            stats["score_mismatch"] += 1
            continue

        stats["matched"] += 1

        # 落库：比赛 + 球员
        try:
            with factory() as session:
                _upsert_game(session, boxscore, kaggle_game)
                session.flush()
                result = BoxScoreStore(session).store(boxscore)
                session.commit()
                stats["stored"] += result.game_stats_written
        except Exception as exc:  # noqa: BLE001
            # ★ 必须让失败可见 —— 之前这里只记 warning，
            # 结果一个 ImportError 让 1,240 场全部静默失败，
            # 脚本却显示「完成」。批量任务不能靠肉眼看日志。
            logger.exception("store %s failed", game_id)
            stats["failed"] += 1
            if stats["failed"] <= 3:
                print(f"  ❌ 写入失败 {game_id}: {type(exc).__name__}: {exc}")
                print("     （更多细节见日志；若这是 ImportError，说明脚本有 bug）")
            continue

        if stats["matched"] % 10 == 0:
            elapsed = time.time() - start_time
            rate = stats["matched"] / elapsed if elapsed else 0
            print(
                f"  匹配 {stats['matched']} 场 | 已落库 {stats['stored']} 行 | "
                f"用时 {elapsed:.0f}s | {rate:.1f} 场/s"
            )
            sys.stdout.flush()

    elapsed = time.time() - start_time
    print()
    print(f"完成：扫描 {stats['scanned']} 个 ID")
    print(f"  抓取成功:      {stats['fetched']}")
    print(f"  Kaggle 匹配:   {stats['matched']}")
    print(f"  比分不符跳过:  {stats['score_mismatch']}")
    print(f"  Kaggle 无此项: {stats['not_in_kaggle']}")
    print(f"  ID 不存在:     {stats['not_found']}")
    print(f"  抓取/写入失败: {stats['failed']}")
    print(f"  写入球员统计:  {stats['stored']} 行")
    print(f"  总用时: {elapsed:.0f}s")
    return 0


def _upsert_game(session, boxscore, kaggle_game: dict) -> None:
    """把比赛写进 game 表（含主客队）。"""
    from backend.models.game import Game as GameModel
    from backend.models.game import Team as TeamModel

    def _team_id(tricode: str) -> int:
        tid = session.scalar(
            TeamModel.__table__.select().with_only_columns(
                TeamModel.team_id
            ).where(TeamModel.tricode == tricode)
        )
        if tid is not None:
            return tid
        # 新队 —— 用官方 30 队表建
        info = TEAMS.get(tricode, {})
        session.add(
            TeamModel(
                team_id=_official_team_id(tricode),
                tricode=tricode,
                city=str(info.get("city", tricode)),
                name=str(info.get("name", tricode)),
            )
        )
        session.flush()
        return _official_team_id(tricode)

    home_id = _team_id(boxscore.home.tricode)
    away_id = _team_id(boxscore.away.tricode)

    existing = session.get(GameModel, boxscore.game_id)
    if existing is None:
        session.add(
            GameModel(
                game_id=boxscore.game_id,
                season="2025-26",
                game_date=game_date_et(boxscore.commence_time),
                home_team_id=home_id,
                away_team_id=away_id,
                status="final",
                home_score=boxscore.home.score,
                away_score=boxscore.away.score,
                commence_time=boxscore.commence_time,
            )
        )
    else:
        existing.home_score = boxscore.home.score
        existing.away_score = boxscore.away.score
        if existing.status != "final":
            existing.status = "final"


def _official_team_id(tricode: str) -> int:
    """查 NBA 官方 team_id（用已有的映射表）。"""
    info = TEAMS.get(tricode)
    if info:
        return int(info["team_id"])
    # 不在 30 队表里 —— 用稳定的哈希（不随进程变化）
    import hashlib

    digest = hashlib.sha256(tricode.encode()).hexdigest()
    return int(digest[:10], 16) % 10_000_000_000


if __name__ == "__main__":
    raise SystemExit(main())
