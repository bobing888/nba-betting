# NBA 盘口推单系统 — 架构设计文档

> **版本**：v1.0 · 2026-11-28
> **状态**：⏳ **待你批准** —— 批准后才进入实现计划阶段
> **上游文档**：[nba-betting-requirements.md](./nba-betting-requirements.md)（增强版提示词 / 需求规格）
> **调研方式**：所有数据源结论均来自**本机实测 curl**，非文档推断；参考实现均**读源码**验证

---

## 一、核心洞察：这个项目的胜负手

你的原始判断是「NBA 球队固定、球员固定，有迹可循」。这个判断**成立，但真正的价值点比你想的更精确**：

> **你不是在预测「谁赢」，你是在预测「盘口线定得对不对」。**

盘口是市场对比赛的**共识定价**。你的模型如果和市场的定价逻辑相同，那你的模型只会和盘口一起错。**价值只来自「模型与市场的分歧」**，而分歧必须可量化。

这决定了三件事：

1. **系统必须持续归档盘口时间序列** —— 一次性的收盘线回测会掩盖「你能不能比市场更早发现价值」
2. **北极星指标是 CLV（closing line value）而非命中率** —— 命中率 55% 的策略可能亏钱，CLV +5% 的策略即使短期输钱也在积累优势
3. **必须做去水（no-vig）处理** —— 博彩公司的水位（vig）通常 4-8%，不去水的话你以为有 3% edge，实际可能是 -2%

---

## 二、系统分层架构

```
┌─────────────────────────────────────────────────────────────┐
│  L6  交付层    飞书/钉钉推送 · Web 面板 · CLI 报告           │
└─────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────┐
│  L5  推荐层    硬门槛过滤 → Value Score 排序 → Top-N + 理由链 │
└─────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────┐
│  L4  推理层    LangGraph 编排：                              │
│                StatsModel(数值) → ScriptModel(剧本)         │
│                → LLM Analyst(理由生成) → Judge(一致性校验)   │
└─────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────┐
│  L3  特征层    TeamForm · PlayerForm · Pace · Script · H2H   │
└─────────────────────────────────────────────────────────────┤
│  L2  模型层    TotalsModel(分位回归) · QuarterModel · PaceModel│
└─────────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────────┐
│  L1  数据层    采集器(CDN/ESPN) · 归档快照 · 清洗 · 特征存储  │
└─────────────────────────────────────────────────────────────┘
```

**依赖方向严格向下**。L4 可以调 L2，但 L2 **绝不**调 L4 —— 数值计算不能依赖 LLM，否则无法回测、无法复现。

---

## 三、数据层设计

### 3.1 采集器（Collector）设计

统一接口，多源实现：

```python
class BaseCollector(Protocol):
    def fetch_scoreboard(self) -> list[GameSnapshot]: ...
    def fetch_odds(self) -> list[OddsSnapshot]: ...
    def fetch_boxscore(self, game_id: str) -> BoxScore | None: ...
    def fetch_playbyplay(self, game_id: str) -> list[PlayAction]: ...
```

| 实现 | 状态 | 提供 | 用于本项目 |
|---|---|---|---|
| `TheOddsGapCollector` | ✅ **已实测可用** | **totals**（over/under）+ opening/closing + Pinnacle 开盘线 + movement_pp | ⭐ **主盘口源（历史回测）** |
| `NbaCdnCollector` | ✅ **已实测可用** | 比分、盘口（**仅 2way/spread**）、boxscore、play-by-play、历史 boxscore | 比分 + 球员/球队统计（盘口部分弃用） |
| `EspnCollector` | ✅ **已实测可用** | 赛程（跨赛季、单队 83 场）、boxscore 交叉校验 | 赛程 + 校验（core API 备源待验证 totals） |
| `StatsNbaCollector` | ❌ **已实测失败** | — | 不实现（留作未来住宅 IP 方案） |
| `BalldontlieCollector` | ❌ 需 Key | — | 不实现 |

> **由于只做大小分，采集器职责重新划分**：
> - **盘口** → `TheOddsGapCollector` 独家负责
> - **比分 / boxscore / playbyplay** → `NbaCdnCollector` 独家负责
> - **赛程 / 交叉校验** → `EspnCollector`
> - NBA CDN 的 `spread` 盘口**不再采集**（用不上，且会分散精力）

**统一 HTTP 层** —— 所有采集器共享：

```python
# backend/collectors/http.py
from curl_cffi import requests

NBA_HEADERS = {
    "Referer": "https://www.nba.com/",
    "Origin": "https://www.nba.com",
    "User-Agent": "Mozilla/5.0 ... Chrome/131.0.0.0 Safari/537.36",
}

def fetch_json(url, params=None, timeout=30):
    """TLS 指纹伪装请求。普通 requests 会 403，实测已验证。"""
    resp = requests.get(url, headers=NBA_HEADERS, params=params,
                        impersonate="chrome", timeout=timeout)
    resp.raise_for_status()
    return resp.json()
```

