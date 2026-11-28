# NBA 盘口推单系统 — 增强版提示词（Enhanced Prompt）

> **用途**：这份提示词是项目的**权威需求规格**（Single Source of Truth）。
> 后续所有设计文档、实现计划、代码注释都应引用它，而不是引用原始口头描述。
> **版本**：v1.0 · 2026-11-28
> **状态**：已由用户原始描述增强而成，待用户确认后进入设计阶段

---

## 0. 原始需求 vs 增强后（变更对照）

用户原始描述有三个模糊点，本节先固定下来，避免实现期反复：

| # | 原始表述 | 增强后的明确含义 | 依据 |
|---|---|---|---|
| 1 | 「NBA 比赛球队固定，球员固定，有迹可循」 | **球队/球员身份高度可预测**（唯一变动因素是伤病、轮休、交易），因此**可建模**的是「阵容变化 + 近期状态 + 对手匹配度」，而不是「预测意外」 | 数据可得性验证 |
| 2 | 「做 NBA 盘口的推单」 | 系统**输出的是推荐**（哪个盘口、哪一边、为什么），**不执行下注**。下注由用户手动完成 | 用户要求「挑出最好买的那场球赛的最好的盘口」 |
| 3 | 「主要做总分比分…买大分的球队的总分大」 | **主攻盘口 = 大小分（Totals/Over-Under）**，这是用户的历史强项领域；让分/胜负**明确排除** | 用户明确「不做让分，只做大小分」（2026-11-28） |

---

## 1. 项目目标（What）

构建一个 **NBA 盘口分析与推荐系统**，在每个比赛日：

1. **自动采集** NBA 实时比分、历史比赛、球员数据、盘口开盘/滚盘数据
2. **建模** 每支球队的整体状态 + 每名球员的状态/得分能力
3. **用 AI 分析**这些数据，输出对盘口的预测判断
4. **筛选出当天最好买的一场球 + 最好的那个盘口**，并给出可解释的推荐理由

### 成功的定义（Definition of Done）

不是「模型跑起来了」，而是：

- 系统在**每个比赛日自动运行**，产出一份「今日推荐」清单
- 每条推荐包含：赛事、盘口类型、方向、盘口线、赔率、**预期价值（EV）**、**置信度**、**理由链**
- **回测证明**：在历史赛季上，该系统的推荐组合的 **ROI / CLV（closing line value）** 为正
- **诚实披露**：系统必须报告自己的命中率、样本量、CLV 表现，不能只报「今天推荐 XX」

---

## 2. 非目标（What NOT to build）

明确排除，避免范围蔓延：

- ❌ **不做让分盘口（Spread）** ← 用户明确决策（2026-11-28）
- ❌ **不做胜负盘口（Moneyline）**
- ❌ 不做下注自动化、不接博彩平台的 API 写入接口、不处理资金
- ❌ 不做实时滚球（in-play）下注建议 —— v1 只做**赛前**盘口
- ❌ 不做 NBA 之外的联赛（WNBA/NCAA/欧洲联赛）
- ❌ 不自建数据采集代理集群 —— 优先用现成的公共端点（见 §5）
- ❌ 不做「预测比赛结果」的展示型产品 —— 核心是**盘口价值判断**

> **只做大小分的战略意义**：
> 1. 模型更专注 —— 总分模型成为唯一核心，不需要并行维护让分/胜负模型
> 2. 回测更干净 —— 单一目标变量（over/under），指标清晰
> 3. 经验直接迁移 —— 用户已有「买大分」的研究积累
> 4. 避开难题 —— 不用判断「强弱对比」和「谁赢」，只判断「节奏 + 效率 + 人员状态」
> 5. **去水天然完整** —— over/under 两侧必然成对存在，不像让分需跨公司配对

---

## 3. 系统分册（Core Capabilities）

### 3.1 数据采集层（Data Layer）

需要四类数据，**每类都必须有明确的主源和备源**：

| 数据类别 | 具体内容 | 用途 |
|---|---|---|
| **实时比分** | 今日赛程、比赛状态（第几节、剩余时间）、双方实时得分 | 判断比赛进程、剧本走向 |
| **历史比赛** | 逐场比赛的 box score（球员级）、分节得分、球队胜负 | 训练样本、回测、球员状态基线 |
| **球员数据** | 场均得分/出手/命中率/助攻/篮板/失误/上场时间、近期状态、近况、伤病 | 球员状态建模（用户历史强项） |
| **盘口数据** | 开盘盘口线（opening）、当前盘口线（current）、赔率、盘口移动方向 | **核心**：识别「开盘 vs 现在」的偏差 = 价值来源 |

