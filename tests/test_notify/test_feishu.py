"""飞书推送测试。

## 为什么只测到「构造 payload + 调 post_json」这一层

飞书 webhook 是**外部副作用** —— 真发一条消息会打扰用户。
所以测试全部 mock 掉 HTTP 层，只验证两件事：
1. payload 结构对（飞书用的是 `msg_type` / `content`，不是钉钉的 `msgtype` / `text`）
2. webhook 没配时安静跳过，不抛异常（本地开发友好）
"""

from __future__ import annotations

import pytest

from backend.collectors.http import HttpClient
from backend.notify.feishu import FeishuNotifier, build_feishu_payload

WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/abc123"


def test_build_feishu_payload_returns_text_message():
    """飞书文本消息的 payload 形状固定为 msg_type + content.text。"""
    payload = build_feishu_payload("hello card")

    assert payload["msg_type"] == "text"
    assert payload["content"]["text"] == "hello card"


def test_feishu_notifier_posts_to_webhook(monkeypatch):
    """配了 webhook 就必须真的 POST 出去，且 payload 形状正确。"""
    calls = []

    def fake_post_json(self, url, payload, extra_headers=None):
        calls.append((url, payload))
        return {"code": 0}

    monkeypatch.setattr(HttpClient, "post_json", fake_post_json)

    notifier = FeishuNotifier(webhook=WEBHOOK)
    assert notifier.send("card body") is True

    assert len(calls) == 1
    url, payload = calls[0]
    assert url == WEBHOOK
    assert payload == {"msg_type": "text", "content": {"text": "card body"}}


def test_feishu_notifier_skips_when_webhook_missing():
    """webhook 未配置 → 返回 False，且不抛异常。

    本地开发没有飞书机器人是常态，不能因为没配 webhook 就崩掉整条流水线。
    """
    notifier = FeishuNotifier(webhook=None)

    assert notifier.send("card body") is False


def test_feishu_notifier_skips_when_webhook_is_blank():
    """空字符串等价于未配置（.env 里留空很常见）。"""
    notifier = FeishuNotifier(webhook="   ")

    assert notifier.send("card body") is False


def test_feishu_notifier_does_not_post_when_webhook_missing(monkeypatch):
    """未配置时绝不能发请求 —— 否则会打到一个空 URL 上。"""
    calls = []
    monkeypatch.setattr(
        HttpClient,
        "post_json",
        lambda self, url, payload, extra_headers=None: calls.append(url),
    )

    FeishuNotifier(webhook=None).send("card body")

    assert calls == []


def test_feishu_notifier_returns_false_on_http_error(monkeypatch):
    """推送失败不该把整条流水线带崩 —— 记日志后返回 False。

    决策依据：推送是「锦上添花」的下游环节，出单成功才是主目标。
    """

    def boom(self, url, payload, extra_headers=None):
        raise RuntimeError("network down")

    monkeypatch.setattr(HttpClient, "post_json", boom)

    notifier = FeishuNotifier(webhook=WEBHOOK)

    assert notifier.send("card body") is False


def test_feishu_notifier_reads_webhook_from_settings(monkeypatch):
    """默认构造应从 settings 取 webhook，无需每次显式传参。"""
    from backend.core.config import reload_settings

    monkeypatch.setenv("NBA_FEISHU_WEBHOOK", WEBHOOK)
    reload_settings()

    notifier = FeishuNotifier()

    assert notifier.webhook == WEBHOOK


@pytest.mark.parametrize("target", ["feishu", "dingtalk"])
def test_feishu_notifier_is_a_notifier(target):
    """实现要满足 Notifier 协议（鸭子类型检查）。"""
    from backend.notify.base import Notifier

    notifier = FeishuNotifier(webhook=WEBHOOK)

    assert isinstance(notifier, Notifier)
