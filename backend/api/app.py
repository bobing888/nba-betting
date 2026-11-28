"""FastAPI 应用组装。

## 依赖注入

session factory 挂在 `app.state.session_factory` 上，路由从 `Request` 取。
这么做而不是用全局单例，是为了测试能塞临时 SQLite 进去 ——
测试绝不能碰真实的 `data/nba.db`。

```python
app = create_app(session_factory=get_session_factory(engine))
```

生产用 `create_app()`（默认读配置里的 `database_url`）。
"""

from __future__ import annotations

from typing import Optional

from fastapi import FastAPI
from sqlalchemy.orm import sessionmaker

from backend.api.routes import games, health, recommendations
from backend.core.db import get_engine, get_session_factory, init_db


def create_app(
    session_factory: Optional[sessionmaker] = None,
    create_tables: bool = False,
) -> FastAPI:
    """创建 FastAPI 应用。

    Args:
        session_factory: 注入的 session 工厂。None = 用配置里的数据库。
        create_tables: 是否在建表后初始化（首次运行时用）。
    """
    app = FastAPI(
        title="NBA Totals Betting API",
        version="0.1.0",
        description=(
            "NBA 大小分（Over/Under）盘口分析系统。"
            "只做大小分，不做让分和胜负。"
        ),
    )

    if session_factory is None:
        engine = get_engine()
        if create_tables:
            init_db(engine)
        session_factory = get_session_factory(engine)

    app.state.session_factory = session_factory

    app.include_router(health.router, prefix="/api", tags=["health"])
    app.include_router(recommendations.router, prefix="/api", tags=["recommendations"])
    app.include_router(games.router, prefix="/api", tags=["games"])

    @app.get("/", include_in_schema=False)
    def root() -> dict:
        """根路径给个指引（避免用户打开就是 404）。"""
        return {
            "name": "NBA Totals Betting API",
            "docs": "/docs",
            "endpoints": [
                "/api/health",
                "/api/recommendations",
                "/api/games",
                "/api/games/{game_id}",
            ],
        }

    return app


def __getattr__(name: str):
    """惰性构造模块级 `app`。

    `uvicorn backend.api.app:app` 会先 import 模块再取属性 —— 用 PEP 562 的
    模块级 `__getattr__` 把建 app 的时机推迟到**真的被取用时**。

    为什么不直接写 `app = create_app()`：那样 import 这个模块就会
    创建 `data/` 目录和 SQLAlchemy engine —— 纯 import 产生文件系统副作用，
    导入顺序会影响行为，测试也容易踩到。

    Args:
        name: 只能是 "app"。

    Raises:
        AttributeError: 访问了非 app 属性。
    """
    if name == "app":
        application = create_app()
        globals()["app"] = application
        return application
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