**关键需求：滚动归档（Rolling Archive）**

盘口数据是**时效性数据**——今天的开盘线明早就没意义了。因此必须**定时轮询并落盘**：

- 盘口：每 5-10 分钟轮询一次当日全部比赛，保存每次快照（形成时间序列）
- 比分：比赛进行中每 30-60 秒轮询
- 这样才能在**赛后**用真实采集到的开盘线/滚盘线做**诚实的回测**

> ⚠️ **这是整个项目最重要的一条架构决策。**
> 很多同类项目用第三方「历史开盘线 API」回测，但那反映的是别人的采集质量，不是你系统的真实能力。
> 自己从第 1 天开始归档，回测才诚实，且越用越值钱（数据资产随时间累积）。

### 3.2 建模层（Modeling Layer）

分三个层次，**从确定性到不确定性**：

**A. 球队整体状态（Team Form）**

- 进攻效率 / 防守效率（每百回合），分主客场
- 近 N 场加权表现（指数衰减加权，recent games 权重更高）
- 净效率差（Net Rating）、节奏（Pace）、休息天数、近期伤病
- 对手强度调整（schedule-adjusted）

**B. 球员状态（Player Form）** ← **用户的核心资产**

- **基础层**：场均数据、TS%、Usage%、PER 类综合指标
- **状态层**：近 N 场相对基线的偏离（正/负）、效率波动、伤停状态、连续出场/轮休模式
- **关键层**：`Hot / Cold / Injured / Returning` 状态标签
- **位置/角色识别**：starter / 6th man / closer（决定比赛末段剧本）
- **球员对总分的预测贡献**：这是「买大分」的核心 —— 总分 = Σ(每个上场球员的预期得分)，特别关注**可能爆炸的得分点**（比如手感热的射手、突破万端的持球手）

**C. 比赛剧本（Game Scripting）** ← 用户明确想要「分析每场比赛的剧本」

- **分节模型（Quarter-by-Quarter）**：预测每节得分分布，而不是只预测总分
- **剧本分类**：节奏快/慢（pace）、手感热/冷、垃圾时间出现点
- **比赛状态依赖（Game State Dependency）**：分差大时球队如何改变打法（垃圾时间刷分 vs 摆烂 vs 认真打）
  - 这直接影响 **v1 的核心盘口**：第三节末/第四节初的垃圾时间是总分盘的「水」
  - 参考你之前研究的「威斯布鲁克 + 雷霆」—— 那种球队就是「早期拉大分、末节放水」的典型剧本
- **领先方策略**：领先 15 分后是继续打还是轮换 5-8 个替补

> **技术选型提示**：剧本分析天然适合 **LLM + 结构化数据** 的混合架构 ——
> 数值部分（效率、预期得分）交给统计模型，剧本解读交给 LLM 读结构化摘要做推理。
> 这也是你已有 `trend-fusion` 项目里 `langgraph` + 多专家 agent 的复用点。

### 3.3 AI 分析层（AI Layer）

「用 AI 分析数据来对盘口做出判断」的具体化：

**输入**：结构化的比赛摘要（不是原始 700 条 play-by-play）
```
- 双方近 10 场表现、当前阵容与伤停
- 双方对位历史（H2H）总分/分差
- 开盘盘口 vs 当前盘口、赔率与移动方向
- 预测的最终总分分布（均值/标准差/分位数）
- 预测的分节得分分布
```

**输出**：结构化的推荐对象
```json
{
  "game": "OKC vs DEN",
  "market": "totals",
  "side": "over",
  "line": 232.5,
  "odds": 1.91,
  "expected_total": 238.4,
  "ev_pct": 4.2,
  "confidence": "B",
  "reasoning": ["近 5 场双方进攻效率均 >118 ORtg", "Dennis 缺阵削弱雷霆防守", ...],
  "invalidation": "若上半场失分 > 55 则放弃"
}
```

**硬性要求：可解释性**
- 每条推荐必须能追溯到**具体的数字证据**
- 必须给出**失效条件**（invalidation condition）——什么情况下这个推荐不成立
- 不允许「感觉」「大概率」这类无数字支撑的表述

### 3.4 推荐与筛选层（Selection Layer）

