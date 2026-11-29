"""TheOddsGap 采集器 —— 大小分盘口主源。

## 为什么是它

用户的核心盘口是大小分（Totals）。免费源里只有它同时满足：

| 需求 | theoddsgap |
|---|---|
| 免费、免注册、免 Key | ✅ `https://theoddsgap.com/api/odds-history.csv?sport=basketball_nba` |
| over + under 双侧 | ✅ 各 3,757 行，完全对称 |
| 开盘价 + 时间戳 | ✅ `earliest_american_odds` + `earliest_ts` |
| 收盘价 | ✅ `close_american_odds` + `close_ts` |
| 盘口移动 | ✅ `movement_pp`（概率点） |
| **Pinnacle 锐盘开盘基准** | ✅ `pinn_open_line` / `pinn_open_price` / `pinn_open_ts` |
| 多博彩公司 | ✅ 20 家 |

## 关键认知：`earliest_*` 不等于市场第一口价

官方文档明确：`*_open` 是**我们最早抓到的价**，不一定是市场开盘价。

实测证据（7514 行 total 数据）：
```
pinn_open_ts  = 每场比赛一个值，共 12 个不同的时刻   <- 该场内所有 book 共享
earliest_ts   = 每家博彩公司各自被我们抓到的第一刻，各家不同
```
与 earliest_ts 的差距是**天级**：实测范围 **-23.2 ~ +71.8 天**（中位数 -0.6 天），
其中 Pinnacle 晚于 earliest_ts 的占 88%。

所以「开盘线分析」必须用 `pinn_open_*` 做基准：
- 同场内 Pinnacle 的开盘时刻对 20 家公司**统一** → 可以当横跨公司的基准
- `earliest_*` 各家不同 → 拿它当开盘价会把「我们开始抓之后的市场反应」
  误当成「开盘到收盘的漂移」

## CSV 列（实测）

```
sport, away, home, commence_time, market, side, line, book,
earliest_ts, earliest_american_odds, close_ts, close_american_odds,
movement_pp, close_best_flag, marks, pinn_open_state,
pinn_open_line, pinn_open_price, pinn_open_ts, game_id
```

`market` 三种：`ml`(1718) / `spread`(5596) / `total`(7514)。
**只取 `total`** —— 不做让分（用户决策）。
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

from backend.collectors.http import HttpClient
from backend.core.logging import get_logger
from backend.core.timeutil import optional_parse_iso

logger = get_logger(__name__)

CSV_URL = "https://theoddsgap.com/api/odds-history.csv"


@dataclass(frozen=True)
class TotalLineRow:
    """一条大小分盘口记录（某公司某条线的 over 或 under 侧）。

    注意 `game_id` 是 **theoddsgap 自己的 id**
    （`nba-2026-10-20-bostonceltics-detroitpistons`），
    到 NBA 官方 game_id 的映射在 `collectors/backfill.py`（TASK 8）。
    """

    source: str
    source_ref: str
    book: str
    line: float
    side: str  # "over" | "under"
    open_odds: Optional[float]
    open_ts: Optional[datetime]
    close_odds: Optional[float]
    close_ts: Optional[datetime]
    movement_pp: Optional[float]
    close_best_flag: bool
    pinnacle_open_line: Optional[float]
    pinnacle_open_price: Optional[float]
    pinnacle_open_ts: Optional[datetime]
    away: str
    home: str
    commence_time: Optional[datetime]


def _opt_float(value: Any) -> Optional[float]:
    """空串 -> None；否则转 float。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _flag(value: Any) -> bool:
    """CSV 的标志位是 '1'/'0' 字符串。"""
    if value is None:
        return False
    text = str(value).strip().lower()
    return text in ("1", "true", "yes")