> ⚠️ **实现警示**：本机 `python3` 指向 Python 3.14（framework build），**stdout 在管道下被吞**（实测 `python3 -c "print('x')"` 无输出但 exit 0）。`curl_cffi` 装在 `/usr/bin/python3`（3.9.6）和 3.12 上。**项目必须固定解释器**，推荐 `python3.12` + `venv`，并在 `Makefile` 里显式声明。

### 3.2 数据模型（SQLAlchemy）

```python
# 核心表设计
class Game(Base):            # 一场比赛一行
    game_id: str            # PK, "0022500001"
    season: str             # "2025-26"
    game_date: date
    home_team_id: int       # NBA 稳定 teamId
    away_team_id: int
    home_score: int | None
    away_score: int | None
    status: str             # scheduled/final
    ...

class Team(Base):            # 30 队
    team_id: int            # PK, NBA 稳定 ID
    tricode: str            # OKC
    city / name / conference

class Player(Base):         # 球员
    person_id: int          # PK, NBA 稳定 personId
    team_id: int | None
    ...

class PlayerGameStat(Base): # 球员单场表现（历史训练数据主表）
    # CDN boxscore 实测 33 个字段，关键项（部分）：
    game_id: str
    person_id: int
    minutes: float
    points: int
    fga / fgm / fg3a / fg3m
    fta / ftm
    assists / rebounds / steals / blocks / turnovers
    plus_minus: float
    starter: bool
    # 剧本相关（CDN 实测存在，用于 ScriptModel）
    points_in_paint: int | None
    points_second_chance: int | None
    points_fast_break: int | None
    rebounds_offensive: int | None
    # 索引: (person_id, game_id), (game_id)

class TotalLine(Base):      # ★ 总分盘口线（每家公司每条线一行）
    id: int                 # PK
    game_id: str            # 关联 Game
    source: str             # "theoddsgap" / "kaggle" / "espn_core" / "self"
    book: str               # draftkings / fanduel / pinnacle / espnbet ...
    line: float             # 盘口线, e.g. 218.5
    side: str               # "over" | "under"          ← 只做这两侧
    open_odds: float        # 开盘价（美式）
    open_ts: datetime | None
    close_odds: float | None   # 收盘价
    close_ts: datetime | None
    movement_pp: float | None  # 概率点移动
    is_pinnacle_open: bool  # 是否为 Pinnacle 开盘基准
    # 索引: (game_id, source), (game_id, book, line)

class OddsSnapshot(Base):   # ★ 自建实时盘口归档（时间序列，本项目长期资产）
    id: int                 # PK
    game_id: str
    captured_at: datetime   # 采集时刻（UTC）
    source: str
    book: str
    line: float | None      # 当前盘口线
    opening_line: float | None  # 开盘线
    odds: float             # 当前赔率（十进制）
    opening_odds: float | None
    trend: str | None       # up/down
    # 索引: (game_id, captured_at), (game_id, book)
```

> **关键设计**：`OddsSnapshot` 每次轮询插入**新行**（append-only 时间序列），不做 UPDATE。
> 这样可以算出「开盘线 → 当前线」的移动轨迹，也能算出「市场共识漂移速度」。
>
> **`TotalLine` 与 `OddsSnapshot` 的分工**：
> - `TotalLine` = **已结束比赛**的完整开盘/收盘轨迹（来自 theoddsgap / Kaggle），用于回测
> - `OddsSnapshot` = **进行中/未来比赛**的实时归档（自建），用于每日推荐 + 未来回测

### 3.3 归档调度（The Most Important Part）

```yaml
# config/schedule.yaml
polling:
  odds:            # 盘口轮询频率
    off_season: "30m"
    pre_game_1h: "5m"    # 赛前 1 小时内加密
    pre_game_10m: "1m"   # 赛前 10 分钟
  scoreboard:
    during_game: "30s"   # 比赛中比分
    pre_game: "10m"
  boxscore:
    after_final: "once"  # 赛后拉一次，落库
  historical_backfill:
    cron: "0 3 * * *"     # 每天凌晨 3 点回填前一天
```

**为什么必须自己归档**：

| 方案 | 回测诚实性 | 成本 | 结论 |
|---|---|---|---|
| 第三方历史盘口 API | ⚠️ 反映对方采集质量，你无法验证 | 付费 | 兜底方案 |
| **自建归档** | ✅ 完全可信，且**是你自己的独家数据资产** | 免费 | **主方案** |
| 事后回忆 | ❌ 严重前视偏差 | — | 禁止 |

**6 个月后**，你就拥有市面上没人有的东西：一份**你自己系统实时采集的、带完整时间戳的盘口时间序列**。这是「开盘 vs 现在」的偏差能变成 alpha 的唯一原因。

---

## 四、模型层设计

### 4.1 总分模型（TotalsModel）—— 核心

**关键设计决策：输出分布，不是点估计。**

因为 EV 计算需要的是 `P(total > line)`，不是 `E[total]`。点估计 + 假设正态分布是常见错误（真实总分分布有偏度、且有「垃圾时间截断」特征）。

```python
# backend/models/totals_model.py
class TotalsModel:
    """
    预测最终总分的条件分布 P(total | features)
    输出：分位数 [P05, P25, P50, P75, P95] + 均值 + 标准差
    """
    def predict_distribution(self, features) -> TotalDistribution: ...
    def prob_over(self, dist, line) -> float:
        """P(total > line)，考虑 push（line 为 .5 整数时无 push）"""
```