「挑出当天最好买的那场球赛的最好的盘口」——需要**明确的排序逻辑**：

**单盘口价值分（Value Score）**
```
EV%           = (模型概率 × 十进制赔率) - 1        # 期望值
CLV Proxy     = 模型隐含概率 vs 市场收盘隐含概率之差   # 相对市场共识的优势
Edge          = 模型概率 - 市场隐含概率（去水后）
Confidence    = f(样本量, 模型置信区间, 阵容确定性, 数据完整性)
```

**单盘口入选条件（硬门槛）**
1. `EV% >= +3%`（可配置）
2. 去水后 `Edge >= 1.5 个百分点`
3. 数据完整度 `>= 95%`（盘口、比分、球员数据都拿到）
4. 至少 2 家博彩公司对同一盘口给出报价（否则可能是 stale line）
5. 模型对该场次有「剧本置信度」评级（避免模型盲区）

**当日推荐排序**
```
Rank = w1·z(EV%) + w2·z(Edge) + w3·z(Confidence) + w4·z(DataQuality)
```
- 输出 Top 1（**当天最该买的一场**）+ Top N（备选）
- 每条都附完整理由链

### 3.5 验证与回测层（Validation Layer）

**没有回测就没有这个项目。** 三层验证：

**L1 — 单元/契约测试**：数据采集器、指标计算、EV 计算的正确性
**L2 — 回测**：
- 时间序列切分（**绝不能随机切分**，有严重前视偏差）
- 用**采集归档的真实开盘线**评估，而非第三方历史数据
- 指标：命中率、ROI、**CLV**（closing line value）、最大回撤
**L3 — 前瞻性纸面交易（Paper Trading）**：
- 系统对**未来真实比赛**输出推荐，人工记录结果
- 至少 50-100 场后才评估是否值得实盘

> **CLV 是这个项目的北极星指标。**
> CLV = 你拿到的价格 vs 市场最终收盘价。CLV 为正说明你比市场更早/更准，
> 即使短期输钱也说明模型有价值。这比命中率诚实得多，也比命中率难得多。

---

## 4. 技术栈（初版，待设计阶段确认）

| 层 | 选型 | 理由 |
|---|---|---|
| 语言 | Python 3.9+ | 数据生态；注意本机 `python3`(3.14) stdout 有问题，**用 `/usr/bin/python3` 或 3.12** |
| HTTP + TLS 伪装 | `curl_cffi` | **必需** —— NBA CDN 对普通 requests 返回 403（已实测） |
| 存储 | SQLite（v1）→ Postgres（v2） | v1 单机够用；归档数据量大后迁移 |
| ORM/查询 | SQLAlchemy 2.x | |
| 数据处理 | pandas + numpy | |
| 统计模型 | scikit-learn + statsmodels | |
| 模型编排 | LangGraph | **复用 trend-fusion 已有依赖** |
| LLM 接入 | 现有项目已有 langchain | **复用** |
| API 服务 | FastAPI + uvicorn | **复用 trend-fusion 已有依赖** |
| 前端 | React + Vite | **复用 trend-fusion 已有栈** |
| 调度 | APScheduler 或 cron | 定时轮询盘口/比分 |
| 测试 | pytest | |

---

## 5. 数据源方案（已实测验证，2026-11-28）

> **所有结论均来自本机实测 curl，非文档推断。**

### 5.1 主源：NBA 官方 CDN（免费、无需 API Key）

| 端点 | URL | 实测结果 |
|---|---|---|
| 今日比分 | `https://cdn.nba.com/static/json/liveData/scoreboard/todaysScoreboard_00.json` | ✅ HTTP 200，11-20 场，含节次/时钟/比分/球队战绩 |
| 今日盘口 | `https://cdn.nba.com/static/json/liveData/odds/odds_todaysGames.json` | ✅ HTTP 200，20 场，含 `opening_spread` + `spread` + `odds_trend` |
| 历史 box score | `https://cdn.nba.com/static/json/liveData/boxscore/boxscore_{gameId}.json` | ✅ HTTP 200（实测 2022-23 / 2023-24 / 2024-25 / 2025-26 多个赛季） |
| 历史 play-by-play | `https://cdn.nba.com/static/json/liveData/playbyplay/playbyplay_{gameId}.json` | ✅ HTTP 200，707 条 actions，含 `2pt`/`3pt`/`freethrow`/犯规/换人 |

