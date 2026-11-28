"""HTTP 层测试。

覆盖三件事：
1. **TLS 伪装** —— cdn.nba.com 会拒绝非浏览器请求（403）。必须有回归测试锁住。
2. **重试策略** —— 超时/连接错误要重试；4xx 不该重试（除了 429）。
3. **错误可诊断** —— 抛出的异常必须带 URL 和状态码。
"""


import pytest
from curl_cffi import requests as curl_requests

from backend.collectors.http import HttpClient, HttpStatusError

CDN_SCOREBOARD = (
    "https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json"
)


def test_default_headers_include_referer_and_origin():
    client = HttpClient()

    assert client.headers["Referer"] == "https://www.nba.com/"
    assert client.headers["Origin"] == "https://www.nba.com/"
    assert "Chrome" in client.headers["User-Agent"]


def test_get_json_returns_parsed_payload(monkeypatch):
    client = HttpClient()
    monkeypatch.setattr(client, "_request", lambda *a, **kw: b'{"a": 1}')

    assert client.get_json("https://example.com") == {"a": 1}


def test_get_text_returns_str(monkeypatch):
    client = HttpClient()
    monkeypatch.setattr(client, "_request", lambda *a, **kw: b"hello")

    assert client.get_text("https://example.com") == "hello"


def test_get_json_raises_on_invalid_json(monkeypatch):
    client = HttpClient()
    monkeypatch.setattr(client, "_request", lambda *a, **kw: b"<html>not json</html>")

    with pytest.raises(ValueError, match="JSON"):
        client.get_json("https://example.com")


def test_get_raises_http_status_error_on_403(monkeypatch):
    client = HttpClient()

    def fake_request(method, url, **kwargs):
        raise HttpStatusError(url, 403, "Access Denied")

    monkeypatch.setattr(client, "_request", fake_request)

    with pytest.raises(HttpStatusError) as excinfo:
        client.get_text("https://cdn.nba.com/x")

    assert excinfo.value.status_code == 403
    assert "cdn.nba.com" in str(excinfo.value)


def test_get_retries_on_timeout_then_succeeds(monkeypatch):
    client = HttpClient(max_retries=2)
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        if len(calls) < 3:
            raise curl_requests.exceptions.Timeout("boom")
        return b"ok"

    monkeypatch.setattr(client, "_request", fake_request)

    assert client.get_text("https://example.com") == "ok"
    assert len(calls) == 3


def test_get_gives_up_after_max_retries(monkeypatch):
    client = HttpClient(max_retries=2)
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        raise curl_requests.exceptions.Timeout("boom")

    monkeypatch.setattr(client, "_request", fake_request)

    with pytest.raises(curl_requests.exceptions.Timeout):
        client.get_text("https://example.com")

    assert len(calls) == 3  # 首次 + 2 次重试


def test_client_does_not_retry_4xx_except_429(monkeypatch):
    """404 重试没意义 —— 只会浪费时间并可能加重对方负担。"""
    client = HttpClient(max_retries=3)
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append(url)
        raise HttpStatusError(url, 404, "Not Found")

    monkeypatch.setattr(client, "_request", fake_request)

    with pytest.raises(HttpStatusError):
        client.get_text("https://example.com/missing")

    assert len(calls) == 1


def test_request_treats_403_as_retryable(monkeypatch):
    """403 必须是**可重试**状态。

    cdn.nba.com 前面挂的是 Akamai —— 请求过密时它返回
    **403 + `<Error><Code>AccessDenied</Code>`**（不是标准的 429）。
    那不是「没权限」，是「太快了」。

    实测：批量回填 boxscore 时，第 2~3 个请求就开始 403，
    退避重试后完全正常。所以 403 必须走 `_RetryableStatus` 分支，
    否则批量任务会被直接打断。

    ⚠️ **403 有两种含义**（见 `test_403_also_means_resource_not_found`）：
    除限流外，Akamai 对**不存在的静态文件**也返回 403 而不是 404。
    批量脚本必须自己区分，否则会对空洞 ID 白白退避重试 15s。
    """
    client = HttpClient(max_retries=1)
    slept = []

    class FakeResponse:
        status_code = 403
        content = b"denied"
        text = "<Error><Code>AccessDenied</Code></Error>"

    monkeypatch.setattr(
        "backend.collectors.http.curl_requests.request",
        lambda *a, **kw: FakeResponse(),
    )
    client._sleep = slept.append

    with pytest.raises(HttpStatusError) as excinfo:
        client.get_text("https://cdn.nba.com/boxscore/x.json")

    assert excinfo.value.status_code == 403
    # 403 走了重试路径 → 至少睡过一次（说明被判为可重试）
    assert len(slept) >= 1


