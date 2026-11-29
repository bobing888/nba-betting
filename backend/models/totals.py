"""大小分盘口模型 —— 本项目的核心资产。

## 两张表的分工

| 表 | 内容 | 用途 |
|---|---|---|
| `total_line` | **已结束比赛**的完整开盘→收盘轨迹 | 回测、CLV 分析 |
| `odds_snapshot` | **进行中/未来比赛**的实时归档（append-only） | 每日推荐、未来回测 |

## 为什么分开

`total_line` 的数据来自 theoddsgap / Kaggle —— 已经是「历史终局」形态，
每行带 open 和 close 两侧价格。回测直接用它。

`odds_snapshot` 是我们自己每次轮询插一行，**只增不改**。
这样才能算出「盘口移动轨迹」和「市场共识漂移速度」。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base
from backend.models.types import UtcDateTime


class TotalLine(Base):
    """一条大小分盘口线（某公司某条线的 over 或 under 侧）。

    一场比赛的完整盘口形态 = N 家公司 × M 条线 × 2 侧。
    """

    __tablename__ = "total_line"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 存 NBA 官方 game_id（映射后）。映射不上的行不入库。
    game_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("game.game_id"), nullable=False, index=True
    )
    # 数据来源：theoddsgap / kaggle / espn_core / self
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    # 源数据自己的 id，保留以便回溯映射
    source_ref: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    book: Mapped[str] = mapped_column(String(40), nullable=False, index=True)

    # 盘口线，如 218.5
    line: Mapped[float] = mapped_column(Float, nullable=False)

    # 只做 over/under —— 硬约束，防止混入让分盘
    side: Mapped[str] = mapped_column(String(10), nullable=False)

    # 开盘（美式赔率，如 -108）
    open_odds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    open_ts: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), nullable=True)
    # 收盘
    close_odds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    close_ts: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), nullable=True)
    # 概率点移动（theoddsgap 的 movement_pp）
    movement_pp: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Pinnacle 锐盘开盘基准 —— 判断「真开盘」用它，比 earliest_* 可靠
    pinnacle_open_line: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    pinnacle_open_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    pinnacle_open_ts: Mapped[Optional[datetime]] = mapped_column(
        UtcDateTime(), nullable=True
    )
    # 收盘是否为最优价
    close_best_flag: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    __table_args__ = (
        CheckConstraint(
            "side IN ('over', 'under')",
            name="ck_total_line_side",
        ),
        UniqueConstraint(
            "game_id", "source", "book", "line", "side",
            name="uq_total_line_game_source_book_line_side",
        ),
        Index("ix_total_line_game_book", "game_id", "book"),
        Index("ix_total_line_source_ref", "source", "source_ref"),
    )

    def __repr__(self) -> str:
        return (
            f"<TotalLine {self.game_id} {self.book} {self.side} {self.line} "
            f"open={self.open_odds} close={self.close_odds}>"
        )


class SpreadLine(Base):
    """一条让分盘口线 —— **只作信号，不作下注标的**。

    ## 为什么单独一张表

    `total_line` 有硬约束「只做 over/under，防止混入让分盘」。
    本项目仍然**只下注大小分** —— 让分盘进来只是为了算一个信号：

    > `open_favorite_margin`（开盘主队让分）
    > → 主队大热门 → 第三节碾压 → 垃圾时间刷分 → 总分超预期
    > → 而收盘线没给这个机制定价（热门组收盘 over 概率几乎正好 50%）

    实测（2025-26 全赛季 1,315 场）：开盘主队让分 ≥ +6 的 213 场，
    实际 Over 命中率 56.81% vs 市场收盘概率 49.98% → edge +6.83%，
    逐月 ROI 6/7 为正。

    混进 `total_line` 会破坏那张表的语义（`line` 含义相反：
    总分线 225.5 vs 让分线 -6.5），所以独立成表。

    ## line 方向

    存**主队视角**：`line = -6.5` 表示主队让 6.5 分（主队热门）。
    `home_favorite_margin = -line`（正 = 主队热门）。
    """

    __tablename__ = "spread_line"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # 存 NBA 官方 game_id（映射后）。映射不上的行不入库。
    game_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("game.game_id"), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    source_ref: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    book: Mapped[str] = mapped_column(String(40), nullable=False, index=True)

    # 让分线（主队视角）：-6.5 = 主队让 6.5 分
    line: Mapped[float] = mapped_column(Float, nullable=False)
    # "home" | "away" —— 该行的 side 是谁的视角（两条线各存一行）
    side: Mapped[str] = mapped_column(String(10), nullable=False)

    open_odds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    open_ts: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), nullable=True)
    close_odds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    close_ts: Mapped[Optional[datetime]] = mapped_column(UtcDateTime(), nullable=True)
    movement_pp: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "game_id", "source", "book", "line", "side",
            name="uq_spread_line_game_source_book_line_side",
        ),
        Index("ix_spread_line_game_book", "game_id", "book"),
        Index("ix_spread_line_source_ref", "source", "source_ref"),
    )

    @property
    def home_favorite_margin(self) -> float:
        """主队热门程度（分）。正 = 主队让分，负 = 客队让分。"""
        return -self.line

    def __repr__(self) -> str:
        return (
            f"<SpreadLine {self.game_id} {self.book} {self.side} {self.line} "
            f"open={self.open_odds} close={self.close_odds}>"
        )


class OddsSnapshot(Base):
    """实时盘口快照（append-only 时间序列）。

    每次轮询插**新行**，绝不做 UPDATE —— 这样才能回放盘口移动轨迹。
    """

    __tablename__ = "odds_snapshot"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("game.game_id"), nullable=False, index=True
    )
    # 采集时刻（aware UTC）
    captured_at: Mapped[datetime] = mapped_column(
        UtcDateTime(), nullable=False, index=True
    )
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    book: Mapped[str] = mapped_column(String(40), nullable=False, index=True)

    # 当前盘口线
    line: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # 开盘线
    opening_line: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # 当前赔率（十进制）
    odds: Mapped[float] = mapped_column(Float, nullable=False)
    # 开盘赔率（十进制）
    opening_odds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    # up / down —— 相对开盘的方向
    trend: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "game_id", "book", "captured_at",
            name="uq_odds_snapshot_game_book_captured_at",
        ),
        Index("ix_odds_snapshot_game_captured", "game_id", "captured_at"),
    )

    def __repr__(self) -> str:
        return (
            f"<OddsSnapshot {self.game_id} {self.book} {self.line} "
            f"@{self.odds} {self.captured_at}>"
        )