**盘口数据结构（实测）**
```json
{
  "markets": [
    { "name": "2way",  "odds_type_id": 1, "books": [...] },
    { "name": "spread","odds_type_id": 4, "books": [...] }
  ],
  "books": [{
    "name": "FanDuel",
    "outcomes": [{
      "type": "home", "odds": "1.910", "opening_odds": "1.909",
      "odds_trend": "up", "spread": "-3", "opening_spread": "-4.5"
    }]
  }]
}
```
- 实测博彩公司：FanDuel / Caliente / Novibet / Mozzartbet / bwin.ES
- ⚠️ **CDN 盘口当前只有 `2way`(胜负) 和 `spread`(让分)，没有 totals(大小分)**

**关键技术要点**
- 必须用 `curl_cffi` 做 **TLS 指纹伪装**（`impersonate="chrome"`），普通 `requests`/`curl` 返回 **403 Access Denied**
- 需带 `Referer: https://www.nba.com/` 与 `Origin`
- `gameId` 格式 `00{SS}{TT}{NNNN}`：`0022500001` = 25-26 赛季第 1 场；`0022600001` = 26-27 赛季第 1 场

### 5.2 备源：ESPN 公开 API（免费、无需 Key）

| 端点 | 实测结果 |
|---|---|
| `/scoreboard?dates=YYYYMMDD` | ✅ 200，任意日期赛程 + 比分 + 状态 |
| `/summary?event={id}` | ✅ 200（400KB），完整 box score |
| `/teams/{abbr}/schedule?season=YYYY` | ✅ 200，**单队 83 场完整赛程** —— 适合逐队拉取全赛季数据 |
| `/teams` | ✅ 200，30 队元数据 |

- ⚠️ ESPN scoreboard 的 `competitions[].odds` 实测为 **None**（不给盘口），所以盘口仍以 CDN 为主源
- 用途：**补赛季赛程 + 交叉校验比分**

### 5.3 已排除的源（实测失败）

| 源 | 结果 | 原因 |
|---|---|---|
| `stats.nba.com/stats/*` | ❌ 返回 NBA 官网 HTML 错误页（非 JSON） | 官方已封锁/改版，需住宅 IP + 更严格伪装 |
| `balldontlie.io` | ❌ HTTP 401 | 免费层现在需要 API Key |
| `cdn.nba.com` 普通 requests/curl | ❌ 403 | 必须 TLS 指纹伪装 |
| `Polymarket` / `Kalshi` gamma-api | ❌ 连接超时 | 网络不可达 |
| `the-odds-api.com`（无 Key） | ❌ HTTP 401 `INVALID_KEY` | 必须付费订阅 |
| `odds-api.io`（无 Key） | ❌ 连接超时 | 网络不可达 |
| `Kaggle` 直连 download API | ❌ HTTP 404 | 需走 `kaggle` CLI 或网页流程 |

### 5.4 ⭐ 大小分（Totals）盘口数据源 —— 已解决

> **2026-11-28 追加实测**：用户明确「只做大小分，不做让分」后，专项 hunt 到**免费、无需 Key** 的 totals 盘口源。

#### 首选源：`theoddsgap.com` CSV（免费、免注册、免 Key）

```bash
curl -o nba.csv "https://theoddsgap.com/api/odds-history.csv?sport=basketball_nba"
```

**实测结果（2026-11-28）**

| 项 | 实测值 |
|---|---|
| HTTP | 200，3.6 MB |
| 总行数 | 14,828 |
| **totals 行数** | **7,514** |
| 覆盖场次 | 43 场 |
| 博彩公司 | **20 家**：draftkings / fanduel / betmgm / caesars / bovada / pinnacle / espnbet / betrivers / betparx / fanatics / williamhill_us / mybookieag / lowvig / ballybet / hardrockbet / fliff / kalshi / betonlineag / prophetx / betparx |
| 市场类型 | `ml` (1,718) / `spread` (5,596) / **`total` (7,514)** ✅ |
| 时间范围 | 2026-10-20 ~ 2026-10-26（**免费样本周**，10/19-10/25） |

**这是本项目最关键的数据源**，因为它提供的正是「开盘 → 收盘」的完整轨迹：

