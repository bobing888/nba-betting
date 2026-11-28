"""API 响应模型 —— 对外契约的唯一定义处。

## 为什么 `RecommendationOut` 放在这里

TASK 16（推送层）需要渲染「今日推荐清单」卡片，它必须和 API 返回
**逐字段一致**。如果两边各写一套映射，最典型的 bug 是：
API 说 `bet`、卡片说 `pass` —— 用户会完全失去对系统的信任。

所以 `RecommendationOut` 是**单一真源**：API 路由返回它，
推送层 `from backend.api.schemas import RecommendationOut` 直接用。

## 字段设计

- `side` 只能是 `over` / `under`（项目硬约束，不做让分和胜负）
- `decision` 只能是 `bet` / `pass`（`pass` 的候选也要入库，
  这样才能回头评估门槛设得合不合理）
- `p10 / p50 / p90` 是模型分位数 —— 卡片要显示「模型认为总分大概率在什么区间」
- `game_pair` 是 `客队 @ 主队`，卡片第一行就要给人看对阵

## Python 3.9 注意事项

pydantic v2 在 3.9 上求值 `X | None` 会抛 `TypeError`，
所以这里**必须**用 `typing.Optional`（见 pyproject 的 ruff 配置注释）。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# 侧别与决策的取值域。抽成常量是为了 API 层和推送层共用同一套字面量。
Side = Literal["over", "under"]
Decision = Literal["bet", "pass"]


class HealthOut(BaseModel):
    """健康检查响应。"""

    status: str = "ok"


class RecommendationOut(BaseModel):
    """一条推荐（或一条被否决的候选）的对外表示。

    **这是 API 与推送层共用的唯一响应模型**，字段增删必须同步
    `backend/push/`（TASK 16）。

    字段说明：

    - `game_id`: NBA 官方 game_id（如 `0022600123`）
    - `side`: `over` / `under`
    - `line`: 推荐的那条总分线（如 `218.5`）
    - `odds`: 十进制赔率（如 `1.909`）
    - `ev`: 期望值（净赔率口径，如 `0.081` 表示 +8.1%）
    - `value_score`: 价值评分（0~1，越高越值得下注）
    - `decision`: `bet` / `pass`
    - `reason`: 人类可读的判定理由
    - `book`: 博彩公司
    - `p10 / p50 / p90`: 模型输出的总分分位数
    - `game_pair`: `客队 @ 主队`（卡片首行展示）
    - `model_total`: 模型给出的总分期望
    - `consensus_line`: 市场共识线（去水前的原始线）
    - `edge`: 相对市场的优势（概率口径）
    - `created_at`: 推荐生成时刻（aware UTC）
    """

    model_config = ConfigDict(populate_by_name=True)

    game_id: str = Field(description="NBA 官方 game_id")
    side: Side = Field(description="下注侧别")
    line: float = Field(description="推荐的总分线")
    odds: float = Field(description="十进制赔率")
    ev: float = Field(description="期望值（净赔率口径）")
    value_score: float = Field(description="价值评分 0~1")
    decision: Decision = Field(description="bet / pass")
    reason: str = Field(description="判定理由")
    book: str = Field(description="博彩公司")

    # 模型分位数
    p10: Optional[float] = Field(default=None, description="模型 P10")
    p50: Optional[float] = Field(default=None, description="模型 P50")
    p90: Optional[float] = Field(default=None, description="模型 P90")
    model_total: Optional[float] = Field(default=None, description="模型总分期望")

    # 市场对照
    consensus_line: Optional[float] = Field(default=None, description="市场共识线")
    edge: Optional[float] = Field(default=None, description="相对市场的优势")

    # 展示
    game_pair: str = Field(default="", description="客队 @ 主队")
    created_at: Optional[datetime] = Field(default=None, description="生成时刻（aware UTC）")


class TotalLineOut(BaseModel):
    """一条大小分盘口线的对外表示。"""

    book: str
    line: float
    side: Side
    source: str
    open_odds: Optional[float] = None
    close_odds: Optional[float] = None
    movement_pp: Optional[float] = None


class GameOut(BaseModel):
    """比赛详情（含大小分盘口线）。"""

    game_id: str
    season: str
    game_date: date
    status: str
    away_tricode: str = ""
    away_city: str = ""
    home_tricode: str = ""
    home_city: str = ""
    away_score: Optional[int] = None
    home_score: Optional[int] = None
    total_lines: list[TotalLineOut] = Field(default_factory=list)
