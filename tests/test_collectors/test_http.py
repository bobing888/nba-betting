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