@pytest.mark.network
def test_403_also_means_resource_not_found():
    """Akamai 对**不存在的静态文件**返回 403，而不是 404。

    ## 为什么这条测试重要

    NBA CDN 挂在 Akamai 上，它对不存在的 `static/json/...` 路径
    返回 **403 + `<Error><Code>AccessDenied</Code>`**，
    和「限流」时的 403 **一模一样**。

    实测（2026-11-28）：
    ```
    boxscore_0022500001.json  -> 200  （存在，2025-26 揭幕战）
    boxscore_0022501231.json  -> 403  （不存在）
    boxscore_0022501240.json  -> 403  （超出赛季范围）
    ```

    ## 踩过的坑

    回填脚本原来把 gameId 拼成 `00225` + 4 位（9 字符，如 `002250001`），
    而正确格式是 `00225` + 5 位（10 字符，如 `0022500001`）。
    结果**每一个 ID 都不存在**、每一个都 403，
    一度被误判成「Akamai 封禁 IP」，白白绕去研究 ESPN 备用数据源。

    ## 契约

    调用方看到 403 时**不能**直接断定「被限流」，
    也不能断定「资源不存在」—— 两者响应体相同。
    需要自己用「单次不重试的探测请求」区分：
    - 不存在的 ID -> 跳过
    - 真限流 -> 退避重试

    这条测试锁住「403 == 不存在」这个事实，防止有人把它改成 404 语义。
    """
    from backend.collectors.http import HttpClient

    # 单次请求，不重试 —— 区分「不存在」靠的是「重试后仍然是 403」
    probe = HttpClient(max_retries=0)

    existing_url = (
        "https://cdn.nba.com/static/json/liveData/boxscore/boxscore_0022500001.json"
    )
    missing_url = (
        "https://cdn.nba.com/static/json/liveData/boxscore/boxscore_0022501231.json"
    )

    # 存在的 ID -> 200
    payload = probe.get_json(existing_url)
    assert payload.get("game", {}).get("gameId") == "0022500001"

    # 不存在的 ID -> 403（**不是 404**）
    with pytest.raises(HttpStatusError) as excinfo:
        probe.get_json(missing_url)
    assert excinfo.value.status_code == 403
    # 关键：不是 404 —— Akamai 对不存在的静态文件也用 403
    assert excinfo.value.status_code != 404


@pytest.mark.network
def test_real_nba_cdn_request_succeeds_with_impersonation():
    """真实网络：curl_cffi 伪装必须能过 CDN。

    CDN 的结构是 `{"scoreboard": {"games": [...]}}` —— 注意 games 在 scoreboard 下面。
    """
    client = HttpClient()
    payload = client.get_json(CDN_SCOREBOARD)

    assert "scoreboard" in payload
    assert "games" in payload["scoreboard"]
    assert len(payload["scoreboard"]["games"]) > 0


@pytest.mark.network
def test_real_nba_cdn_rejects_plain_urllib():
    """对照组：普通 urllib 请求同一 URL 必须被 403。

    这条测试锁住「为什么必须用 curl_cffi」—— 避免有人手贱改回 requests。
    """
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        CDN_SCOREBOARD,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36",
            "Referer": "https://www.nba.com/",
        },
    )

    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(req, timeout=25)

    assert excinfo.value.code == 403
