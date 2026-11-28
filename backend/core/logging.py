"""结构化日志。

每次进程启动生成一个 `run_id`，所有日志行都带上它 ——
采集任务经常跑很久，中间出错时要能把一次运行的日志串起来。
"""

from __future__ import annotations

import logging
import sys
import uuid
from typing import Optional

_LOG_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] run=%(run_id)s %(message)s"
_run_id: Optional[str] = None


def get_run_id() -> str:
    """当前进程的 run_id（8 位 hex）。"""
    global _run_id
    if _run_id is None:
        _run_id = uuid.uuid4().hex[:8]
    return _run_id


class _RunIdFilter(logging.Filter):
    """给每条日志记录注入 run_id。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = get_run_id()
        return True


def setup_logging(level: str = "INFO") -> None:
    """配置 root logger。

    重复调用是安全的（不会叠加 handler）。
    """
    root = logging.getLogger()
    root.setLevel(level.upper())

    if any(getattr(h, "_nba_handler", False) for h in root.handlers):
        return

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    handler.addFilter(_RunIdFilter())
    handler._nba_handler = True  # type: ignore[attr-defined]
    root.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    """获取带 run_id 的 logger。"""
    logger = logging.getLogger(name)
    if not any(isinstance(f, _RunIdFilter) for f in logger.filters):
        logger.addFilter(_RunIdFilter())
    return logger
