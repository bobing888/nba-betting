"""读库 + ORM -> 响应模型转换。

## 为什么不直接依赖推荐计算模块

推荐计算逻辑（`backend/recommend/`）在并行开发中，接口还在演进。
如果 API 直接 import 它的 service：

1. 计算层一改签名，API 就崩
2. 两侧同时改，互相阻塞

所以这里走**数据库**这个稳定中间层：计算层负责写 `recommendation` 表，
API 只负责读。计算层怎么改，API 契约不变 —— 这是单向依赖。

## 集成方式（与推荐计算层对接）

等 `backend/recommend/` 落地后，它只要保证：

- 算出的结果写进 `recommendation` 表（ORM 模型已存在，字段固定）
- `created_at` 用 aware UTC（`UtcDateTime` 类型层强制）
- `side` ∈ {over, under}，`decision` ∈ {bet, pass}（表级 CheckConstraint 强制）

API 这边**不需要任何改动**就能拿到数据。

反过来，如果需要「实时算而不是读库」，可以给本模块加一个可注入的
provider（见 `set_recommendation_provider`），让推荐层接管取数逻辑，
而 API 层的响应模型不变。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.api.schemas import GameOut, RecommendationOut, TotalLineOut
from backend.core.timeutil import ET, et_date_to_utc_start, utc_now
from backend.models.game import Game
from backend.models.recommendation import Recommendation
from backend.models.totals import TotalLine

# 可注入的推荐数据提供者。签名：给定日期，返回 RecommendationOut 列表。
RecommendationProvider = Callable[[date], list[RecommendationOut]]

_provider: Optional[RecommendationProvider] = None


def set_recommendation_provider(provider: Optional[RecommendationProvider]) -> None:
    """注入（或清除）推荐数据提供者。

    供推荐计算层接管取数逻辑时使用 —— API 的响应模型保持不变。
    传 None 恢复默认的「读数据库」行为。
    """
    global _provider
    _provider = provider


def get_recommendation_provider() -> Optional[RecommendationProvider]:
    """当前生效的提供者（None 表示走读库）。"""
    return _provider


def _game_pair(session: Session, game_id: str) -> str:
    """生成 `客队 @ 主队` 展示串。

    拿不到球队信息时返回空串 —— 展示字段缺失不该让整条推荐失败。
    """
    game = session.get(Game, game_id)
    if game is None:
        return ""
    away = getattr(game, "away_team", None)
    home = getattr(game, "home_team", None)
    if away is None or home is None:
        return ""
    return f"{away.tricode} @ {home.tricode}"


def _to_out(row: Recommendation, game_pair: str) -> RecommendationOut:
    """ORM 行 -> 响应模型。"""
    return RecommendationOut(
        game_id=row.game_id,
        side=row.side,
        line=row.line,
        odds=row.odds,
        ev=row.ev,
        value_score=row.value_score,
        decision=row.decision,
        reason=row.reason,
        book=row.book,
        p10=row.p10,
        p50=row.p50,
        p90=row.p90,
        model_total=row.model_total,
        consensus_line=row.consensus_line,
        edge=row.edge,
        game_pair=game_pair,
        created_at=row.created_at,
    )


def list_recommendations(
    session: Session,
    as_of: Optional[date] = None,
    decision: Optional[str] = None,
    limit: int = 200,
) -> list[RecommendationOut]:
    """列出推荐。

    Args:
        session: 数据库 session。
        as_of: 只取该 ET 日期生成的推荐。None = 不限日期。
        decision: 过滤 `bet` / `pass`。None = 全要。
        limit: 最多返回多少条（按价值评分降序）。

    排序按 `value_score` 降序 —— 卡片要展示最有价值的那条在最前面。
    """
    stmt = select(Recommendation)

    if as_of is not None:
        start = et_date_to_utc_start(as_of)
        end = start + timedelta(days=1)
        stmt = stmt.where(
            Recommendation.created_at >= start,
            Recommendation.created_at < end,
        )

    if decision is not None:
        stmt = stmt.where(Recommendation.decision == decision)

    stmt = stmt.order_by(
        Recommendation.value_score.desc(),
        Recommendation.created_at.desc(),
    ).limit(limit)

    rows = session.execute(stmt).scalars().all()

    # 逐条取对阵名（N+1，但推荐条数很少 —— 一天最多十几条）
    return [_to_out(row, _game_pair(session, row.game_id)) for row in rows]


def fetch_recommendations(
    session_factory: sessionmaker,
    as_of: Optional[date] = None,
    decision: Optional[str] = None,
    limit: int = 200,
) -> list[RecommendationOut]:
    """开 session 读推荐（路由层用）。

    优先走注入的 provider（推荐计算层接管时），否则读数据库。
    """
    provider = get_recommendation_provider()
    if provider is not None:
        # 没指定 as_of 时按 **ET 当天**（和读库路径一致 —— NBA 按 ET 记比赛日）
        day = as_of if as_of is not None else utc_now().astimezone(ET).date()
        result = provider(day)
        if decision is not None:
            result = [item for item in result if item.decision == decision]
        return result[:limit]

    with session_factory() as session:
        return list_recommendations(session, as_of=as_of, decision=decision, limit=limit)


def get_game_detail(session: Session, game_id: str) -> Optional[GameOut]:
    """比赛详情（含该场的大小分盘口线）。

    找不到返回 None —— 由路由转成 404。
    """
    game = session.get(Game, game_id)
    if game is None:
        return None

    lines = session.execute(
        select(TotalLine)
        .where(TotalLine.game_id == game_id)
        .order_by(TotalLine.book, TotalLine.line, TotalLine.side)
    ).scalars().all()

    away = getattr(game, "away_team", None)
    home = getattr(game, "home_team", None)

    return GameOut(
        game_id=game.game_id,
        season=game.season,
        game_date=game.game_date,
        status=game.status,
        away_tricode=away.tricode if away else "",
        away_city=away.city if away else "",
        home_tricode=home.tricode if home else "",
        home_city=home.city if home else "",
        away_score=game.away_score,
        home_score=game.home_score,
        total_lines=[
            TotalLineOut(
                book=line.book,
                line=line.line,
                side=line.side,
                source=line.source,
                open_odds=line.open_odds,
                close_odds=line.close_odds,
                movement_pp=line.movement_pp,
            )
            for line in lines
        ],
    )


def resolve_as_of(value: Optional[str]) -> Optional[date]:
    """把命令行/查询参数里的日期串解析成 date。

    支持 `today`（按 ET 当天）和 `YYYY-MM-DD`。

    Raises:
        ValueError: 格式无法识别。
    """
    if value is None:
        return None
    text = value.strip()
    if not text or text.lower() == "today":
        return utc_now().astimezone(ET).date()
    if text.lower() == "yesterday":
        return utc_now().astimezone(ET).date() - timedelta(days=1)
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"无法解析日期 {value!r}：用 'today' 或 'YYYY-MM-DD'"
        ) from exc


def utc_bounds_for_day(day: date) -> tuple[datetime, datetime]:
    """某个 ET 日期对应的 UTC 起止时刻（左闭右开）。"""
    start = et_date_to_utc_start(day)
    return start, start + timedelta(days=1)