**技术路线**：
1. **基线**：`pace × offensive_efficiency` 分解
   ```
   expected_total ≈ (home_pace + away_pace)/2 
                 × (home_off_rating + away_def_rating)/2 / 100
                 × 100 + 对称项
   ```
2. **主模型**：**分位数回归**（LightGBM quantile objective 或 `sklearn` 的 `GradientBoostingRegressor(loss="quantile")`）
   - 分别训练 P05/P25/P50/P75/P95 五个分位数模型
   - 天然输出分布，且比高斯假设更贴合真实
3. **可选增强**：把「分节得分之和」作为特征（见 §4.2）

**特征清单**

| 类别 | 特征 | 来源 |
|---|---|---|
| 节奏 | `pace_5`, `pace_10`, `pace_20`（指数衰减加权） | 历史 boxscore |
| 效率 | `ortg_home`, `ortg_away`, `drtg_home`, `drtg_away`（分主客场） | 历史 boxscore |
| 近期状态 | `ortg_last5`, `pace_last5`, 加权偏离基线的幅度 | 历史 |
| 人员 | `starter_out_weight`（主力缺阵的得分权重占比） | roster 对比 |
| 人员 | `key_player_minutes_delta`（核心球员近 5 场上场时间变化） | boxscore |
| 人员 | `on_off_net_rating`（主力组合的历史净效率） | boxscore |
| 休息 | `rest_days_home/away`, `back_to_back`, `3_in_4` | 赛程 |
| 赛程 | `opp_strength`（对手对手的强度） | 历史 |
| 主场 | `home_court_advantage` | 历史（分赛季估） |
| 市场 | `market_total`（盘口线本身！**最重要的单一特征**） | 盘口 |

> ⚠️ **关于「盘口作为特征」的诚实说明**：
> 把盘口线喂给模型会让模型「学会市场」，这既是好事（市场有信息）也是危险（你只是在复制市场，无法产生 edge）。
> **解法**：模型**必须**能在**不使用盘口**的情况下独立给出一个预测（记为 `model_raw`），
> 然后把 `model_raw` 与 `market_total` 的差异作为**特征之一**再训练一个「修正模型」。
> 这样才能区分「模型本身有信息」和「模型只是在跟随市场」。

### 4.2 分节模型与剧本（QuarterModel / ScriptModel）

这是你要的「分析每场比赛的剧本」的技术实现。

```python
# backend/models/quarter_model.py
class QuarterModel:
    """预测每节得分分布 Q1..Q4(+OT)"""
    def predict_quarters(self, features) -> list[QuarterDistribution]: ...
```

**思路**：
1. 训练 4 个分位回归模型（或一个多输出模型），分别预测 Q1/Q2/Q3/Q4
2. 总分 = Σ 各节（分布可加性近似，但要用模拟法处理联合分布）
3. **剧本特征（Script Features）** —— 这是关键创新点：

| 剧本类型 | 检测方法 | 对总分的影响 |
|---|---|---|
| **快节奏对攻** | 双方 `pace` 都高、`ortg` 都高 | 总分 ↑↑ |
| **防守绞杀** | 双方 `drtg` 都强 | 总分 ↓↓ |
| **单边刷分** | 一方 `pace` 高另一方低，且弱方 `drtg` 差 | 总分 ↑（弱方防不住） |
| **核心球员炸裂** | 核心球员近 3 场 `usage` 骤升 + `TS%` > 0.65 | 总分 ↑ |
| **垃圾时间放大** | 强队 `net_rating` 优势 > 12 | 总分 ↑（末节替补刷分） |
| **垃圾时间锁死** | 弱队摆烂倾向（`pace` 低 + `foul_rate` 低） | 总分 ↓ |
| **伤病重创** | 核心球员缺阵且其 `usage` > 0.25 | 总分 ↓ |
| **背靠背疲劳** | `back_to_back` 且核心球员 `minutes` 高 | 总分 ↓ |

> **你之前研究的「雷霆 + 威斯布鲁克」正落在「垃圾时间放大」这个剧本上**：
> 早期建立领先 → 末节上替补 → 分差被追回甚至逆转。这类剧本是**总分盘的系统性偏差来源**，
> 也正是「剧本分析」比「场均分预测」更有价值的地方。

**蒙特卡洛模拟**：用 §4.1 的总分分布 + §4.2 的分节分布，做 10,000 次模拟，
每次模拟还随机采样「垃圾时间触发点」→ 得到**最终总分的完整模拟分布**，
比「正态分布假设」准确得多。这就是 `matsonj/nba-monte-carlo` 那个仓名字的灵感来源
（虽然该仓实际是 BI 演示，不含此实现）。

### 4.3 球员状态模型（PlayerForm）—— 你的核心资产

