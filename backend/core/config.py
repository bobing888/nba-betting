"""项目配置。

所有配置项都能用 `NBA_` 前缀的环境变量覆盖（见 .env.example）。

设计原则：**配置错误要在启动时炸掉**，而不是在跑了一半的采集任务里
悄悄用错值 —— 后者会污染数据库且难以追溯。
"""

from __future__ import annotations

from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """项目配置。"""

    model_config = SettingsConfigDict(
        env_prefix="NBA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ── 数据库 ──
    database_url: str = Field(
        default="sqlite:///./data/nba.db",
        description="SQLAlchemy 连接串。默认本地 SQLite。",
    )

    # ── 采集 ──
    poll_interval_seconds: int = Field(
        default=600,
        gt=0,
        description="盘口轮询间隔（秒）。10 分钟一次是博彩公司调整频率的合理值。",
    )
    http_timeout_seconds: int = Field(
        default=30,
        gt=0,
        description="单次 HTTP 请求超时（秒）。",
    )
    http_max_retries: int = Field(
        default=3,
        ge=0,
        description="HTTP 失败重试次数（不含首次尝试）。",
    )
    user_agent: str = Field(
        default=(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        description="TLS 伪装的 User-Agent。cdn.nba.com 会拒绝非浏览器 UA。",
    )

    # ── LLM（可选）──
    llm_api_key: Optional[str] = Field(
        default=None,
        description="LLM API Key。为空时走模板文案降级，不阻塞出单。",
    )
    llm_model: str = Field(
        default="gpt-4o-mini",
        min_length=1,
        description="LLM 模型名。",
    )

    # ── 推送（可选）──
    feishu_webhook: Optional[str] = Field(
        default=None, description="飞书机器人 Webhook URL。为空则跳过飞书推送。"
    )
    dingtalk_webhook: Optional[str] = Field(
        default=None, description="钉钉机器人 Webhook URL。为空则跳过钉钉推送。"
    )
    notify_target: str = Field(
        default="feishu",
        description="默认推送目标：feishu / dingtalk / file。",
    )

    # ── 磁盘保护 ──
    min_free_disk_gib: float = Field(
        default=2.0,
        gt=0,
        description="归档前要求的最小剩余磁盘（GiB）。本机磁盘常年紧张，必须设闸。",
    )


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """获取全局单例配置。"""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reload_settings() -> Settings:
    """强制重载配置（测试用）。"""
    global _settings
    _settings = Settings()
    return _settings
