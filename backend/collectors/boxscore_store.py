"""BoxScore 落库器 —— 把 NBA CDN 的 boxscore 写进 player / player_game_stat 表。

## 为什么需要它

`NbaCdnCollector` 已经能**解析** boxscore（实测：主客各 14 名球员 +
41 项球队统计），但**没人把结果落库** —— `player` 和 `player_game_stat`
两张表一直是空的。于是：

- 球员近况特征（滚动得分/效率/出勤）**无米下锅**
- `PlayerGameStat` 是设计文档里明说的「历史训练数据的核心表」，
  空着就等于整个球员层没法用

## 关键设计

1. **幂等**：主键 `(game_id, person_id)`，重复落库不产生重复行。
   补数据要能反复跑。

2. **未知比赛直接跳过**：`player_game_stat.game_id` 有外键指向 `game`。
   比赛还没入库时不能硬写（会 FOREIGN KEY 失败），也不能整批中断 ——
   跳过并计数，让调用方知道漏了什么。

3. **不覆盖球员的 team_id**：球员转会后 team_id 会变，
   用某一场旧比赛的 boxscore 回填**不应该**改写他当前的归属。
   只在球员不存在时创建。

4. **顺带回填比分**：boxscore 是最权威的比分源，
   落库时顺手补上 `game.home_score / away_score`。

5. **DNP 球员跳过**：没上场（无 `statistics`）的球员不进表 ——
   没有 minutes 的记录对「近况」特征是噪声。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.collectors.base import BoxScore
from backend.core.logging import get_logger
from backend.models.game import Game
from backend.models.player import Player, PlayerGameStat

logger = get_logger(__name__)


@dataclass
class BoxScoreStoreResult:
    """一次落库的结果统计。"""

    players_written: int = 0
    game_stats_written: int = 0
    skipped_unknown_game: int = 0
    skipped_dnp: int = 0
    created_players: list[int] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "players_written": self.players_written,
            "game_stats_written": self.game_stats_written,
            "skipped_unknown_game": self.skipped_unknown_game,
            "skipped_dnp": self.skipped_dnp,
            "created_players": len(self.created_players),
        }


class BoxScoreStore:
    """把 boxscore 写进 DB。

    用法::

        with factory() as session:
            result = BoxScoreStore(session).store(boxscore)
            session.commit()
    """

    def __init__(self, session: Session):
        self.session = session

    def store(self, boxscore: BoxScore) -> BoxScoreStoreResult:
        """落库一场 boxscore。

        Args:
            boxscore: 已解析的 boxscore。

        Returns:
            落库统计。
        """
        result = BoxScoreStoreResult()

        game = self.session.execute(
            select(Game).where(Game.game_id == boxscore.game_id)
        ).scalar_one_or_none()

        if game is None:
            # 比赛还没入库 —— 外键会失败，跳过（不整批中断）
            result.skipped_unknown_game = 1
            logger.warning("skip boxscore for unknown game %s", boxscore.game_id)
            return result

        # 比分回填（boxscore 是最权威的比分源）
        self._fill_scores(game, boxscore)

        # 主客队的 team_id 以 boxscore 为准 —— 不用 stat.team_id，
        # 因为那是采集时抓的快照，而 game 表里的主客才是「这场谁主场」
        for stat in boxscore.home_players:
            self._store_player(stat, result)
            self._store_game_stat(
                game.game_id, stat, boxscore.home.team_id, result
            )

        for stat in boxscore.away_players:
            self._store_player(stat, result)
            self._store_game_stat(
                game.game_id, stat, boxscore.away.team_id, result
            )

        return result

    # ── 内部 ──────────────────────────────────────────────

    def _fill_scores(self, game: Game, boxscore: BoxScore) -> None:
        """用 boxscore 回填比分（只在原值为空时写）。"""
        if game.home_score is None:
            game.home_score = boxscore.home.score
        if game.away_score is None:
            game.away_score = boxscore.away.score
        if game.status == "scheduled" and boxscore.status == "final":
            game.status = "final"

    def _store_player(self, stat, result: BoxScoreStoreResult) -> None:
        """确保 player 行存在。

        **不覆盖已有球员的 team_id** —— 用旧比赛的 boxscore 回填时，
        球员可能已经转会，覆盖会把历史归属搞错。
        """
        existing = self.session.execute(
            select(Player).where(Player.person_id == stat.person_id)
        ).scalar_one_or_none()

        if existing is not None:
            result.players_written += 1
            return

        self.session.add(
            Player(
                person_id=stat.person_id,
                first_name=stat.first_name,
                last_name=stat.last_name,
                team_id=stat.team_id,
            )
        )
        result.players_written += 1
        result.created_players.append(stat.person_id)

    def _store_game_stat(
        self,
        game_id: str,
        stat,
        team_id: Optional[int],
        result: BoxScoreStoreResult,
    ) -> None:
        """写 player_game_stat（幂等）。

        **DNP（未上场）球员跳过**：NBA 的 boxscore 会给没上场的球员也挂一个
        空 `statistics`（minutes=0, points=0）。实测一场 28 人的比赛里
        有 6 个这种行。

        留着它们对「近况」特征是纯噪声 —— 一个赛季只打 5 场的替补，
        混进 20 场 DNP 会把他的滚动均值算错。所以按 minutes 过滤掉。
        """
        if not stat.minutes or stat.minutes <= 0:
            result.skipped_dnp += 1
            return

        existing = self.session.execute(
            select(PlayerGameStat).where(
                PlayerGameStat.game_id == game_id,
                PlayerGameStat.person_id == stat.person_id,
            )
        ).scalar_one_or_none()

        if existing is not None:
            return

        self.session.add(
            PlayerGameStat(
                game_id=game_id,
                person_id=stat.person_id,
                team_id=team_id,
                minutes=stat.minutes,
                points=stat.points,
                field_goals_attempted=stat.field_goals_attempted,
                field_goals_made=stat.field_goals_made,
                three_pointers_attempted=stat.three_pointers_attempted,
                three_pointers_made=stat.three_pointers_made,
                free_throws_attempted=stat.free_throws_attempted,
                free_throws_made=stat.free_throws_made,
                assists=stat.assists,
                rebounds_total=stat.rebounds_total,
                rebounds_offensive=stat.rebounds_offensive,
                turnovers=stat.turnovers,
                steals=stat.steals,
                blocks=stat.blocks,
                plus_minus=stat.plus_minus,
                starter=stat.starter,
                points_in_paint=stat.points_in_paint,
                points_second_chance=stat.points_second_chance,
                points_fast_break=stat.points_fast_break,
            )
        )
        result.game_stats_written += 1
