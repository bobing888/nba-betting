"""pytest 全局 fixture。

约定：
- 所有测试默认使用独立的临时 SQLite，避免污染真实 data/nba.db
- 网络测试默认 skip，用 RUN_NETWORK_TESTS=1 打开
"""

import os
from pathlib import Path

import pytest


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "network: 需要真实网络访问（用 RUN_NETWORK_TESTS=1 打开）"
    )


@pytest.fixture(autouse=True)
def _network_gate(request):
    """网络测试默认跳过，避免 CI / 离线环境假失败。"""
    if request.node.get_closest_marker("network") is None:
        return
    if os.environ.get("RUN_NETWORK_TESTS") != "1":
        pytest.skip("需要真实网络：设置 RUN_NETWORK_TESTS=1 打开")


@pytest.fixture
def tmp_db_path(tmp_path: Path) -> Path:
    """临时 SQLite 文件路径。"""
    return tmp_path / "test.db"


@pytest.fixture
def tmp_data_dir(tmp_path: Path) -> Path:
    """临时数据目录（归档用）。"""
    d = tmp_path / "data"
    d.mkdir()
    return d