```python
# backend/features/player_form.py
@dataclass
class PlayerForm:
    person_id: int
    # 基线
    ppg_20: float           # 近 20 场场均
    ts_pct_20: float        # True Shooting%
    usage_20: float
    # 状态（相对基线的偏离）
    hot_streak: int         # 连续高于基线的场次
    cold_streak: int
    form_delta_pts: float   # 近 5 场 ppg - 基线 ppg
    form_delta_ts: float
    # 可用性
    games_last_7: int       # 近 7 场出场数 → 低于 5 大概率伤停
    last_game_played: date | None
    # 角色
    role: str               # "star" / "starter" / "rotation" / "bench"
    expected_minutes: float
    # 贡献预测
    expected_points: float
    variance: float         # 得分方差 → 影响总分分布尾部
```

**状态标签规则（可解释、可测试）**

| 标签 | 判据 |
|---|---|
| `HOT` | 近 3 场场均得分 ≥ 基线 × 1.15 且 TS% ≥ 0.60 |
| `COLD` | 近 3 场场均得分 ≤ 基线 × 0.85 且 TS% ≤ 0.50 |
| `INJURED` | 近 7 场出场 ≤ 3，且近 3 场出场 0 |
| `RETURNING` | 缺席 ≥ 3 场后今天重新出现在预期首发中 |
| `QUESTIONABLE` | 近 7 场出场 ≤ 4（低于正常轮换密度） |

**把球员状态接到总分**：
```
expected_total = base_total 
               + Σ_over_rotating_players (expected_points_delta)
               + Σ_over_players (variance contribution)
```
其中每个上场球员的 `expected_points_delta` 来自其状态偏离，并按 `expected_minutes` 加权。

### 4.4 AI 分析层（LangGraph 编排）

**核心原则：LLM 不产出数字。**

```
                  ┌─────────────────────┐
                  │  StatsModel         │  产出数值（可复现）
                  │  → TotalDistribution │  ← 唯一数字来源
                  └──────────┬──────────┘
                             │
                  ┌──────────▼──────────┐
                  │  ScriptModel        │  剧本分类（规则 + 阈值）
                  │  → ScriptProfile    │  ← 数字 + 标签
                  └──────────┬──────────┘
                             │
        ┌────────────────────▼────────────────────┐
        │  LLM Analyst                             │
        │  输入：结构化摘要（不含原始 PBP）        │
        │  输出：理由链 + 失效条件（纯文本/JSON）   │
        └────────────────────┬────────────────────┘
                             │
                  ┌──────────▼──────────┐
                  │  Judge               │  校验：理由里引用的数字
                  │  （规则 + 数值比对）  │  必须与 StatsModel 输出一致
                  └──────────┬──────────┘
                             │
                  ┌──────────▼──────────┐
                  │  Selection           │  EV 门槛 + 排序
                  └─────────────────────┘
```

**Judge 是防幻觉的关键**：LLM 说「雷霆近 5 场 ORtg 达到 122」，Judge 就去核对 StatsModel 的实际数值，
对不上就**拒绝该条推荐**。这比「请 LLM 不要编数字」的提示词工程可靠得多。

**给 LLM 的输入是结构化摘要**，例如：

```json
{
  "game": "OKC vs DEN, 2026-11-28",
  "market": {"type": "total", "line": 232.5, "open_line": 230.5},
  "model": {
    "total_mean": 238.4, "total_std": 11.2,
    "p_over_232_5": 0.612, "p_under_232_5": 0.388,
    "p05": 214, "p95": 259
  },
  "quarters": [{"q": 1, "mean": 58.1, "std": 10.2}, "..."],
  "script": {"tags": ["pace_up", "garbage_time_boost"], "confidence": "B"},
  "teams": {
    "OKC": {"ortg_last5": 121.3, "pace_last5": 112.8, "rest_days": 1,
            "key_out": [{"name": "...", "usage": 0.27, "expected_points": 22.1}]},
    "DEN": {"ortg_last5": 115.2, "pace_last5": 108.1, "rest_days": 3, "key_out": []}
  },
  "market_implied": {"over_prob_no_vig": 0.524, "vig": 0.045},
  "edge": {"over": 0.088, "under": -0.088},
  "ev": {"over": 0.0595, "under": -0.0375}
}
```

LLM 的任务是把这些变成人话，并指出**哪些因素是模型可能漏掉的**（比如「Denver 明天是背靠背第二场但核心球员上场时间正常」）。

---

## 五、推荐层设计

### 5.1 去水（No-Vig）处理 —— 必须先做

```python
# backend/recommend/no_vig.py
def implied_prob_no_vig(odds_over: float, odds_under: float) -> tuple[float, float]:
    """
    博彩公司水位去除。
    raw_over = 1/odds_over, raw_under = 1/odds_under
    overround = raw_over + raw_under   # 通常 1.04 ~ 1.08
    return raw_over/overround, raw_under/overround
```

**为什么必须做**：如果盘口是 over 1.91 / under 1.91，市场真实概率是 50%/50%（vig 4.8%）。
不去水直接用 `1/1.91 = 0.5236` 当作 over 概率，会让你误判有 2.4% 的 edge —— 而这 2.4% 全是水位。

> **只做大小分的好处**：over 和 under 两侧价格**必然成对存在**（同一行数据里），
> 去水计算天然完整，不像让分盘还需要跨公司配对。

