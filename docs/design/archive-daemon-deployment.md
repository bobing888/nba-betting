# M0 归档守护进程部署说明

## 部署位置

| 项 | 值 |
|---|---|
| 服务器 | `206.187.211.211`（Ubuntu 22.04，systemd） |
| 部署目录 | `/opt/nba-betting` |
| 虚拟环境 | `/opt/nba-betting/venv`（Python 3.10） |
| 数据库 | `/opt/nba-betting/data/nba.db`（SQLite + WAL） |
| systemd unit | `/etc/systemd/system/nba-archive.service` |
| 日志 | `/var/log/nba-archive.log` |
| 状态文件 | `/opt/nba-betting/data/archive_state.json` |

## 运维命令

```bash
systemctl status nba-archive.service          # 看状态
systemctl restart nba-archive.service         # 重启（改了代码后）
systemctl stop nba-archive.service            # 停
tail -f /var/log/nba-archive.log               # 看日志
cat /opt/nba-betting/data/archive_state.json   # 看轮次/健康度
```

## 自适应频率

| 档位 | 间隔 | 触发条件 |
|---|---|---|
| `off_season` | 30 分钟 | 距最近开赛 > 1 小时 |
| `pre_game_1h` | 5 分钟 | 距最近开赛 ≤ 1 小时 |
| `pre_game_10m` | 1 分钟 | 距最近开赛 ≤ 10 分钟 |

判定依据是**离开赛最近的那场未完赛比赛**（临场定价轨迹价值最高）。

判定来源有两级（`next_tipoff()`）：
1. DB 里 `status != 'final'` 且有 `commence_time` 的比赛
2. 回落 NBA 官方赛程（含未来比赛）—— 休赛期 DB 全是已结束比赛，
   只查 DB 会永远退化成最疏档，**加密轮询形同虚设**

## 首启步骤（已执行过，新机器需重跑）

```bash
cd /opt/nba-betting
./venv/bin/python -c "
import sys; sys.path.insert(0,'.')
from backend.core.db import get_engine, init_db
init_db(get_engine())          # 建表（幂等）
"
./venv/bin/python -m backend.cli.main backfill --source oddsgap   # 灌赛程 + 盘口
```

> ⚠️ **必须先 backfill**：否则 `game` 表为空，
> `odds_snapshot` 的外键会报 `FOREIGN KEY constraint failed`（踩过）。

## 代码更新流程

```bash
# 本地
rsync -a --exclude='.git' --exclude='data/' --exclude='venv/' \
      CODE/nba-betting/ root@206.187.211.211:/opt/nba-betting/
ssh root@206.187.211.211 'systemctl restart nba-archive.service'
```

## 依赖（最小集）

采集 + 归档只需要这些（不必装全 `pyproject.toml`）：

```
sqlalchemy>=2.0  curl_cffi>=0.13  tenacity>=9.1
tzdata>=2025.2  python-dateutil>=2.9
pydantic>=2.13  pydantic-settings>=2.0
typer>=0.12  rich>=13.0  click>=8.1
```

## 已知约束

- **磁盘**：服务器只剩 11 GiB（74% 已用）。守护进程自带磁盘闸门
  （< 2 GiB 跳过写入但不退出）。归档跑久了要定期清理旧快照。
- **休赛期无新数据**：theoddsgap 免费层只给「最近一周」的历史盘口，
  11 月是休赛期 → 每轮都是同样的 43 场已结束比赛，
  **盘口线不会变化**。真正的轨迹要等新赛季（10 月）才有。
  这不是 bug，是数据源的客观限制。
- **免费源限流**：请求过多可能被限流。自适应频率已经按「该密的密、
  该疏的疏」处理，但加密档（1 分钟）只在新赛季临近时才触发。
