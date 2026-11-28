"""飞书机器人推送。

## 协议

飞书自定义机器人的文本消息：

```json
{"msg_type": "text", "content": {"text": "..."}}
```

注意键名是 `msg_type` / `content` —— 与钉钉不同，不要混用。

## 失败策略

`send()` **永远不抛异常**，只在有 webhook 时才发请求。
理由见 `backend/notify/base.py` 的 Notifier 协议说明。
"""

from __future__ import annotations

from typing import Any, Optional

from backend.collectors.http import HttpClient
from backend.core.config import get_settings
from backend.core.logging import get_logger

logger = get_logger(__name__)


def build_feishu_payload(card: str) -> dict[str, Any]:
    """构造飞书文本消息 payload。

    Args:
        card: 已渲染好的纯文本卡片。

    Returns:
        飞书机器人接口要求的 JSON 结构。
    """
    return {"msg_type": "text", "content": {"text": card}}


class FeishuNotifier:
    """飞书推送器。

    ## 用法

    ```python
    notifier = FeishuNotifier()          # 从 settings 读 webhook
    notifier.send(card)                   # 未配置时返回 False
    ```
    """

    def __init__(
        self,
        webhook: Optional[str] = None,
        client: Optional[HttpClient] = None,
    ):
        """初始化推送器。

        Args:
            webhook: 飞书机器人 webhook URL。为 None 时从 settings 读；
                显式传空字符串表示「明确不推」。
            client: HTTP 客户端。默认自建一个。
        """
        if webhook is None:
            webhook = get_settings().feishu_webhook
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
            # 本地开发常态：没配机器人。不要因此中断整条流水线。
            logger.debug("feishu webhook not configured, skipping push")
            return False

        url = self.webhook.strip()
        payload = build_feishu_payload(card)
        try:
            self._client.post_json(url, payload)
        except Exception as exc:  # noqa: BLE001 - 推送失败不应中断主流程
            logger.warning("feishu push failed: %s", exc)
            return False
        logger.info("feishu push ok: %d chars", len(card))
        return True
