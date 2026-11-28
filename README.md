# NBA 大小分盘口分析系统

[![CI](https://github.com/bobing888/nba-betting/actions/workflows/ci.yml/badge.svg)](https://github.com/bobing888/nba-betting/actions/workflows/ci.yml)

只做**大小分（Totals / Over-Under）**，不做让分盘。
目标：每天给出「当天最好买的一场大小分 + 最好的那个盘口」及可解释理由。

## ⚠️ 解释器（重要）

本机 `python3` 是 Python 3.14 framework build，**管道下 stdout 会被吞**
（`print` 无输出但 exit 0），会导致「跑通了但看不到任何东西」。

**一律使用系统 Python 3.9**：

```bash
/usr/bin/python3 -m pytest -v
/usr/bin/python3 scripts/verify_data_sources.py
```

**不要接管道**。要截断输出就写文件再 `cat`：

```bash
/usr/bin/python3 script.py > /tmp/out.log 2>&1; cat /tmp/out.log
```

装依赖用 `--user`（系统 Python 无 sudo）：

```bash
/usr/bin/python3 -m pip install --user -e ".[dev,llm]"
```

## 快速开始

```bash
# 1. 配置
cp .env.example .env    # 按需填写（LLM / 推送 webhook 均为可选）

# 2. 验证数据源是否可用（应输出 24 passed, 0 failed）
RUN_NETWORK_TESTS=1 /usr/bin/python3 scripts/verify_data_sources.py

# 3. 跑测试
/usr/bin/python3 -m pytest -v

# 4. 采集 + 出清单
/usr/bin/python3 -m backend.cli.main backfill --source oddsgap
/usr/bin/python3 -m backend.cli.main recommend --as-of today
```

## 验证（lint + 测试）

**统一入口**（推荐）：

```bash
bash scripts/verify.sh            # lint + 全量测试
bash scripts/verify.sh --lint     # 只 lint
bash scripts/verify.sh --tests    # 只跑测试
```

### ⚠️ lint 复检必须带 `--no-cache`

**不要用** `ruff check --fix && ruff check` 这种连写：

```bash
# ❌ 会假阳性：第二次 check 复用 --fix 之前的缓存快照，报出已修掉的错
/usr/bin/python3 -m ruff check backend/ tests/ --fix --unsafe-fixes && \
/usr/bin/python3 -m ruff check backend/ tests/
```

`--fix` 会写缓存，紧随其后的第二次 `check` 可能读到**修复前**的快照，打印出
并不存在的 "Found N errors"。2026-11-28 就这么误报了 4 个 error，实际为 0。

```bash
# ✅ 正确：清缓存 + 复检带 --no-cache
rm -rf .ruff_cache
/usr/bin/python3 -m ruff check backend/ tests/ --no-cache
```

`scripts/verify.sh` 已经把这条规则固化，直接用它即可。

## 数据源

| 用途 | 源 | 成本 |
|---|---|---|
| 大小分盘口（主） | [theoddsgap.com](https://theoddsgap.com/data/nba) CSV | 免费免 Key |
| 大小分盘口（训练集） | Kaggle `nba-closing-lines-ats-2025-26` | 免费 |
| 比分 / 球员统计 | NBA 官方 CDN | 免费（需 TLS 伪装） |
| 赛程 / 交叉校验 | ESPN API | 免费免 Key |

详见 `docs/design/nba-betting-requirements.md` §5。

## 📊 实现现状与诚实结论（2026-11-28）

**代码已完成 16/16 任务**，全量测试 `395 passed / 15 skipped / 0 failed`。

但**「模型有没有价值」这个问题的答案是：目前没有。**

### 回测实测结论（1,315 场真实 Kaggle 数据，5 折 walk-forward）

| 指标 | 模型 | 市场基线（收盘 no-vig） | 谁更好 |
|---|---|---|---|
| Brier score | 0.2632 | 0.2500 | **市场** ✅ |
| Log loss | 0.7218 | 0.6931 | **市场** ✅ |
| Calibration error | 0.0998 | 0.0168 | **市场** ✅ |
| 平均 CLV | +0.0113 | 0（定义上） | — |

| 投注指标 | 值 |
|---|---|
| ROI | **-5.89%** |
| 胜率 | 47.11% |
| 最大回撤 | **20.58%** |

### 为什么说 CLV +0.0113 是噪声，不是优势

`scripts/backtest_diagnostics.py` 做了**随机对照**（打乱训练标签，200 次）：

```
真实标签 CLV:        +0.011324
随机对照 CLV 均值:   +0.003371
随机对照 95% 区间:   [-0.015645, +0.022383]
随机对照最大值:      +0.034596   <- 比真实模型还高
单尾 p 值:           0.185
```

**p = 0.185 > 0.05** —— 真实模型的 CLV 与「完全打乱标签」的随机对照**在统计上无法区分**。

另外两项诊断也指向同一结论：
- **blend 收缩扫描**：权重从 0（纯市场）到 1（纯模型）单调变差，没有任何中间权重能改善
- **alpha 扫描**：只有 alpha → ∞（模型退化成「什么都不预测」）时才逼近市场基线

> **结论**：用球队历史特征（开盘线 + 近况 + 节奏等 32 个特征）预测 over/under，
> **没有跑赢收盘线基线**。这不是 bug，是当前阶段的真实结论 ——
> 收盘线本身是强预测器（相关系数 0.41），而球队特征与残差的相关性只有 -0.06 ~ -0.09，
> 1,315 场样本不足以让模型提取这种弱信号。

### 这意味着什么

系统**能跑通全链路**（采集 → 特征 → 模型 → EV/门槛 → 排序 → 卡片 → 推送），但：

- ⚠️ 当推荐清单为空时，那**不是 bug**，是**正确行为** —— 门槛筛掉了所有不达标的盘口
- ⚠️ 现有门槛（EV ≥ 3%、edge ≥ 1%）是**占位值**，需用真实 ROI/CLV 曲线重校
- 🔜 **下一步该补的是模型信号**（球员状态 / 伤停 / 阵容匹配），而不是更多工程层

复现：`/usr/bin/python3 scripts/real_backtest_smoke.py` + `scripts/backtest_diagnostics.py`

### 已核查排除的三个「信号丢失」疑虑

并行开发时各任务提过三个疑虑，实测后**全部证伪**（记录在此避免重复排查）：

| 疑虑 | 实测结论 |
|---|---|
| `odds_snapshot` 唯一键 `(game_id, book, captured_at)` 会丢非共识线 | ❌ 不成立。盘口线存于 **`total_line`** 表，唯一键是 `(game_id, source, book, line, side)` —— 实测**单场 20 家公司 × 最多 18 个不同线**（7,514 行）。`movement_pp` / `pinnacle_open_line` **7,514 行全部非空**，盘口移动与锐盘信号都在 |
| 回测排除 `sharp_deviation` 低估了模型上限 | ❌ 对本次回测无影响。`sharp_deviation = 共识线 − Pinnacle 线`，而 **Kaggle fixture 没有 `pinnacle_line` 字段**，恒为 NaN。且模型实际**已包含** `open_total` + `line_delta`（未被排除），1,166/1,315 场有开盘≠收盘的线移动 |
| 真实赔率应用 `close_odds` 而非去水公平赔率 | ✅ 成立，已记录为待办：ROI 当前是**乐观上界**（用了无水公平赔率 `1/p_no_vig`） |

### 遗留待办（并行开发中提出、尚未解决）

| # | 事项 | 优先级 | 说明 |
|---|---|---|---|
| 1 | `recommend` 命令改为**先算再读** | 🟡 中 | 目前只读 `recommendation` 表，不触发计算。首次运行时显示「今日无满足门槛的盘口」，但真实原因是「还没算过」—— **文案有误导性**。`backend/api/repository.py` 已预留 `set_recommendation_provider()` 注入点，TASK 12 落地后接线即可 |
| 2 | ROI 改用真实 `close_odds` | 🟡 中 | 当前用无水公平赔率 `1/p_no_vig`，是乐观上界。`total_line.close_odds` 有真实赔率可用 |
| 3 | `run_walk_forward` 的 db 集成层收回 `backend/backtest/` | 🟢 低 | 真实数据行构造逻辑还散在 `scripts/real_backtest_smoke.py` 里，未收回正式模块 |
| 4 | 钉钉机器人「加签」模式（`timestamp` + `sign`） | 🟢 低 | 开了加签的机器人当前推送会失败（不崩，只记 warning） |
| 5 | Judge 结构噪声剥离正则用**真实推送文案**回放校准 | 🟢 低 | 当前是启发式（P10 标签 / 列表序号 / 区间连接号），可能误杀合法文案（误拒方向安全 —— 降级到模板，不会产出错误内容） |
| 6 | 补**模型信号**（球员状态 / 伤停 / 阵容匹配） | 🔴 高 | 这才是当前的真瓶颈 —— 详见上文「诚实的回测结论」 |

## 文档

| 文件 | 内容 |
|---|---|
| `docs/design/nba-betting-requirements.md` | 需求规格 + 数据源实测 |
| `docs/design/nba-betting-architecture.md` | 架构设计 + 决策记录 |
| `docs/design/decisions-2026-11-28.md` | 关键决策与踩坑 |
| `docs/plans/nba-betting-implementation-plan.md` | 16 任务实现计划 |

## 不变量

1. 只做 over/under，不做 spread/moneyline
2. 所有存库时间戳是 **aware UTC**（naive 一律拒绝）
3. 比赛日期按 **ET** 计算（夏令时用 zoneinfo）
4. 去水（no-vig）必做 —— over/under 两侧成对存在
5. `theoddsgap` 的 `earliest_*` ≠ 市场第一口价，用 `pinn_open_*` 做锐盘基准
6. 归档前检查磁盘剩余（< 2 GiB 直接拒绝写入）
