"""让分盘口落库器 —— 把 theoddsgap 的 `spread` 市场写进 `spread_line` 表。

## 为什么需要它

「主队大热门 → Over」这条 edge（2026-11-28 实测，2025-26 全赛季 1,315 场）：

| 开盘主队让分 | n | 实际 Over 命中率 | 市场收盘概率 | edge |
|---|---|---|---|---|
| ≥ +5 | 254 | 56.69% | 49.98% | +6.71% |
| ≥ +6 | 213 | 56.81% | 49.98% | +6.83% |
| ≥ +8 | 134 | 58.96% | 49.97% | +8.98% |

机制：主队大热门 → 第三节碾压 → 垃圾时间刷分 → 总分超预期，
而**收盘线完全没给这个机制定价**（热门组收盘 over 概率几乎正好 50%）。

这条 edge 的输入是**开盘让分**，所以必须落库并保留开盘时刻。

## 关键设计

1. **幂等**：唯一键 `(game_id, source, book, line, side)`，
   重复落库不产生重复行。补数据要能反复跑。

2. **未知比赛直接跳过**：`spread_line.game_id` 有外键指向 `game`。
   比赛还没入库时不能硬写（会 FOREIGN KEY 失败），也不能整批中断 ——
   跳过并计数。

3. **共识用众数**：多家公司可能给不同的让分幅度，
   取出现次数最多的那个（同 `total_line` 的共识口径）。
   只取主队侧（`side == "home"`）—— theoddsgap 同一场有 home/away 两侧行，
   `line` 互为相反数，混算会把正负号搞乱。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.collectors.nba_teams import (
    parse_game_id_slug,
    tricode_from_full_name,
)
from backend.collectors.oddsgap import SpreadLineRow
from backend.core.logging import get_logger
from backend.core.timeutil import game_date_et
from backend.models.game import Game, Team
from backend.models.totals import SpreadLine

logger = get_logger(__name__)


def _looks_like_official_id(game_id: str) -> bool:
    """判断是否 NBA 官方 game_id。

    官方 id 形如 `0022600001`（10 位纯数字，以 `00226` 开头 = 26 赛季）。
    theoddsgap 的 slug 形如 `nba-2026-10-20-bos-lal` —— 含字母和连字符。
    """
    return len(game_id) == 10 and game_id.isdigit() and game_id.startswith("00226")


@dataclass
class SpreadStoreResult:
    """一次落库的结果统计。"""

    written: int = 0
    skipped_unknown_game: int = 0
    skipped_duplicate: int = 0


class SpreadStore:
    """让分盘口落库器。"""

    def __init__(self, session: Session):
        self.session = session

    def store(self, rows: list[SpreadLineRow]) -> SpreadStoreResult:
        """把让分盘口写入 `spread_line` 表。

        Args:
            rows: `OddsGapCollector.parse_spreads` 的结果。

        Returns:
            落库统计（写入数 / 跳过数）。
        """
        result = SpreadStoreResult()

        for row in rows:
            game = self._resolve_game(row)
            if game is None:
                # theoddsgap 的 game_id 是 slug，不是 NBA 官方 id；
                # 靠队名 + 日期找不到对应比赛时不能硬写（会 FOREIGN KEY 失败），
                # 也不能整批中断 —— 跳过并计数。
                result.skipped_unknown_game += 1
                continue

            existing = self.session.execute(
                select(SpreadLine).where(
                    SpreadLine.game_id == game.game_id,
                    SpreadLine.source == row.source,
                    SpreadLine.book == row.book,
                    SpreadLine.line == row.line,
                    SpreadLine.side == row.side,
                )
            ).scalars().first()

            if existing is not None:
                result.skipped_duplicate += 1
                continue

            self.session.add(
                SpreadLine(
                    # 用**官方** game_id（外键指向 game.game_id）——
                    # row.game_id 是 theoddsgap 的 slug，不能直接写。
                    game_id=game.game_id,
                    source=row.source,
                    source_ref=row.source_ref or None,
                    book=row.book,
                    line=row.line,
                    side=row.side,
                    open_odds=row.open_odds,
                    open_ts=row.open_ts,
                    close_odds=row.close_odds,
                    close_ts=row.close_ts,
                    movement_pp=row.movement_pp,
                )
            )
            result.written += 1

        self.session.flush()
        return result

    def _resolve_game(self, row: SpreadLineRow) -> Optional[Game]:
        """找到这行让分对应的 NBA 官方比赛。

        ## 三级解析

        1. `row.game_id` 已经是官方 id（回填时已映射）-> 直接取
        2. `row.source_ref` 的 slug 里含队名 -> 靠 slug 解析主客队 + 日期匹配
           （slug 顺序是 [客队, 主队]，实测与官方赛程一致）
        3. fallback：`home` / `away` 字段（队全名）+ 日期

        返回 None 表示找不到（该行跳过）。
        """
        # 1. 已经是官方 id（回填时已映射）-> 直接取。
        #    官方 id 形如 `0022600001`（10 位数字）；
        #    theoddsgap 的 slug 形如 `nba-2026-10-20-bos-lal`。
        if _looks_like_official_id(row.game_id):
            direct = self.session.get(Game, row.game_id)
            if direct is not None:
                return direct

        if row.commence_time is None:
            return None

        game_date = game_date_et(row.commence_time)

        # 2. slug 解析（优先 —— 队名顺序明确）
        slug_home, slug_away = parse_game_id_slug(row.source_ref or "")
        if slug_home and slug_away:
            game = self._find_game(game_date, slug_home, slug_away)
            if game is not None:
                return game

        # 3. fallback：队全名
        away = tricode_from_full_name(row.away)
        home = tricode_from_full_name(row.home)
        if not home or not away:
            return None
        return self._find_game(game_date, home, away)

    def _find_game(
        self,
        game_date: date,
        home_tricode: str,
        away_tricode: str,
    ) -> Optional[Game]:
        """按日期 + 主客队找比赛。

        主客都要对上 —— 同一天同一对队可能打两场（rare），
        但主队相同、客队不同的情况很常见，只查主队会匹配错。
        """
        teams = {
            t.tricode: t.team_id
            for t in self.session.execute(select(Team)).scalars()
        }
        home_id = teams.get(home_tricode)
        away_id = teams.get(away_tricode)
        if home_id is None or away_id is None:
            return None

        return self.session.execute(
            select(Game).where(
                Game.game_date == game_date,
                Game.home_team_id == home_id,
                Game.away_team_id == away_id,
            )
        ).scalars().first()

    def open_favorite_margin(self, game_id: str) -> Optional[float]:
        """读某场的**开盘**主队让分（正 = 主队热门）。

        ## 口径

        - 只取 `side == "home"` 的行（主队视角）
        - 只取**开盘**的线 —— 收盘让分是赛后信息
        - 多家公司时取众数（共识让分幅度）

        Args:
            game_id: NBA 官方 game_id。

        Returns:
            主队热门程度（分）；无数据返回 None。
        """
        rows = self.session.execute(
            select(SpreadLine.line).where(
                SpreadLine.game_id == game_id,
                SpreadLine.side == "home",
            )
        ).scalars().all()

        lines = [float(line) for line in rows]
        if not lines:
            return None

        # 共识：出现次数最多的让分线（并列时取绝对值大的 —— 更明确的强弱）
        counter = Counter(lines)
        consensus = min(
            counter.items(),
            key=lambda kv: (-kv[1], -abs(kv[0]), kv[0]),
        )[0]

        return -consensus
