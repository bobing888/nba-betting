"""推荐清单路由。

## 数据从哪来

**从数据库读**，不直接调用推荐计算模块。理由见 `backend/api/repository.py`：
计算层在并行演进，走数据库这个稳定中间层能让两侧互不阻塞。

## 查询参数

- `as_of`: `today`（ET 当天）或 `YYYY-MM-DD`。默认不限日期。
- `decision`: `bet` / `pass`。默认全要（被否决的候选也有参考价值）。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from backend.api.repository import fetch_recommendations, resolve_as_of
from backend.api.schemas import RecommendationOut

router = APIRouter()


@router.get(
    "/recommendations",
    response_model=list[RecommendationOut],
    summary="推荐清单",
)
def list_recommendations(
    request: Request,
    as_of: Optional[str] = Query(
        default=None, description="today 或 YYYY-MM-DD（ET 日期）。默认不限。"
    ),
    decision: Optional[str] = Query(
        default=None, description="bet / pass。默认全要。"
    ),
) -> list[RecommendationOut]:
    """列出推荐。

    没有数据时返回空列表 `[]` —— 消费方只需要处理「空清单」一种情况。
    """
    session_factory = request.app.state.session_factory

    try:
        day = resolve_as_of(as_of)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if decision is not None and decision not in ("bet", "pass"):
        raise HTTPException(
            status_code=400, detail="decision 只能是 bet 或 pass"
        )

    return fetch_recommendations(
        session_factory, as_of=day, decision=decision
    )
