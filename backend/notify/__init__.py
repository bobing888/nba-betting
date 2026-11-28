"""推送层 —— 飞书 / 钉钉机器人。

## 分层设计

```
renderer.py   纯文本渲染（无 IO，可单测）
base.py       Notifier 协议 + RecommendationLike 协议
feishu.py     飞书实现
dingtalk.py   钉钉实现
```

## 为什么用 Protocol 而不是直接 import 具体模型

渲染层只需要推荐对象的一小部分字段。如果 `renderer.py` 直接
`from backend.api.models import RecommendationOut`，就会形成
「notify -> api」的硬耦合：API 层改字段名，推送层跟着炸。

这里改用 `Protocol`（结构化子类型）声明「我需要哪些字段」，
运行时用属性访问取字段，**不做 isinstance 检查**。
这样 API 层传真对象进来也能工作，测试里传轻量 dataclass 也能工作。
"""

from __future__ import annotations
