"""钉钉推送测试。

## 与飞书的唯一区别

钉钉的 payload 键名和飞书**不一样**：
- 飞书：`{"msg_type": "text", "content": {"text": ...}}`
- 钉钉：`{"msgtype": "text", "text": {"content": ...}}`

这个差异是两家 IM 协议的历史包袱，没有统一标准。
所以每个平台必须有独立的 payload 构造函数，不能共用一个。
"""

from __future__ import annotations

from backend.collectors.http import HttpClient
from backend.notify.dingtalk import DingTalkNotifier, build_dingtalk_payload

WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=abc123"


def test_build_dingtalk_payload_returns_text_message():
    """钉钉文本消息的 payload 形状是 msgtype + text.content。"""
    payload = build_dingtalk_payload("hello card")

    assert payload["msgtype"] == "text"
    assert payload["text"]["content"] == "hello card"


def test_dingtalk_notifier_posts_to_webhook(monkeypatch):
    """配了 webhook 就必须真的 POST 出去。"""
    calls = []

    def fake_post_json(self, url, payload, extra_headers=None):
        calls.append((url, payload))
        return {"errcode": 0}

    monkeypatch.setattr(HttpClient, "post_json", fake_post_json)

    notifier = DingTalkNotifier(webhook=WEBHOOK)
    assert notifier.send("card body") is True

    assert len(calls) == 1
    url, payload = calls[0]
    assert url == WEBHOOK
    assert payload == {"msgtype": "text", "text": {"content": "card body"}}


def test_dingtalk_notifier_skips_when_webhook_missing():
    """webhook 未配置 → 返回 False，不抛异常。"""
    assert DingTalkNotifier(webhook=None).send("card body") is False


def test_dingtalk_notifier_returns_false_on_http_error(monkeypatch):
    """推送失败不崩流水线。"""

    def boom(self, url, payload, extra_headers=None):
        raise RuntimeError("network down")

    monkeypatch.setattr(HttpClient, "post_json", boom)

    assert DingTalkNotifier(webhook=WEBHOOK).send("card body") is False


def test_dingtalk_notifier_reads_webhook_from_settings(monkeypatch):
    """默认构造应从 settings 取 webhook。"""
    from backend.core.config import reload_settings

    monkeypatch.setenv("NBA_DINGTALK_WEBHOOK", WEBHOOK)
    reload_settings()

    assert DingTalkNotifier().webhook == WEBHOOK