| 列 | 含义 | 对项目的价值 |
|---|---|---|
| `market` / `side` | `total` / `over`\|`under` | **over 和 under 两侧都有** → 可做去水 |
| `line` | 盘口线（如 218.5） | |
| `earliest_american_odds` + `earliest_ts` | 最早采集价 + 时刻 | **开盘价** |
| `close_american_odds` + `close_ts` | 收盘价 + 时刻 | **收盘价 → CLV 基准** |
| `movement_pp` | 概率点移动 | **盘口移动特征** |
| **`pinn_open_line`** | **Pinnacle 开盘线** | ⭐ **锐盘参考（sharp reference）** |
| **`pinn_open_price`** / `pinn_open_ts` | Pinnacle 开盘价 + 时刻 | |
| `close_best_flag` | 是否为收盘最优价 | |
| `game_id` / `away` / `home` / `commence_time` | 场次标识 | 可与 NBA gameId 映射 |

**实测样本（Pinnacle 开盘 vs 各家收盘）**
```
game: nba-2026-10-20-bostonceltics-detroitpistons
  draftkings   total over  219.5  open=-108  close=-115  mov=+1.57pp
  draftkings   total under 219.5  open=-112  close=-105  mov=-1.61pp
  betmgm       total over  219.5  open=-110  close=-110  mov= 0.00
  pinn_open_line=220.5  pinn_open_price=-107  pinn_open_ts=2026-09-28T15:00:24Z
```
> 注意 Pinnacle 开盘时间是 **9/28**，而其他家的最早采集是 **10/20** ——
> 说明 Pinnacle 记录的是**真正的开盘**，其他家是我们开始抓取时的价。这个差异本身就是信号。

**局限**
- ❌ 免费层只有**样本周**（约 1 周，43 场）
- ❌ 全量历史（2026-06 起 275 场）需订阅
- ⚠️ `earliest_*` 是「我们最早抓到的价」，**未必是市场第一口价** —— 官方文档已明确标注

#### 次选源：`Kaggle nba-closing-lines-ats-2025-26`（免费、免 Key）

- 1,315 场（1,224 常规赛 + 6 附加赛 + 85 季后赛）
- 含 `open_total` / `close_total` / `close_over_prob` / `open_spread_home` / `close_spread_home`
- 已逐场评分（`ats_result` / `total_result` / `total_margin`）
- 许可：CC BY 4.0
- ⚠️ 实测直连 `kaggle.com/api/v1/datasets/download/minmaxer/...` 返回 **404**（需走网页流程或 `kaggle` CLI），实现时需确认获取方式

#### 第三选项：付费 API（v1 不需要）

| 服务 | 价格 | 覆盖 |
|---|---|---|
| `the-odds-api.com` | ~$79/月 | 历史 + 实时 + 滚球 + 球员 props |
| `odds-api.io` | 付费档 | 多年历史 closing lines |

> **结论：v1 不需要付费。**
> `theoddsgap` 样本周（43 场 totals）+ Kaggle 1,315 场（2025-26 全季）+ 自建归档，足够启动并验证架构。

#### 备源：ESPN core API（有 odds，totals 待确认）

```bash
https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/events/{eid}/competitions/{cid}/odds
```
- 实测 HTTP 200，返回 `provider: ESPN BET`（`providers/58`），含 `items[].details`
- ⚠️ 与 site API 的 `competitions[].odds`（实测 `None`）**不是同一端点**，需进一步验证是否含 over/under
- 价值：作为**实时**盘口备源（theoddsgap 是收盘归档，粒度不足以做实时推荐）

### 5.5 盘口源最终选型

| 源 | 免费？ | 实时？ | 历史？ | totals？ | 开盘线？ | 定位 |
|---|---|---|---|---|---|---|
| **theoddsgap** | ✅ 免 Key | ❌ 归档 | ⚠️ 样本周 | ✅ | ✅ (Pinnacle) | **主源 · 历史回测** |
| **NBA CDN** | ✅ | ✅ | ❌ 仅当日 | ❌ 只有 spread | ✅ (spread) | **主源 · 实时比分/让分** |
| **ESPN core** | ✅ | ✅ | ✅ | ❓ 待确认 | ❓ | 备源 · 实时盘口 |
| **Kaggle** | ✅ | ❌ | ✅ 1,315 场 | ✅ | ✅ | **早期回测主力** |
| **自建归档** | ✅ | ✅ | 需时间 | 取决于源 | 取决于源 | **长期独家资产** |

