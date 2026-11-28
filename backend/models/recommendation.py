"""推荐结果模型。

落库的目的是**可追溯**：每天推了什么、当时的盘口和模型输出是什么，
都要能回查。否则事后复盘「为什么那天推荐了大分」就无从下手。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.models.base import Base
from backend.models.types import UtcDateTime


class Recommendation(Base):
    """一条推荐（或一条被否决的候选）。

    **被否决的候选也要存** —— 记录「为什么没买」和「买了会怎样」，
    这样才能回头评估门槛设得合不合理。
    """

    __tablename__ = "recommendation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("game.game_id"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime(), nullable=False, index=True
    )

    # ── 模型输出 ──
    model_total: Mapped[float] = mapped_column(Float, nullable=False)
    p10: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    p25: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    p50: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    p75: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    p90: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # ── 市场 ──
    consensus_line: Mapped[float] = mapped_column(Float, nullable=False)
    # 去水后的市场概率（over 侧）
    no_vig_over_prob: Mapped[float] = mapped_column(Float, nullable=False)
    no_vig_under_prob: Mapped[float] = mapped_column(Float, nullable=False)
    # 模型对该侧的隐含概率
    implied_prob: Mapped[float] = mapped_column(Float, nullable=False)
    book: Mapped[str] = mapped_column(String(40), nullable=False)
    # 推荐的那条线
    line: Mapped[float] = mapped_column(Float, nullable=False)
    # 推荐的那一侧
    side: Mapped[str] = mapped_column(String(10), nullable=False)
    # 十进制赔率
    odds: Mapped[float] = mapped_column(Float, nullable=False)

    # ── 评估 ──
    edge: Mapped[float] = mapped_column(Float, nullable=False)
    ev: Mapped[float] = mapped_column(Float, nullable=False)
    value_score: Mapped[float] = mapped_column(Float, nullable=False)
    # bet / pass
    decision: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)

    # ── AI 理由（可选）──
    llm_narrative: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "side IN ('over', 'under')",
            name="ck_recommendation_side",
        ),
        CheckConstraint(
            "decision IN ('bet', 'pass')",
            name="ck_recommendation_decision",
        ),
        Index("ix_recommendation_created_decision", "created_at", "decision"),
    )

    def __repr__(self) -> str:
        return (
            f"<Recommendation {self.game_id} {self.side} {self.line} "
            f"ev={self.ev:.4f} {self.decision}>"
        )
