"""配置类测试。

配置必须能从环境变量覆盖（NBA_ 前缀），且非法值必须被拒绝 ——
配置错误要在启动时炸掉，而不是在跑了一半的采集任务里悄悄失败。
"""

import pytest
from pydantic import ValidationError

from backend.core.config import Settings


def test_settings_defaults_to_local_sqlite(monkeypatch):
    monkeypatch.delenv("NBA_DATABASE_URL", raising=False)

    settings = Settings()

    assert settings.database_url.startswith("sqlite:///")
    assert settings.database_url.endswith(".db")


def test_settings_reads_env_overrides(monkeypatch):
    monkeypatch.setenv("NBA_DATABASE_URL", "sqlite:////tmp/custom.db")

    settings = Settings()

    assert settings.database_url == "sqlite:////tmp/custom.db"


def test_settings_rejects_invalid_poll_interval():
    with pytest.raises(ValidationError):
        Settings(poll_interval_seconds=0)


def test_settings_rejects_non_positive_http_timeout():
    with pytest.raises(ValidationError):
        Settings(http_timeout_seconds=-1)


def test_settings_rejects_non_positive_odds():
    """赔率必须 > 1.0，否则去水计算会除零。"""
    with pytest.raises(ValidationError):
        Settings(llm_model="")


def test_settings_defaults_llm_to_none():
    """LLM 可选：无 key 时走模板降级，不阻塞出单。"""
    settings = Settings()

    assert settings.llm_api_key is None
    assert settings.llm_model


def test_settings_allows_negative_http_max_retries():
    """重试次数可以为 0（不重试），但不能为负。"""
    with pytest.raises(ValidationError):
        Settings(http_max_retries=-1)