**跨公司共识线（consensus line）**：不同公司盘口线可能差 0.5-2 分。
取**中位数线**作为市场共识，而不是简单平均（对异常值更鲁棒）。

```python
def consensus_total_line(lines: list[float]) -> float:
    """市场共识总分线：中位数（对 st line 更鲁棒）"""
    return statistics.median(lines)
```

### 5.2 价值分与硬门槛

```python
@dataclass
class ValueScore:
    ev_pct: float          # 期望值: p*odds - 1
    edge: float            # 模型概率 - 市场无水概率
    clv_proxy: float       # 与收盘共识的预期差
    confidence: str        # A/B/C
    data_quality: float    # 0~1
    rank_score: float      # 排序用
```

**入选硬门槛（全部满足才进推荐）**

| # | 条件 | 阈值 | 理由 |
|---|---|---|---|
| 1 | `ev_pct` | ≥ +3% | 覆盖模型误差 + 水位 |
| 2 | `edge`（无水后） | ≥ +1.5pp | 防止高水盘口虚高 edge |
| 3 | 盘口报价家数 | ≥ 2 | 防 stale line / 单一公司错价 |
| 4 | 数据完整度 | ≥ 95% | 缺核心球员数据就降级 |
| 5 | 模型置信区间宽度 | 排除尾部 | 模型自己都不确定的不推 |
| 6 | 剧本置信度 | ≥ B | 剧本盲区不推 |

**排序**
```
rank_score = 0.35·z(ev_pct) + 0.25·z(edge) 
           + 0.20·z(confidence_score) + 0.20·z(data_quality)
```

**输出**：Top 1（**今天最该买**）+ Top N 备选，每条含完整理由链。

### 5.3 输出格式

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
🏀 今日推荐 · 2026-11-28 · 11 场比赛分析
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

🥇 TOP 1
   OKC vs DEN   |  总分盘 (Total)
   方向：OVER 232.5   赔率 1.910 (FanDuel)
   
   模型总分：238.4  (P05 214 / P95 259)
   P(Over 232.5) = 61.2%
   市场无水概率  = 52.4%   (水位 4.5%)
   ➜ Edge = +8.8pp    EV = +5.95%
   置信度：B      数据完整度：98%
   
   📋 理由
   1. OKC 近 5 场 ORtg 121.3 / Pace 112.8，均高于赛季基线
   2. DEN 主力 X 缺阵，其 usage 0.27 → 预计损失 22.1 分
   3. 盘口从 230.5 升到 232.5，机构在上调，市场跟随但未到位
   4. 剧本标签：pace_up + garbage_time_boost（OKC 净效率 +14.2）
   
   ⚠️ 失效条件：若 DEN 变阵 X 回归首发，或上半场 DEN 得分 > 60，则放弃
   📊 回测：2025-26 同类信号 87 场，CLV +3.2pp，命中率 56.3%
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

---

## 六、回测设计（最容易被做错的地方）

### 6.1 三个致命陷阱

| 陷阱 | 后果 | 对策 |
|---|---|---|
| **随机切分 train/test** | 严重前视偏差（用未来数据训练） | **严格按时间切分**，训练集永远早于验证集 |
| **用最终收盘线回测「赛前推荐」** | 假设你能在收盘前拿到收盘价 | 用**归档时间序列**中「决策时刻」的线 |
| **幸存者偏差** | 只回测当前 30 队 | 保留历史球队（已迁址/改名/破产） |

### 6.2 时间序列回测协议

```python
# backend/backtest/splitter.py
def walk_forward_splits(seasons, min_train_seasons=3):
    """
    滚动前推验证（walk-forward），不是随机切分。
    2022-23 → 训练
    2023-24 → 训练 + 验证
    2024-25 → 训练 + 验证
    ...
    """
```

**决策时刻定义**（关键）：
- 模拟「赛前 T-60 分钟」的决策 → 用 T-60 时刻归档的盘口线 + 当时可得的全部数据
- 模拟「开盘时」决策 → 用 opening line
- 分别评估两种口径

### 6.3 评估指标

| 指标 | 含义 | 目标 |
|---|---|---|
| **CLV** | 拿到的价 vs 市场最终收盘价 | **> 0（核心）** |
| 命中率 | 方向猜对比例 | > 52% |
| ROI | 收益 / 投注额 | > 0 |
| MAE | 总分预测平均绝对误差 | 优于「赛季均值 + 15」基线 |
| Brier Score | 概率校准 | < 0.24 |
| 最大回撤 | 最差连败 | 可控 |
| 样本量 | 场次数 | **≥ 300** 才敢下结论 |

> **诚实的期望管理**：NBA 盘口市场非常高效。学术界和从业者的普遍经验是，
> **大多数个人/小团队模型在扣除水位后是负 EV 的**。
> 这个项目的正确定位不是「找到稳赢的盘口」，而是：
> 1. **筛掉**看起来有 edge 但实际是幻觉的盘口（这本身有价值）
> 2. 在**少数有结构性优势**的细分场景找到正 EV（例如特定剧本 + 特定盘口移动方向）
> 3. 持续积累 CLV，验证长期是否转正
>
> **设计必须支持「诚实报告为负」这个结局**，而不是把指标设计成必然好看。