@dataclass(frozen=True)
class SpreadLineRow:
    """一条让分盘口记录（某公司某条线的 home 或 away 侧）。

    ## 让分线方向

    theoddsgap 的 `line` 是**主队视角**：
    - `line = -6.5` -> 主队让 6.5 分（主队是热门）
    - `line = +6.5` -> 客队让 6.5 分（主队是受让方）

    所以 `home_favorite_margin = -line`：
    正数 = 主队热门，负数 = 客队热门。

    ## 为什么采集让分

    「主队大热门 -> 总分被低估」的 edge（2026-11-28 实测，
    开盘让分 ≥ +6 组：实际 Over 命中率 56.81% vs 市场收盘概率 49.98%，
    edge +6.83%，逐月 6/7 为正）。

    机制：主队大热门 -> 第三节碾压 -> 垃圾时间刷分 -> 总分超预期，
    而收盘线没给这个机制定价。

    ★ 必须用**开盘**让分（`earliest_ts` 时刻）—— 收盘后才知道就没意义了。
    """

    source: str
    source_ref: str
    book: str
    line: float
    side: str  # "home" | "away"
    open_odds: Optional[float]
    open_ts: Optional[datetime]
    close_odds: Optional[float]
    close_ts: Optional[datetime]
    movement_pp: Optional[float]
    close_best_flag: bool
    away: str
    home: str
    commence_time: Optional[datetime]
    game_id: str

    @property
    def home_favorite_margin(self) -> float:
        """主队热门程度（分）。正 = 主队让分，负 = 客队让分。"""
        return -self.line


