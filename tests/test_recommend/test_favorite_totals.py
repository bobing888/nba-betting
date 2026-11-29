"""「主队大热门 → Over」筛选器。

## 这条 edge 的实证依据

2026-11-28，用 2025-26 全赛季 1,315 场（Kaggle fixture）实测：

| 开盘主队让分 | n | 实际 Over 命中率 | 市场收盘概率 | edge | 单位注 ROI |
|---|---|---|---|---|---|
| ≥ +4 | 313 | 55.3% | — | — | — |
| ≥ +5 | 254 | 56.69% | 49.98% | +6.71% | — |
| ≥ +6 | 213 | 56.81% | 49.98% | +6.83% | +13.66% |
| ≥ +7 | 175 | 58.29% | 50.00% | +8.28% | — |
| ≥ +8 | 134 | 58.96% | 49.97% | +8.98% | — |

逐月 ROI 6/7 为正（唯一负的是 2026-01，-29%）。
控制月份效应后仍显著（t = 3.22，Cohen's d = 0.24）。

## 机制

主队大热门 → 第三节碾压 → 垃圾时间刷分 → 总分超预期，
而**收盘线完全没给这个机制定价**（热门组收盘 over 概率几乎正好 50%）。

主客不对称：客队大热门组效应为 -1.07（方向相反）。

## 防前视

必须用**开盘**让分（`open_ts` 时刻的线）——
收盘后才知道就等于用结果下注。
"""

from __future__ import annotations

import math

from backend.recommend.favorite_totals import select_favorite_totals


def _game(game_id="g1", margin=6.5, close_total=225.0, close_prob=0.5, open_total=224.0):
    return {
        "game_id": game_id,
        "home": "BOS",
        "away": "LAL",
        "open_favorite_margin": margin,
        "close_total": close_total,
        "close_over_prob": close_prob,
        "open_total": open_total,
    }


class TestSelectFavoriteTotals:
    def test_picks_over_when_home_is_big_favorite(self) -> None:
        """主队让分 ≥ +6 → 推 Over。"""
        picks = select_favorite_totals([_game()])
        assert len(picks) == 1
        assert picks[0].side == "over"
        assert picks[0].favorite_margin == 6.5
        assert picks[0].line == 225.0

    def test_skips_when_margin_below_threshold(self) -> None:
        """让分不够 → 不推。"""
        assert select_favorite_totals([_game(margin=3.5)]) == []

    def test_skips_when_margin_is_negative(self) -> None:
        """客队热门（负 margin）→ 不推（效应方向相反）。"""
        assert select_favorite_totals([_game(margin=-8.0)]) == []

    def test_skips_when_market_already_priced_in_big_total(self) -> None:
        """市场收盘概率已看好大分 → edge 被定价掉 → 不推。

        实测热门组收盘 over 概率几乎正好 50%；
        若已经到 58%+，说明市场给这个机制定价了。
        """
        assert select_favorite_totals([_game(close_prob=0.62)]) == []
        assert len(select_favorite_totals([_game(close_prob=0.52)])) == 1

    def test_skips_when_no_close_line(self) -> None:
        """没有收盘线 → 无从下注。"""
        g = _game()
        g["close_total"] = None
        assert select_favorite_totals([g]) == []

    def test_skips_when_no_margin(self) -> None:
        """没有让分数据 → 不推（不能靠猜）。"""
        g = _game()
        g["open_favorite_margin"] = None
        assert select_favorite_totals([g]) == []

    def test_reason_mentions_mechanism(self) -> None:
        """推荐理由要写清机制，便于事后复盘。"""
        picks = select_favorite_totals([_game()])
        assert "让分" in picks[0].reason
        assert "225" in picks[0].reason

    def test_custom_threshold(self) -> None:
        """门槛可调（+5 更宽松，+8 更严）。"""
        assert len(select_favorite_totals([_game(margin=5.5)], min_margin=5.0)) == 1
        assert select_favorite_totals([_game(margin=5.5)], min_margin=6.0) == []

    def test_multiple_picks_sorted_by_margin_desc(self) -> None:
        """多场时按让分幅度降序（幅度越大 edge 越强）。"""
        picks = select_favorite_totals(
            [
                _game("g1", margin=6.5),
                _game("g2", margin=9.5),
                _game("g3", margin=7.5),
            ]
        )
        assert [p.favorite_margin for p in picks] == [9.5, 7.5, 6.5]

    def test_open_line_recorded_when_present(self) -> None:
        """开盘线要记下来（复盘「开盘 vs 收盘」用）。"""
        picks = select_favorite_totals([_game(open_total=220.5)])
        assert picks[0].open_line == 220.5
        assert not math.isnan(picks[0].open_line)

    def test_missing_open_line_yields_nan_not_crash(self) -> None:
        g = _game()
        g["open_total"] = None
        picks = select_favorite_totals([g])
        assert len(picks) == 1
        assert math.isnan(picks[0].open_line)