> **v1 组合拳**：
> 1. **theoddsgap** 拉样本周 → 历史回测起点；订阅后拉全量
> 2. **Kaggle** 1,315 场 → 训练集 + 早期回测
> 3. **自建归档**（每 5-10 分钟轮询实时 totals）→ 6 个月后成为独家数据资产
> 4. **ESPN core** → 实时盘口备源（待验证 totals 字段）

### 5.6 参考实现对比（复用证据，LC 优先级金字塔）

> 遵循 `personal-reuse-first.mdc`：不查就建 = 错。下列为**实测读源码**结论，非看描述。

| 级别 | 查过 | 结果 |
|---|---|---|
| L1 Workspace | `engram recall "NBA 盘口 预测 总分"` | **no memories matched** —— 本机无历史决策可复用 |
| L2 已装依赖 | `cat trend-fusion/requirements.txt` | 有 `fastapi / uvicorn / langgraph / langchain / pydantic / requests` —— **API 层和 LLM 编排层可直接复用** |
| L3 基座 preset | `trend-fusion/backend/` 结构 | 有 `market/ recommendations/ reports/ watcher/ debate/` 模块 —— **「推荐 + 排序」模块设计可参考**（尤其 `recommendations/` 的排序与前端契约） |
| L4 业界标准 | WebSearch「NBA historical betting lines API」 | `swar/nba_api` (MIT 3.9k★) / `nba-api-ts` / `The Odds API` / `odds-api.io` |
| L5 同行业项目 | `gh search repos NBA --sort stars` + 读源码 | `kyleskom/NBA-Machine-Learning-Sports-Betting` (1.8k★) —— **流水线级可借鉴** |

**借鉴清单（来自 kyleskom 仓源码实测）**

| 借鉴点 | 源码位置 | 本项目如何改进 |
|---|---|---|
| XGBoost/NN 双模型同时输出 moneyline + totals | `src/Train-Models/` | 改为 **totals 专用模型 + 分位回归**（输出分布而非点估计，EV 需要分布） |
| `Days_Rest` 休息天数特征 | `Create_Games.py` | 直接采用，并扩展为 `rest_days / back_to_back / 3in4` |
| EV + Kelly 计算 | `src/Utils/Expected_Value.py`, `Kelly_Criterion.py` | 直接采用，但**加去水处理**（原实现未做 no-vig 校正，是缺陷） |
| 历史 team data 落 SQLite 再建训练集 | `Data/TeamData.sqlite` (91MB) | 采用同等思路，但**盘口用自建时间序列快照**而非第三方单点数据 |
| 每日赛程 → 特征 → 预测 → 输出 EV 的 CLI 流程 | `main.py` | 采用，本项目加 **LangGraph 编排 + LLM 理由生成** |

**不复用的部分**
- ❌ TensorFlow NN（重、难解释、v1 不需要）→ 只用 XGBoost + 统计模型
- ❌ `SbrOddsProvider`（SBR 抓取，脆弱 + 有法律灰区）→ 用 NBA 官方 CDN
- ❌ 球队索引硬编码字典（`Dictionaries.py` 里 19 个赛季的 index 列表）→ 用稳定的 `team_id` / `personId`，避免赛季变更就崩
- ❌ 单点收盘线 → 本项目要**自建盘口时间序列**

### 5.7 ⚠️ 已知数据缺口（必须在设计中诚实标注）

1. **CDN 盘口无 totals 盘口** → 已由 `theoddsgap` + Kaggle + ESPN core 补齐，但 **CDN 实时盘口暂不能用于 totals**（v1 实时推荐依赖 ESPN core 或自建归档）
2. **伤病信息无官方免费源** → 需从新闻/推特 API 抓取，或用「未上场」的 box score 差异反推（近期出场但今天不在 roster → 大概率伤停）
3. **theoddsgap 免费层只有样本周**（43 场 totals）→ 早期回测样本量偏小，需配合 Kaggle 1,315 场
4. **theoddsgap 的 `earliest_*` 不等于市场第一口价** → 开盘线分析会有噪声，用 `pinn_open_*` 作为锐盘参考更可靠
5. **博彩公司覆盖偏少**（CDN 5 家 / theoddsgap 20 家但含欧洲公司）→ 需跨源合并 + 去水处理

---

## 6. 目录结构建议

