"""推荐层 —— 把模型概率和市场报价变成「买 / 不买」的决策。

## 分层

| 模块 | 职责 |
|---|---|
| `no_vig` | 去水概率（**复用** `features/market.py`，不重复实现） |
| `value_score` | EV / edge / value_score 计算 + 硬门槛判定 |
| `service` | 组装候选、排序、渲染成可推送的清单 |

## 核心不变量

1. **只做 over / under** —— 绝不产出 spread / moneyline。
2. **无证据不推荐** —— 模型概率缺失、无有效报价的候选一律不进入清单。
3. **被否的候选也要保留** —— 否则事后无法评估门槛定得合不合理。
"""

from __future__ import annotations
