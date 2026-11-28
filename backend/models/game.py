"""比赛与球队模型。

## game_id 的来源与含义

本项目里有**两套** game_id，必须分清：

| 体系 | 格式 | 来源 | 本项目字段 |
|---|---|---|---|
| NBA 官方 | `0022600123` | NBA CDN / stats.nba.com | `Game.game_id`（主键） |
| theoddsgap | `nba-2026-10-20-bostonceltics-detroitpistons` | theoddsgap CSV | `TotalLine.game_id`（映射后） |

`TotalLine.game_id` 存的是**NBA 官方 ID**。映射逻辑在 TASK 8（历史回填）。
theoddsgap 自己的 id 保留在 `TotalLine.source_ref` 里，便于回溯。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Optional

from sqlalchemy import Date, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.models.base import Base
from backend.models.types import UtcDateTime


class Team(Base):
    """NBA 球队（30 队）。

    `team_id` 用 NBA 官方的稳定 ID（如 1610612737 = Celtics），
    不是易变的 tricode —— tricode 虽然短但可能改。
    """

    __tablename__ = "team"

    team_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    tricode: Mapped[str] = mapped_column(String(3), unique=True, nullable=False, index=True)
    city: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    conference: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)

    def __repr__(self) -> str:
        return f"<Team {self.tricode} {self.city} {self.name}>"


class Game(Base):
    """一场比赛一行。"""

    __tablename__ = "game"

    # NBA 官方 game_id，如 0022600123
    game_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    season: Mapped[str] = mapped_column(String(10), nullable=False, index=True)
    # 比赛日期按 ET 计算（见 core/timeutil.game_date_et）
    game_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    home_team_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("team.team_id"), nullable=False, index=True
    )
    away_team_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("team.team_id"), nullable=False, index=True
    )
    home_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    away_score: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # scheduled / live / final
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="scheduled")
    # 开赛时刻（aware UTC）
    commence_time: Mapped[Optional[datetime]] = mapped_column(
        UtcDateTime(), nullable=True
    )
    # 分节比分（JSON 字符串），用于剧本分析
    periods_json: Mapped[Optional[str]] = mapped_column(String, nullable=True)

    home_team: Mapped[Team] = relationship(foreign_keys=[home_team_id], lazy="joined")
    away_team: Mapped[Team] = relationship(foreign_keys=[away_team_id], lazy="joined")

    __table_args__ = (
        Index("ix_game_date_status", "game_date", "status"),
        Index("ix_game_season_date", "season", "game_date"),
    )

    def __repr__(self) -> str:
        return f"<Game {self.game_id} {self.away_team_id}@>{self.home_team_id} {self.status}>"

    @property
    def is_final(self) -> bool:
        return self.status == "final"
