"""数据库引擎与会话工厂。

## SQLite 配置说明

- `check_same_thread=False` —— FastAPI 的线程池里要用同一个 engine
- `PRAGMA journal_mode=WAL` —— 读写并发不互相阻塞（采集在写的同时，回测在读）
- `PRAGMA foreign_keys=ON` —— SQLite 默认**不**强制外键，必须显式开
"""

from __future__ import annotations

import os
from typing import Optional

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from backend.core.config import get_settings
from backend.models.base import Base


def _ensure_sqlite_dir(url: str) -> None:
    """SQLite 文件所在目录不存在时自动创建。"""
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return
    path = url[len(prefix):]
    if not path or path == ":memory:":
        return
    directory = os.path.dirname(os.path.abspath(path))
    if directory:
        os.makedirs(directory, exist_ok=True)


def get_engine(url: Optional[str] = None) -> Engine:
    """创建 SQLAlchemy Engine。

    Args:
        url: 连接串。默认取配置里的 database_url。
    """
    if url is None:
        url = get_settings().database_url

    _ensure_sqlite_dir(url)

    connect_args = {}
    if url.startswith("sqlite"):
        connect_args["check_same_thread"] = False

    engine = create_engine(url, echo=False, future=True, connect_args=connect_args)

    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.close()

    return engine


def get_session_factory(engine: Engine) -> sessionmaker:
    """创建 sessionmaker。"""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False,
                        future=True)


def init_db(engine: Engine) -> None:
    """建表（幂等）。"""
    # 导入所有模型，确保 metadata 完整
    from backend.models import game, player, recommendation, totals  # noqa: F401

    Base.metadata.create_all(engine)


def session_scope(factory: sessionmaker) -> Session:
    """上下文管理器风格的 session 用法。

    用法::

        with session_scope(factory) as session:
            session.add(...)
    """
    return factory()
