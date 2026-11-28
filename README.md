# NBA 大小分盘口分析系统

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

## 数据源

| 用途 | 源 | 成本 |
|---|---|---|
| 大小分盘口（主） | [theoddsgap.com](https://theoddsgap.com/data/nba) CSV | 免费免 Key |
| 大小分盘口（训练集） | Kaggle `nba-closing-lines-ats-2025-26` | 免费 |
| 比分 / 球员统计 | NBA 官方 CDN | 免费（需 TLS 伪装） |
| 赛程 / 交叉校验 | ESPN API | 免费免 Key |

详见 `docs/design/nba-betting-requirements.md` §5。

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