---

## 七、技术栈与目录结构

### 7.1 依赖清单

```txt
# backend/requirements.txt
curl_cffi>=0.13        # ★ TLS 伪装，必需
fastapi>=0.104         # 复用 trend-fusion
uvicorn>=0.24
pydantic>=2.0
sqlalchemy>=2.0
pandas>=2.0
numpy>=1.24
scikit-learn>=1.3
lightgbm>=4.0          # 分位回归（可选，可用 sklearn 替代）
langgraph>=0.0.40      # 复用 trend-fusion
langchain>=0.1
apscheduler>=3.10
requests>=2.30
tomli>=2.0             # 配置
pytest>=7.4
```

### 7.2 目录结构

```
nba-betting/
├── backend/
│   ├── app.py                    # FastAPI 入口
│   ├── core/
│   │   ├── config.py             # 配置加载
│   │   ├── db.py                 # SQLAlchemy engine/session
│   │   ├── logging.py
│   │   └── schema.py             # Pydantic 数据契约
│   ├── collectors/
│   │   ├── http.py               # ★ curl_cffi 统一封装
│   │   ├── base.py               # Protocol
│   │   ├── nba_cdn.py            # 比分/boxscore/pbp（不做盘口）
│   │   ├── oddsgap.py            # ★ totals 盘口主源
│   │   ├── espn.py               # 赛程 + 交叉校验 + 实时盘口备源
│   │   └── scheduler.py          # 轮询编排
│   ├── models/                   # SQLAlchemy ORM
│   │   ├── game.py team.py player.py
│   │   ├── stats.py
│   │   ├── totals.py             # ★ TotalLine + OddsSnapshot
│   │   └── recommendation.py
│   ├── features/
│   │   ├── team_form.py
│   │   ├── player_form.py        # ★ 球员状态（核心资产）
│   │   ├── pace.py
│   │   ├── script.py             # ★ 剧本特征
│   │   └── market.py             # 盘口特征 + 去水
│   ├── models_ml/                # 注意：不叫 models/，避免与 ORM 混淆
│   │   ├── totals_model.py       # 分位回归
│   │   ├── quarter_model.py
│   │   ├── simulation.py         # 蒙特卡洛
│   │   └── baseline.py
│   ├── ai/
│   │   ├── graph.py              # LangGraph 定义
│   │   ├── llm_analyst.py        # 理由生成
│   │   ├── judge.py              # ★ 一致性校验
│   │   └── prompts.py
│   ├── recommend/
│   │   ├── no_vig.py
│   │   ├── value_score.py
│   │   ├── filters.py            # 硬门槛
│   │   └── daily_picks.py
│   ├── backtest/
│   │   ├── splitter.py           # walk-forward
│   │   ├── evaluation.py
│   │   └── clv.py
│   └── cli.py
├── data/
│   ├── nba.db                    # SQLite
│   └── archive/                  # 原始 JSON 快照（可重放）
├── tests/
│   ├── collectors/
│   ├── features/
│   ├── models_ml/
│   └── recommend/
├── config/
│   └── schedule.yaml
├── docs/design/
├── docs/plans/
└── Makefile
```

> **命名注意**：ORM 用 `models/`，ML 模型用 `models_ml/`。避免 `models` 这个词在两种含义间打转
> （参考实现 kyleskom 用了 `Models/` 存权重、`src/` 存代码，也有混用问题）。

---

## 八、里程碑与验收标准

| 阶段 | 交付 | 验收标准（可验证） |
|---|---|---|
| **M0** 采集底座 | CDN/ESPN 采集器 + ORM + 归档调度 | `pytest` 全绿；**连续 7 天自动运行，0 失败率**；`OddsSnapshot` 表有真实时间序列 |
| **M1** 历史回填 | 回填脚本 | 2022-23 至今 ≥ 5,000 场 box score 入库（可 `SELECT COUNT(*)` 验证） |
| **M2** 特征与基线 | TeamForm / PlayerForm / Script 特征 | 单测覆盖每个特征；特征无前视（用 `game_date` 严格过滤） |
| **M3** 总分模型 | 分位回归 + 蒙特卡洛 | walk-forward 回测 MAE **优于基线**；Brier < 0.24 |
| **M4** 推荐层 | 去水 + EV + 门槛 + 排序 | 回测输出完整指标表；**CLV 正负如实报告** |
| **M5** AI 分析层 | LangGraph + LLM + Judge | Judge 能拒绝至少 1 个故意注入的错误理由（**写测试证明**） |
| **M6** 产品化 | FastAPI + 推送 + 定时 | 连续 10 天自动产出推荐清单 |
| **M7** 纸面交易 | 前瞻记录 | ≥ 50 场真实推荐记录 + 完整结果统计 |

**M3 的 MAE 基线定义**（必须超越，否则模型无价值）：
```
baseline_mae = MAE(赛季平均总分 + 双方 pace 调整)
```
如果模型 MAE 打不过这个朴素基线，**说明 ML 没带来价值**，应如实报告。

