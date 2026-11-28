# NBA 盘口推单系统 — 决策记录（2026-11-28）

项目：NBA 盘口分析与推荐系统（新项目，位于 `CODE/nba-betting/`）

## 决策

建立 NBA 盘口分析与推荐系统，**只做大小分盘口（Totals / Over-Under）**，v1 只做赛前盘口。

原因：用户原话「我之前是主要研究 NBA 的总分比分，买大分的球队的总分大」，且球队/球员固定使建模可行。
用户 2026-11-28 明确决策：**「不做让分，只做大小分」**。

## 不变量

1. 北极星指标是 CLV（closing line value）而非命中率；必须诚实报告，CLV 为负也要如实报
2. 必须自建盘口时间序列归档（OddsSnapshot append-only），不用第三方历史盘口做主回测
3. LLM 不产出数字——数值全在代码算，LLM 只做剧本解读和理由生成，必须有 Judge 校验一致性
4. 严格时间序列切分回测（walk-forward），绝不能随机切分
5. 盘口比较必须去水（no-vig），博彩水位 4-8% 会吃掉假 edge
6. 所有特征查询带 `as_of` 时间戳，防前视偏差

## 下一步

等用户确认剩余 3 个决策点（交付形式 / 模型路线 / 是否并行），然后写实现计划
`docs/plans/nba-betting-implementation-plan.md`。

**已关闭的决策**：
- 决策 1（盘口源）→ 免费方案已找到（theoddsgap + Kaggle + 自建归档），**不付费**
- 决策 2（盘口范围）→ 用户定：**只做大小分，不做让分**

## 关键数据源结论（本机实测，非文档推断）

### ⭐ 大小分盘口源（因「只做大小分」专项 hunt 找到）

- **`theoddsgap.com` CSV 是主盘口源** —— 免费、免注册、免 Key：
  `curl "https://theoddsgap.com/api/odds-history.csv?sport=basketball_nba"`
  - 实测 HTTP 200，3.6MB，14,828 行，其中 **totals 7,514 行**、43 场、**20 家公司**
  - 关键列：`line` / `side`(over|under) / `earliest_american_odds`+`earliest_ts`(开盘) /
    `close_american_odds`+`close_ts`(收盘) / `movement_pp`(概率点移动) /
    **`pinn_open_line`+`pinn_open_price`+`pinn_open_ts`（Pinnacle 锐盘开盘基准）** / `close_best_flag`
  - 局限：免费层只有样本周（2026-10-19~25）；`earliest_*` 是「最早抓到的价」**不等于市场第一口价**
- **Kaggle `nba-closing-lines-ats-2025-26`** —— 免费训练集/回测集：1,315 场含 `open_total`/`close_total`/`close_over_prob`，CC BY 4.0
  （⚠️ 直连 `kaggle.com/api/v1/datasets/download/minmaxer/...` 实测 404，需走 CLI 或网页流程）
- **ESPN core API** 备源（待验证 totals）：
  `https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/events/{eid}/competitions/{cid}/odds`
  实测 HTTP 200，返回 `provider: ESPN BET`(providers/58) —— 与 site API 的 `competitions[].odds`(None) **不是同一端点**
- **结论：v1 不需要付费。** 先用免费源验证架构 + 真实 CLV 数字，1-2 个月后再决定是否订 `the-odds-api.com`(~$79/月)

### NBA 官方 CDN（比分/球员/球队统计主源）

- **必须 TLS 伪装**：`curl_cffi` + `impersonate="chrome"` + `Referer: nba.com`；普通 requests/curl 返回 403 Akamai Access Denied
- CDN 端点：
  - `scoreboard/todaysScoreboard_00.json`
  - `boxscore/boxscore_{gameId}.json`
  - `playbyplay/playbyplay_{gameId}.json`（实测 707 条 actions，含 `2pt`/`3pt`/`freethrow`/犯规/换人）
- **CDN 盘口只有 `2way`(胜负) 和 `spread`(让分)，没有 totals** → 因只做大小分，CDN 盘口**弃用**
- CDN 有跨赛季历史 boxscore（实测 `0022300220`/`0022400120`/`0022500001`/`0022600001` 全 200）

### 其他

- `stats.nba.com` 已不可用：返回 NBA.com HTML 错误页
- ESPN 公开 API 可用无 Key：`scoreboard` / `summary` / `teams/{abbr}/schedule`（单队 83 场）
- `balldontlie` 免费层现在需 Key（401）
- 已排除：Polymarket / Kalshi / odds-api.io（均连接超时）

## 陷阱

本机 `python3` 是 3.14 framework build，管道下 stdout 被吞（print 无输出但 exit 0）；
`curl_cffi` 装在 `/usr/bin/python3`(3.9.6) 和 3.12。项目必须固定解释器。

## 复用

`trend-fusion` 已有 fastapi / uvicorn / langgraph / langchain / pydantic 依赖可直接复用。

## 参考实现

`kyleskom/NBA-Machine-Learning-Sports-Betting` (1.8k★) 已读源码，借鉴 `Create_Games` 特征拼接 + `Days_Rest` + EV/Kelly；
其缺陷是 EV 未去水、球队索引硬编码，本项目改进这两点。

## 反例

`matsonj/nba-monte-carlo` 实读后确认是 dbt/Evidence BI 演示仓，不含模拟实现，不能借鉴。
教训：star 数和描述会骗人，必须读源码。
