"""钉钉机器人推送。

## 协议

钉钉自定义机器人的文本消息：

```json
{"msgtype": "text", "text": {"content": "..."}}
```

注意键名是 `msgtype` / `text` —— **与飞书不同**（飞书是 `msg_type` / `content`）。
两家协议没有统一标准，所以每个平台各有独立的 payload 构造函数。

## 失败策略

与飞书一致：`send()` **永远不抛异常**，返回 bool 表示成败。
"""

from __future__ import annotations

from typing import Any, Optional

from backend.collectors.http import HttpClient
from backend.core.config import get_settings
from backend.core.logging import get_logger

logger = get_logger(__name__)


def build_dingtalk_payload(card: str) -> dict[str, Any]:
    """构造钉钉文本消息 payload。

    Args:
        card: 已渲染好的纯文本卡片。

    Returns:
        钉钉机器人接口要求的 JSON 结构。
    """
    return {"msgtype": "text", "text": {"content": card}}


class DingTalkNotifier:
    """钉钉推送器。

    ## 用法

    ```python
    notifier = DingTalkNotifier()      # 从 settings 读 webhook
    notifier.send(card)                 # 未配置时返回 False
    ```
    """

    def __init__(
        self,
        webhook: Optional[str] = None,
        client: Optional[HttpClient] = None,
    ):
        """初始化推送器。

        Args:
            webhook: 钉钉机器人 webhook URL。为 None 时从 settings 读；
                显式传空字符串表示「明确不推」。
            client: HTTP 客户端。默认自建一个。
        """
        if webhook is None:
            webhook = get_settings().dingtalk_webhook
        self.webhook = webhook
        self._client = client or HttpClient()

    def send(self, card: str) -> bool:
        """推送卡片。

        Args:
            card: 已渲染好的纯文本卡片。

        Returns:
            True = 推送成功；False = 未配置 webhook 或推送失败。
        """
        if not self.webhook or not self.webhook.strip():
            logger.debug("dingtalk webhook not configured, skipping push")
            return False

        url = self.webhook.strip()
        payload = build_dingtalk_payload(card)
        try:
            self._client.post_json(url, payload)
        except Exception as exc:  # noqa: BLE001 - 推送失败不应中断主流程
            logger.warning("dingtalk push failed: %s", exc)
            return False
        logger.info("dingtalk push ok: %d chars", len(card))
        return True