```
nba-betting/
├── backend/
│   ├── app.py                    # FastAPI 入口
│   ├── core/                     # 配置、日志、DB
│   ├── collectors/               # 数据采集层
│   │   ├── nba_cdn.py            # 比分/盘口/boxscore/pbp
│   │   ├── espn.py               # 赛程/boxscore 备源
│   │   └── scheduler.py          # 轮询编排
│   ├── models/                   # SQLAlchemy
│   │   ├── game.py team.py player.py
│   │   ├── odds_snapshot.py      # 盘口时间序列
│   │   └── recommendation.py
│   ├── features/                 # 特征工程
│   │   ├── team_form.py player_form.py
│   │   ├── pace.py script.py
│   ├── predict/                  # 预测
│   │   ├── totals_model.py       # 总分分布
│   │   ├── quarter_model.py      # 分节模型
│   │   ├── game_script.py        # 剧本
│   │   └── llm_analyst.py        # LLM 结构化推理
│   ├── recommend/                # 筛选/排序
│   │   ├── value_score.py
│   │   └── daily_picks.py
│   └── backtest/                 # 回测
│       ├── splitter.py evaluation.py clv.py
├── tests/                        # pytest
├── data/                         # SQLite + 归档 JSON
├── docs/design/
├── docs/plans/
└── scripts/
```

---

## 7. 风险与对策

| 风险 | 概率 | 影响 | 对策 |
|---|---|---|---|
| NBA CDN 改版/加严 | 中 | 高 | 采集器做版本探测 + 多源降级（ESPN 兜底） |
| CDNV 盘口无 totals | **高（已确认）** | 高 | 设计阶段必须解决；自建归档 + 第三方补 |
| 模型无法 beat 市场 | 高 | 高 | **这是真实风险**。必须诚实回测；若 CLV 长期为负，则项目价值在于「筛掉坏盘口」而非「找好盘口」 |
| 过拟合（把噪声当信号） | 高 | 高 | 时间序列切分、样本外验证、限制特征数量 |
| 数据量不足训练 | 中 | 中 | 从第一天开始归档，累积式改进 |
| LLM 编造数字 | 中 | 中 | LLM 只做「读结构化摘要做推理」，**数值计算全在代码里** |

---

## 8. 里程碑（Roadmap）

| 阶段 | 目标 | 交付物 | 验收标准 |
|---|---|---|---|
| **M0** 数据底座 | 能稳定采集并落盘 | 采集器 + DB + 归档 | 连续 7 天自动运行，0 失败率 |
| **M1** 历史回填 | 拿到多年训练数据 | 回填脚本 | 2022-23 至今全赛季 box score 入库 |
| **M2** 基线模型 | 能预测总分 | 统计模型 + 回测 | 时间序列 CV，MAE 与基线对比有改善 |
| **M3** 盘口价值层 | 能给出推荐 | EV/CLV 计算 + 排序 | 回测 CLV 为正（>0），或诚实报告为负 |
| **M4** AI 分析层 | 剧本 + 理由链 | LLM 分析器 | 每条推荐有 ≥3 条数字证据 + 失效条件 |
| **M5** 产品化 | 每日自动出单 | FastAPI + 前端 + 定时任务 | 连续 10 天自动产出推荐清单 |
| **M6** 纸面交易 | 前瞻验证 | paper trading 记录 | 50+ 场真实推荐记录 |

---

## 9. 待你确认的决策点（Design Questions）

这些是进入设计阶段前需要你拍板的问题：

1. **✅ 盘口数据源付费与否？** → **已定：全免费**
   - 找到免费无 Key 源：`theoddsgap.com` CSV（totals 7,514 行 / 43 场 / 20 家公司，含 Pinnacle 开盘线）
   - 叠加 Kaggle 1,315 场 + 自建归档 → **v1 不需要付费**
   - 1-2 个月后拿真实 CLV 数字再决定是否订 `the-odds-api.com`（~$79/月）

2. **✅ 盘口范围？** → **已定：只做大小分，不做让分**（用户 2026-11-28 决策）

3. **推单形式？**
   - A：命令行/文件输出（简单直接）
   - B：Web 界面（可视化盘口移动 + 推荐详情）
   - C：飞书/钉钉机器人推送（每日自动推到你手上）
   - **我的建议**：C + A（先能推到手机，再逐步加界面）

4. **是否需要实时滚球（in-play）？**
   - 你说「实时跟踪」，但滚球盘口数据源成本高很多
   - **我的建议**：v1 只做赛前，但**盘口轮询归档**按滚球频率设计，将来能平滑升级

