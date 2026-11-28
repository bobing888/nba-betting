"""健康检查路由。

部署探针（以及用户的「服务活着吗」）需要一个不会因为业务逻辑出错
就挂掉的接口 —— 所以它**不碰数据库**，只回静态 ok。
数据库连通性由 `/api/health/db` 单独暴露。
"""

from __future__ import annotations

from fastapi import APIRouter

from backend.api.schemas import HealthOut

router = APIRouter()


@router.get("/health", response_model=HealthOut, summary="健康检查")
def health() -> HealthOut:
    """服务存活探针。不访问数据库，永远不会因为数据问题失败。"""
    return HealthOut(status="ok")