---

## 九、关键风险与对策

| 风险 | 概率 | 影响 | 对策 |
|---|---|---|---|
| **免费层 totals 数据量不足** | 中 | 中 | theoddsgap 样本周仅 43 场 → 叠加 Kaggle 1,315 场；订阅 ~$79/月可拿全量，但**先验证再付费** |
| **theoddsgap `earliest_*` ≠ 市场第一口价** | **已确认** | 中 | 用 `pinn_open_*`（Pinnacle 开盘，9/28 时间戳）作为锐盘基准；开盘分析降权处理 |
| **实时 totals 盘口缺源** | 中 | 中 | ESPN core API 待验证；主方案 = 自建归档（5-10 分钟轮询） |
| NBA CDN 改版 | 中 | 高 | 采集器做 schema 校验 + ESPN 降级 + 告警 |
| 模型跑不赢市场 | **高** | 高 | 设计支持「诚实报告为负」；CLV 作为北极星 |
| 前视偏差 | 中 | **致命** | 严格的 `as_of` 时间戳机制，每个特征带 `available_at` |
| LLM 编造数字 | 中 | 中 | Judge 校验（写测试证明能拦住） |
| 伤病信息缺失 | 高 | 中 | 初期用「近 7 场出场数」反推；后续接新闻源 |
| 博彩公司水位吃掉 edge | 高 | 高 | 去水 + EV ≥ 3% 门槛 |
| Kaggle 数据集下载方式不确定 | 中 | 低 | 实测直连 404，实现时确认 `kaggle` CLI 或网页流程 |

**「as_of」时间戳机制**（防前视偏差的核心设计）：

```python
# 所有特征查询必须带 as_of 参数
def team_form_at(team_id: int, as_of: datetime) -> TeamForm:
    """只使用 as_of 时刻已可得的数据"""
    games = session.query(Game).filter(
        Game.team_id == team_id,
        Game.game_date < as_of.date(),      # ★ 严格早于
        Game.status == 'final',
    )
```

---

## 十、需要你拍板的决策点

这些直接决定 M0-M2 的实现方式，**我给出推荐但需要你确认**：

### 决策 1：盘口数据源 ✅ **已解决（2026-11-28）**

用户明确「**只做大小分，不做让分**」后，专项 hunt 找到**免费、无需 Key** 的 totals 源：

| 源 | 免费？ | 实时？ | totals？ | 开盘线？ | 定位 |
|---|---|---|---|---|---|
| **`theoddsgap.com` CSV** | ✅ 免 Key | ❌ 归档 | ✅ 7,514 行 | ✅ **Pinnacle 开盘线** | **主源 · 历史回测** |
| **Kaggle `nba-closing-lines-ats-2025-26`** | ✅ 免 Key | ❌ | ✅ 1,315 场 | ✅ | **训练集 + 早期回测** |
| **ESPN core API** | ✅ | ✅ | ❓ 待验证 | ❓ | 备源 · 实时盘口 |
| **NBA CDN** | ✅ | ✅ | ❌ 只有 spread | ✅ | 实时比分（不做盘口） |
| **自建归档** | ✅ | ✅ | 取决于源 | 取决于源 | **长期独家资产** |

**免费层实测数据量**：theoddsgap 样本周 = 43 场 × 7,514 totals 行 × 20 家公司。

**→ 结论：v1 不需要付费。** 决策 1 关闭，按「需求文档 §5.4 + §5.5」组合拳实施。

> **给用户的实际建议**：先跑通 v1（免费），用真实的 CLV 数字说话。
> 如果 1-2 个月后 CLV 确实为正，再考虑订 `the-odds-api.com`（~$79/月）拿全量历史 + 实时滚球 + 球员 props。
> **不要在还没验证架构有效性之前就付钱。**

### 决策 2：v1 盘口范围 ✅ **已定（用户决策）**

> **用户明确：「不做让分，只做大小分」**

**这个决策有 3 个连锁影响**，架构已相应调整：

| 影响 | 调整 |
|---|---|
| **去掉 spread 相关的所有代码** | 特征工程、EV 计算、门槛逻辑只保留 over/under 两侧 |
| **数据源重心转移** | NBA CDN 的盘口（只有 2way/spread）**降级为非盘口用途**；主盘口源换成 theoddsgap / Kaggle / ESPN core |
| **模型目标更纯粹** | 总分模型（TotalsModel）成为**唯一核心模型**，不再需要并行维护 moneyline / spread 模型 |

**保留的不变量**：去水（no-vig）—— over 和 under 两侧都有数据，去水必须做。

**这其实是个好事**：
- 单一盘口类型 → 模型更专注，回测更干净
- 你的历史经验（买大分）直接迁移
- 不做让分 → 少了一类「需要判断强弱对比」的难题，专心做「节奏 + 效率 + 人员状态」

### 决策 3：交付形式 ✅ **已定（用户采纳推荐，2026-11-28）**

> **选 D：飞书/钉钉机器人推送 + CLI**

- **A. CLI / 文件**（最快）
- **B. Web 面板**（可视化盘口移动曲线）
- **C. 飞书/钉钉机器人推送**（每日自动到手）
- **D. C + A** ← ✅ **已选**