5. **模型优先路线？**
   - A：纯统计模型（快、可解释、可回测）
   - B：纯 LLM Agent（灵活、但难以严格回测和防幻觉）
   - C：混合（统计算数值，LLM 做剧本解读和理由生成）← **我的建议**

---

## 10. 执行清单（本次任务要求我做的事）

按顺序：

1. ✅ **调研并实测数据源**（已完成 —— 见 §5，含失败源记录）
2. ✅ **增强提示词**（本文件）
3. ⬜ **写架构设计文档** → `docs/design/nba-betting-architecture.md` → **你批准**
4. ⬜ **写实现计划** → `docs/plans/nba-betting-implementation-plan.md` → 分任务执行
5. ⬜ **按 TDD 实现**，每个任务带验证证据
6. ⬜ **端到端验证**：真实采集 → 回测 → 出推荐清单

---

## 附录 A：实测验证脚本

本文件所有数据源结论均可用以下脚本复现（见 `/tmp/nba_*.py`，正式项目需迁入 `backend/collectors/tests/`）：

| 脚本 | 验证内容 |
|---|---|
| `nba_probe.py` | CDN 比分 + 盘口可达性、盘口结构 |
| `nba_hist_probe.py` | stats.nba.com 是否可用（结论：不可用） |
| `nba_sources_probe.py` | CDN 历史端点、balldontlie、ESPN 首次探测 |
| `nba_deep_probe.py` | boxscore 字段深度、playbyplay actionTypes、ESPN 赛程 |
| `nba_verify.py` | ESPN team schedule（83 场）、CDN 跨赛季历史覆盖 |
| `nba_odds_enum.py` | 全部盘口市场枚举、博彩公司清单 |

---

## 附录 B：参考文献

| 资源 | 用途 |
|---|---|
| [swar/nba_api](https://github.com/swar/nba_api) (MIT, 3.9k★) | Python 客户端参考实现，含 `nba_api.live` 模块的 live CDN 封装 |
| [gek0z/nba-api-ts](https://github.com/gek0z/nba-api-ts) | TypeScript 版，端点清单最全（ENDPOINTS.md） |
| [kyleskom/NBA-Machine-Learning-Sports-Betting](https://github.com/kyleskom/NBA-Machine-Learning-Sports-Betting) (1.8k★) | ML 博彩预测参考实现 |
| [matsonj/nba-monte-carlo](https://github.com/matsonj/nba-monte-carlo) (MIT, 609★) | ⚠️ **实测后排除** —— 读源码后确认它是「Modern Data Stack / Serverless BI」演示仓（dbt + DuckDB + Evidence.dev），**不是**蒙特卡洛模拟或投注模型。README 明确写「Current progress: Serverless BI」。**教训：star 数和描述会骗人，必须读源码** |
| [kyleskom/NBA-Machine-Learning-Sports-Betting](https://github.com/kyleskom/NBA-Machine-Learning-Sports-Betting) (1.8k★) | ⭐ **最相关的参考实现** —— 实测读完源码：XGBoost/NN 双模型同时做 moneyline + totals 输出、EV 计算、Kelly 仓位、`Days-Rest` 休息天数特征、`Create_Games` 特征拼接流水线、91MB 历史 team data SQLite、2007-08 至今 19 个赛季。**本项目大量借鉴其流水线设计，但架构更干净（见 §5.6）** |
| [The Odds API](https://the-odds-api.com) | 盘口数据（付费标准方案） |
| [Odds-API.io 免费样本](https://odds-api.io/historical-odds-api) (CC BY 4.0) | 2025-26 赛季 closing line 免费样本 |
| [Kaggle NBA 2025-26 closing lines](https://www.kaggle.com/datasets/minmaxer/nba-closing-lines-ats-2025-26) (CC BY 4.0) | 1315 场含 open/close spread+total+评分 |
| [theoddsgap.com](https://theoddsgap.com/data/nba) | 每日开盘/收盘价归档 CSV（含 line movement） |

---

## 附录 C：关键不变量（Invariants）

1. **前视偏差是头号敌人** —— 任何回测中都不能用到「当时还不可得」的数据
2. **LLM 不产出数字** —— 所有 EV/概率/得分预测由代码计算，LLM 只负责解读和叙述
3. **无证据不推荐** —— 每条推荐必须绑定具体数字证据和失效条件
4. **诚实报告** —— 命中率、ROI、CLV、样本量必须全部披露，包括难看的数字
5. **数据源可降级** —— 任一数据源挂掉必须有备源，且降级状态要显式记录
