"""球员与球员单场表现模型。

`PlayerGameStat` 是**历史训练数据的核心表** —— 球队/球员近况特征全部从它算出来。
NBA 球员固定（不像 NFL 选秀），所以这个表能积累出长期可用的训练集。
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.models.base import Base


class Player(Base):
    """球员。

    `person_id` 用 NBA 官方 personId（如 1628369 = Jayson Tatum），跨赛季稳定。
    """

    __tablename__ = "player"

    person_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    first_name: Mapped[str] = mapped_column(String(50), nullable=False)
    last_name: Mapped[str] = mapped_column(String(50), nullable=False)
    team_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("team.team_id"), nullable=True, index=True
    )

    def __repr__(self) -> str:
        return f"<Player {self.person_id} {self.first_name} {self.last_name}>"


class PlayerGameStat(Base):
    """球员单场表现。

    字段来自 NBA CDN boxscore（实测 33 个统计字段，这里保留建模需要的部分）。

    **剧本相关字段**（points_in_paint / points_second_chance / points_fast_break /
    rebounds_offensive）用于 ScriptModel —— 判断比赛节奏和风格。
    """

    __tablename__ = "player_game_stat"

    game_id: Mapped[str] = mapped_column(
        String(20), ForeignKey("game.game_id"), primary_key=True
    )
    person_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("player.person_id"), primary_key=True
    )
    # 该场比赛这支球员代表的球队 —— **必须有**：
    # 没有它就无法把一场比赛的球员拆成主客两队，算不出
    # 「本队上场分钟」「本队得分集中度」这类球队级球员特征。
    # 注意：不能靠 `player.team_id` 反推 —— 球员转会后那会变，
    # 用旧比赛的 boxscore 回填就会把历史归属搞错。
    team_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("team.team_id"), nullable=True, index=True
    )

    minutes: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    points: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    field_goals_attempted: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    field_goals_made: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    three_pointers_attempted: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    three_pointers_made: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    free_throws_attempted: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    free_throws_made: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    assists: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rebounds_total: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    rebounds_offensive: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    turnovers: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    steals: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    blocks: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    plus_minus: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    starter: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # 剧本特征
    points_in_paint: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    points_second_chance: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    points_fast_break: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)

    player: Mapped[Player] = relationship(lazy="joined")

    __table_args__ = (Index("ix_pgs_person_game", "person_id", "game_id"),)

    def __repr__(self) -> str:
        return f"<PlayerGameStat {self.game_id} p{self.person_id} {self.points}pts>"
