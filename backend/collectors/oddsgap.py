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
