# 决策：M0 归档守护进程部署上线（2026-11-28）

## 决策

在测试服务器 `206.187.211.211` 上部署 M0 盘口归档守护进程，
以 systemd 常驻方式运行，自适应频率轮询盘口并写入 append-only 快照。

## 原因

回测（TASK 13）给出的结论是**诚实的坏消息**：

| 指标 | 模型 | 市场基线 |
|---|---|---|
| Brier | 0.2632 | **0.2500**（市场更好）|
| Log loss | 0.7218 | **0.6931**（市场更好）|
| 平均 CLV | +0.0113 | — |

CLV +0.0113 经 200 次随机对照检验后 **p = 0.185**，落在零分布的
95% 区间 [-0.0156, +0.0224] 内部 —— **这个正值是噪声而非 edge**。

三条推理链指向「先补数据，而不是继续补工程层」：

1. **数据量不够下结论**。检出 CLV ~0.01 的效应需要约 10,000+ 场，
   当前 `total_line` 只有 43 场 —— 1,315 场正负结论都做不出，
   只能说「无证据表明有效」。
2. **自建归档是时间敏感的**。theoddsgap 免费层只给「最近一周」历史，
   赛程一周就翻页，**错过就永久丢失**。晚一天开始就少一天数据。
3. **归档能产出 Kaggle 没有的信号**。Kaggle fixture 无 `pinnacle_line`
   字段 → `sharp_deviation` 恒为 NaN。而 `total_line` 表 7,514 行
   **全部**有 `pinnacle_open_line` + `movement_pp`。

## 不变量

- `OddsSnapshot` **append-only**，每次轮询插新行，绝不 UPDATE
- 唯一键 `(game_id, book, captured_at)` → 每轮每公司一行**共识线**
- 磁盘 < 2 GiB → **跳过写入但不退出**（数据可以等，进程不能死）
- 免费源会限流 → 自适应频率「该密的密、该疏的疏」
- **部署后必须先 `backfill` 灌赛程**，否则外键失败

## 自适应频率

判定依据是**离开赛最近的那场未完赛比赛**（临场定价轨迹价值最高）：

| 档位 | 间隔 | 触发条件 |
|---|---|---|
| `pre_game_10m` | 60 秒 | 距开赛 ≤ 10 分钟 |
| `pre_game_1h` | 300 秒 | 距开赛 ≤ 1 小时 |
| `off_season` | 1800 秒 | 距开赛 > 1 小时 |

判定来源两级：`next_tipoff()` 先查 DB（`status != 'final'` 且有
`commence_time`），**回落 NBA 官方赛程**（含未来比赛）。

## 踩坑记录（3 个真 bug）

1. **`OddsGapCollector` 缺 `snapshot_rows()`**
   `ArchiveScheduler._collect_rows` 找不到就退回 `poll()`，
   而 `poll()` 只返回计数 → **守护进程写出 0 行**（实测确认）。
   修法：补 `snapshot_rows()`，复用 CLI `collect` 的映射 + 共识聚合逻辑，
   **不重造第二套实现**（AGENTS.md 规则 3：新旧并存禁令）。

2. **`next_tipoff()` 只查 DB**
   休赛期 DB 全是 `status='final'` 的旧比赛 → 永远返回 None →
   频率永远停在最疏档，**加密轮询形同虚设**。
   修法：回落官方赛程。

3. **守护进程没调 `setup_logging()`**
   root logger 没挂 handler，日志被丢弃。本地看得到输出，
   但 systemd 重定向到文件后**一片空白** —— 上线部署时才暴露。

## 部署信息

| 项 | 值 |
|---|---|
| 服务器 | `206.187.211.211`（Ubuntu 22.04，Python 3.10，systemd）|
| 目录 | `/opt/nba-betting`（venv：`/opt/nba-betting/venv`）|
| 数据库 | `/opt/nba-betting/data/nba.db`（SQLite + WAL）|
| unit | `nba-archive.service`（enabled + `Restart=always`）|
| 日志 | `/var/log/nba-archive.log` |
| 状态 | `/opt/nba-betting/data/archive_state.json` |

详见 `docs/design/archive-daemon-deployment.md`。

## 验证

- `round 1 done: written=859 tier=off_season interval=1800s`
- `kill -9` 后 systemd 自动拉起（新 PID + 新 `run_id`）—— 崩溃恢复成立
- 4 轮归档共 3,436 行快照，`captured_at` 各轮独立
- 本地 `410 passed / 15 skipped / 0 failed`，`ruff --no-cache` 通过

## 下一步

1. **等新赛季（10 月）**：休赛期 theoddsgap 只给已结束比赛，
   盘口线不会变化 —— 这不是 bug，是数据源的客观限制。
   届时加密轮询档位才会真正触发。
2. **补模型信号**（球员状态 / 伤停 / 阵容匹配）——
   当前真瓶颈，不是继续加工程层。