class OddsGapCollector:
    """TheOddsGap 大小分盘口采集器。"""

    name = "oddsgap"
    source = "theoddsgap"

    def __init__(self, http: Optional[HttpClient] = None, sport: str = "basketball_nba"):
        self.http = http or HttpClient()
        self.sport = sport

    def download(self) -> bytes:
        """下载 CSV 原始字节。"""
        return self.http.get_bytes(CSV_URL, params={"sport": self.sport})

    def parse(self, raw: bytes) -> list[TotalLineRow]:
        """解析 CSV -> TotalLineRow 列表（只保留 totals）。

        非 `total` 的行（ml / spread）直接丢弃 —— 本项目不做让分和胜负。
        """
        text = raw.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))

        rows: list[TotalLineRow] = []
        for record in reader:
            if (record.get("market") or "").strip() != "total":
                continue

            line = _opt_float(record.get("line"))
            if line is None:
                continue

            side = (record.get("side") or "").strip().lower()
            if side not in ("over", "under"):
                logger.debug("skipping unknown side %r", side)
                continue

            rows.append(
                TotalLineRow(
                    source=self.source,
                    source_ref=(record.get("game_id") or "").strip(),
                    book=(record.get("book") or "").strip(),
                    line=line,
                    side=side,
                    open_odds=_opt_float(record.get("earliest_american_odds")),
                    open_ts=optional_parse_iso(record.get("earliest_ts")),
                    close_odds=_opt_float(record.get("close_american_odds")),
                    close_ts=optional_parse_iso(record.get("close_ts")),
                    movement_pp=_opt_float(record.get("movement_pp")),
                    close_best_flag=_flag(record.get("close_best_flag")),
                    pinnacle_open_line=_opt_float(record.get("pinn_open_line")),
                    pinnacle_open_price=_opt_float(record.get("pinn_open_price")),
                    pinnacle_open_ts=optional_parse_iso(record.get("pinn_open_ts")),
                    away=(record.get("away") or "").strip(),
                    home=(record.get("home") or "").strip(),
                    commence_time=optional_parse_iso(record.get("commence_time")),
                )
            )

        return rows

    def parse_spreads(self, raw: bytes) -> list[SpreadLineRow]:
        """解析 CSV -> SpreadLineRow 列表（只保留 `spread` 市场）。

        与 `parse`（总分）分开：两者字段语义不同（`line` 含义相反），
        混在一起会让「主队让分」方向搞反。
        """
        text = raw.decode("utf-8-sig", errors="replace")
        reader = csv.DictReader(io.StringIO(text))

        rows: list[SpreadLineRow] = []
        for record in reader:
            if (record.get("market") or "").strip() != "spread":
                continue

            line = _opt_float(record.get("line"))
            if line is None:
                continue

            side = (record.get("side") or "").strip().lower()
            if side not in ("home", "away"):
                logger.debug("skipping unknown spread side %r", side)
                continue

            rows.append(
                SpreadLineRow(
                    source=self.source,
                    source_ref=(record.get("game_id") or "").strip(),
                    book=(record.get("book") or "").strip(),
                    line=line,
                    side=side,
                    open_odds=_opt_float(record.get("earliest_american_odds")),
                    open_ts=optional_parse_iso(record.get("earliest_ts")),
                    close_odds=_opt_float(record.get("close_american_odds")),
                    close_ts=optional_parse_iso(record.get("close_ts")),
                    movement_pp=_opt_float(record.get("movement_pp")),
                    close_best_flag=_flag(record.get("close_best_flag")),
                    away=(record.get("away") or "").strip(),
                    home=(record.get("home") or "").strip(),
                    commence_time=optional_parse_iso(record.get("commence_time")),
                    game_id=(record.get("game_id") or "").strip(),
                )
            )

        return rows

    def fetch_spreads(self) -> list[SpreadLineRow]:
        """下载并解析全部让分盘口。"""
        rows = self.parse_spreads(self.download())
        logger.info(
            "oddsgap: parsed %s spread lines across %s games",
            len(rows),
            len({r.source_ref for r in rows}),
        )
        return rows

    def fetch_totals(self) -> list[TotalLineRow]:
        """下载并解析全部大小分盘口。"""
        rows = self.parse(self.download())
        logger.info(
            "oddsgap: parsed %s total lines across %s games",
            len(rows), len({r.source_ref for r in rows}),
        )
        return rows

    def poll(self) -> dict[str, int]:
        """调度器接口。"""
        rows = self.fetch_totals()
        return {
            "total_lines": len(rows),
            "games": len({r.source_ref for r in rows}),
        }

    def snapshot_rows(self) -> list[dict]:
        """返回待写入 `odds_snapshot` 的行（调度器 `ArchiveScheduler` 接口）。

        ## 为什么需要这个方法

        `ArchiveScheduler._collect_rows` 优先找 `snapshot_rows()`，
        找不到才退回 `poll()` —— 而 `poll()` 只返回**计数**，
        于是调度器会写出 0 行（本地实测确认）。
        所以归档路径必须提供这个方法。

        ## 与 CLI `collect` 命令的关系

        两边共用同一套映射 + 共识聚合逻辑（`_build_game_id_mapper` /
        `_consensus_per_book` / `_tricode_from_full_name`），
        **不重造第二套实现** —— 见 AGENTS.md 规则 3「新旧并存」禁令。

        Returns:
            快照行列表（每行含 game_id / book / line / odds / opening_line ...）。
            映射不上 NBA 官方 game_id 的行直接跳过（外键约束要求官方 id）。
        """
        from backend.cli.commands import _build_game_id_mapper, _consensus_per_book
        from backend.collectors.backfill import _tricode_from_full_name
        from backend.core.timeutil import game_date_et

        rows = self.fetch_totals()
        if not rows:
            return []

        mapper = _build_game_id_mapper()

        mapped: list[dict] = []
        for row in rows:
            commence = row.commence_time
            if commence is None:
                continue

            matched = mapper.find(
                commence,
                game_date_et(commence),
                _tricode_from_full_name(row.away),
                _tricode_from_full_name(row.home),
            )
            if matched is None:
                continue

            mapped.append(
                {
                    "game_id": matched.game_id,
                    "book": row.book,
                    "line": row.line,
                    "opening_line": row.pinnacle_open_line,
                    "odds": row.close_odds,
                    "opening_odds": row.pinnacle_open_price,
                    "trend": None,
                    "source": self.source,
                }
            )

        # 每家公司每轮只留一行共识线（否则撞 UNIQUE 约束）
        return _consensus_per_book(mapped)