**落地含义**：
1. 推送层做成**可插拔**（`Notifier` Protocol），飞书/钉钉两个实现，配置切换
2. CLI 是**一等公民**（不只是调试用）—— 每天推送的内容同时落一份本地文件，方便回看
3. **Web 界面推迟**，但 API 层（TASK 15）先设计成能被前端直接消费（同一份 recommendation JSON）
4. 推送内容必须是**自包含**的纯文本卡片（不依赖点开链接）

### 决策 4：模型路线 ✅ **已定（用户采纳推荐，2026-11-28）**

> **选 C：混合**

- **A. 纯统计**（快、可解释、严格可回测）
- **B. 纯 LLM**（灵活但无法严格回测，易幻觉）
- **C. 混合**（统计算数值 + LLM 做剧本解读和理由生成）← ✅ **已选**

**落地含义**：
1. **TotalsModel 产出数值**（预测总分 + 分位数区间）→ 这是唯一进回测的东西
2. **LLM 只做两件事**：① 用剧本/人员状态数据生成人话理由 ② 解释「为什么这场的盘口偏离模型」
3. **LLM 绝不产出数字** —— Judge 校验（数字必须能追溯到 SQL 查询结果）
4. **回测只跑统计部分** —— LLM 链路不进回测（LLM 不确定性会污染指标）
5. LLM 不可用时**降级为纯模板文案**，不阻塞出单

### 决策 5：是否并行派多个子代理开发 ✅ **已定（用户采纳推荐，2026-11-28）**

> **选 A：我单线程串行做**

- **A. 我单线程串行做**（质量可控，冲突少）← ✅ **已选**
- **B. 派 2-3 个子代理并行**（快，但需要仔细处理冲突）

**理由**：M0-M2 高度耦合（采集器 → ORM → 特征），并行收益不大。等 M3 之后（模型/AI 层/回测层解耦度高）再考虑并行。

**落地含义**：全部在 `CODE/nba-betting/` 单一分支串行推进，每个 TASK 独立 commit。

---

## 十一、批准后的执行路径

```
批准设计
   ↓
写实现计划 docs/plans/nba-betting-implementation-plan.md
   ↓  （按 writing-plans skill 规范，任务可独立执行）
TASK 1  项目骨架 + 配置 + DB + 依赖固化（TDD）
TASK 2  HTTP 层 + curl_cffi 封装（含 403 回归测试）
TASK 3  ORM 模型 + 迁移（Game/Team/Player/PlayerGameStat/TotalLine/OddsSnapshot）
TASK 4  CDN 采集器（比分/boxscore/pbp）—— 只做统计，不做盘口
TASK 5  TheOddsGap 采集器（totals：over/under + open/close + Pinnacle 开盘）
TASK 6  ESPN 采集器（赛程 + 交叉校验 + core API 实时盘口备源）
TASK 7  归档调度器 + 自建实时盘口快照
TASK 8  历史回填脚本（Kaggle 1,315 场 + CDN 多赛季 boxscore）
TASK 9  特征层（TeamForm / PlayerForm / Script / Market 共识线 + 去水）
TASK 10 TotalsModel（分位回归）
TASK 11 QuarterModel + 蒙特卡洛
TASK 12 ValueScore + 门槛 + 排序（只做 over/under）
TASK 13 walk-forward 回测 + CLV
TASK 14 LangGraph + LLM Analyst + Judge
TASK 15 FastAPI + CLI
TASK 16 推送集成
   ↓
端到端验证：真实采集 → 回测 → 出今日推荐清单
```

每个任务遵循：**先写失败测试 → 最小实现 → 跑测试 → 证据**。

---

## 附录：调研证据索引

| 结论 | 证据 |
|---|---|
| CDN 比分/盘口可用 | `curl_cffi` + `impersonate="chrome"` → HTTP 200，20 场，含 `opening_spread` |
| 普通 requests 403 | `curl` 直连 → `Access Denied`（Akamai `errors.edgesuite.net`） |
| CDN 有跨赛季历史 boxscore | 实测 `0022300220`/`0022400120`/`0022500001`/`0022600001` 全部 200 + 真实比分 |
| stats.nba.com 不可用 | 返回 NBA.com HTML 错误页（`<title>The official site of the NBA`） |
| ESPN 可用 | `scoreboard` 200、`summary` 200、`teams/okc/schedule` 200（83 场） |
| ESPN 无盘口 | `competitions[].odds` 实测 `None` |
| balldontlie 需 Key | HTTP 401 |
| 参考实现可借鉴 | 已读 `Create_Games.py` / `Expected_Value.py` / `Kelly_Criterion.py` 源码 |
| Monte Carlo 仓不适合 | README + 目录树确认是 dbt/DuckDB/Evidence BI 演示 |
| 本机 Python 陷阱 | `python3` (3.14) 管道下 stdout 静默；`/usr/bin/python3` (3.9.6) 有 curl_cffi |

---

**请确认以下内容后，我进入实现计划阶段：**
1. §10 的 5 个决策点
2. 设计整体是否认可，有无要调整的
