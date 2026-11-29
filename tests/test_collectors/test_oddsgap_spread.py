"""让分盘口 —— 从 theoddsgap 的 `spread` 市场解析主队让分。

## 为什么需要

「主队大热门 → 总分被低估」这条 edge（2026-11-28 实测）：

| 开盘主队让分 | n | 实际 Over 命中率 | 市场收盘概率 | edge |
|---|---|---|---|---|
| ≥ +5 | 254 | 56.69% | 49.98% | +6.71% |
| ≥ +6 | 213 | 56.81% | 49.98% | +6.83% |
| ≥ +8 | 134 | 58.96% | 49.97% | +8.98% |

机制：主队大热门 → 第三节碾压 → 垃圾时间刷分 → 总分超预期，
而收盘线**完全没定价**（市场给热门组的 over 概率几乎正好 50%）。

关键约束：
- 必须用**开盘**让分（赛前可知）
- 主客**不对称**（客队大热门组效应为 -1.07，反向）

## CSV 格式

theoddsgap 的 `market` 列三种：`ml` / `spread` / `total`。
`spread` 市场的 `line` 是让分盘（如 -4.5），`side` 是 `home`/`away`。
"""

from __future__ import annotations

import pytest

from backend.collectors.oddsgap import OddsGapCollector

CSV_HEADER = (
    "sport,away,home,commence_time,market,side,line,book,"
    "earliest_ts,earliest_american_odds,close_ts,close_american_odds,"
    "movement_pp,close_best_flag,marks,pinn_open_state,"
    "pinn_open_line,pinn_open_price,pinn_open_ts,game_id"
)


def _csv(*rows: str) -> bytes:
    return ("\n".join([CSV_HEADER, *rows]) + "\n").encode("utf-8")


SPREAD_ROW = (
    "basketball_nba,Houston Rockets,Oklahoma City Thunder,"
    "2026-10-20T00:00:00Z,spread,home,-6.5,betmgm,"
    "2026-10-19T12:00:00Z,-110,2026-10-20T00:00:00Z,-110,"
    "0.0,false,,active,-6.5,-105,2026-10-19T12:00:00Z,"
    "nba-2026-10-20-houstonrockets-oklahomachithunder"
)

TOTAL_ROW = (
    "basketball_nba,Houston Rockets,Oklahoma City Thunder,"
    "2026-10-20T00:00:00Z,total,over,220.5,betmgm,"
    "2026-10-19T12:00:00Z,-110,2026-10-20T00:00:00Z,-110,"
    "0.0,false,,active,220.5,-105,2026-10-19T12:00:00Z,"
    "nba-2026-10-20-houstonrockets-oklahomachithunder"
)


class TestParseSpreads:
    def test_parses_spread_market_rows(self) -> None:
        """`market=spread` 的行要解析成 SpreadLineRow。"""
        collector = OddsGapCollector()
        rows = collector.parse_spreads(_csv(SPREAD_ROW))

        assert len(rows) == 1
        row = rows[0]
        assert row.line == -6.5
        assert row.side == "home"
        assert row.book == "betmgm"
        assert row.home == "Oklahoma City Thunder"
        assert row.away == "Houston Rockets"

    def test_ignores_total_and_ml_markets(self) -> None:
        """`total` / `ml` 的行不能混进让分结果。"""
        collector = OddsGapCollector()
        rows = collector.parse_spreads(_csv(SPREAD_ROW, TOTAL_ROW))

        assert len(rows) == 1
        assert rows[0].side == "home"

    def test_empty_input_returns_empty_list(self) -> None:
        collector = OddsGapCollector()
        assert collector.parse_spreads(_csv()) == []

    def test_home_favorite_margin_is_positive_for_underdog(self) -> None:
        """主队受让（line > 0，客队让分）时 margin 应为负。

        theoddsgap 的让分线是**主队视角**：
        `line = -6.5` 表示主队让 6.5 分（主队是热门）。
        所以 margin = -line。
        """
        collector = OddsGapCollector()
        rows = collector.parse_spreads(_csv(SPREAD_ROW))
        assert rows[0].home_favorite_margin == pytest.approx(6.5)

    def test_away_favorite_margin_is_negative(self) -> None:
        """客队让分时（line > 0），主队 margin 为负。"""
        row = (
            "basketball_nba,Houston Rockets,Oklahoma City Thunder,"
            "2026-10-20T00:00:00Z,spread,home,6.5,betmgm,"
            "2026-10-19T12:00:00Z,-110,2026-10-20T00:00:00Z,-110,"
            "0.0,false,,active,6.5,-105,2026-10-19T12:00:00Z,"
            "nba-2026-10-20-houstonrockets-oklahomachithunder"
        )
        collector = OddsGapCollector()
        rows = collector.parse_spreads(_csv(row))
        assert rows[0].home_favorite_margin == pytest.approx(-6.5)
