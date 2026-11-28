"""比赛详情路由。

`GET /api/games/{game_id}` 返回比赛信息 + 该场的大小分盘口线。
盘口线是回看「当时市场怎么定价」的主要入口 —— 只给比分没法分析。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from backend.api.repository import get_game_detail
from backend.api.schemas import GameOut

router = APIRouter()


@router.get("/games/{game_id}", response_model=GameOut, summary="比赛详情")
def game_detail(request: Request, game_id: str) -> GameOut:
    """单场比赛详情。找不到返回 404。"""
    session_factory = request.app.state.session_factory

    with session_factory() as session:
        detail = get_game_detail(session, game_id)

    if detail is None:
        raise HTTPException(status_code=404, detail=f"比赛不存在: {game_id}")

    return detail


@router.get("/games", response_model=list[GameOut], summary="比赛列表")
def list_games(
    request: Request,
    limit: int = Query(default=50, ge=1, le=500, description="最多返回多少场"),
) -> list[GameOut]:
    """按日期倒序列出比赛（含盘口线）。"""
    from sqlalchemy import select

    from backend.models.game import Game

    session_factory = request.app.state.session_factory

    with session_factory() as session:
        games = session.execute(
            select(Game).order_by(Game.game_date.desc()).limit(limit)
        ).scalars().all()

        details: list[GameOut] = []
        for game in games:
            detail = get_game_detail(session, game.game_id)
            if detail is not None:
                details.append(detail)

    return details
