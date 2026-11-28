"""命令行入口。

```bash
/usr/bin/python3 -m backend.cli.main recommend --as-of today
```

## 为什么要有一等 CLI

项目决策 3 选 D：**CLI 是一等公民**。用户拿「今日推荐清单」有两条路 ——
调 API，或者跑命令。两条路给的是同一份数据（同一个 `RecommendationOut` 契约），
所以 `recommend` 命令必须**落一份本地文件**，不能只在终端打印一下就没了：

- `.json` 给程序消费
- `.txt` 给人读（直接贴群消息）
"""

from __future__ import annotations

import typer

from backend.cli import commands

app = typer.Typer(
    name="nba-betting",
    help="NBA 大小分（Over/Under）盘口分析与推荐系统。",
    no_args_is_help=True,
    add_completion=False,
)


@app.command()
def collect(
    source: str = typer.Option("all", help="数据源：all / oddsgap"),
    limit_games: int = typer.Option(0, help="只处理前 N 场（0 = 不限）"),
) -> None:
    """采集盘口快照写入数据库。"""
    commands.setup_cli_logging()
    code = commands.cmd_collect(source=source, limit_games=limit_games)
    raise typer.Exit(code=code)


@app.command()
def backfill(
    source: str = typer.Option("oddsgap", help="数据源：oddsgap"),
    limit_games: int = typer.Option(0, help="只处理前 N 场（0 = 不限）"),
) -> None:
    """回填历史盘口到 `total_line` 表。"""
    commands.setup_cli_logging()
    code = commands.cmd_backfill(source=source, limit_games=limit_games)
    raise typer.Exit(code=code)


@app.command("backfill-boxscore")
def backfill_boxscore(
    limit_games: int = typer.Option(0, help="只处理前 N 场（0 = 不限）"),
    delay_seconds: float = typer.Option(0.3, help="每场之间的间隔秒数"),
) -> None:
    """回填历史比赛 boxscore（球员 + 球队统计）。"""
    commands.setup_cli_logging()
    code = commands.cmd_backfill_boxscore(
        limit_games=limit_games, delay_seconds=delay_seconds
    )
    raise typer.Exit(code=code)


@app.command()
def recommend(
    as_of: str = typer.Option("today", help="today 或 YYYY-MM-DD（ET 日期）"),
) -> None:
    """生成推荐清单，并落盘到 `data/recommendations/`。"""
    commands.setup_cli_logging()
    code = commands.cmd_recommend(as_of=as_of)
    raise typer.Exit(code=code)


@app.command()
def notify(
    date: str = typer.Option("today", help="today 或 YYYY-MM-DD（ET 日期）"),
    target: str = typer.Option("feishu", help="推送目标：feishu / dingtalk / file"),
) -> None:
    """推送推荐清单。"""
    commands.setup_cli_logging()
    code = commands.cmd_notify(date_value=date, target=target)
    raise typer.Exit(code=code)


@app.command()
def verify() -> None:
    """跑数据源验证脚本（会访问真实网络，退出码透传）。"""
    commands.setup_cli_logging()
    code = commands.cmd_verify()
    raise typer.Exit(code=code)


def main() -> None:
    """`python -m backend.cli.main` 的入口。"""
    app()


if __name__ == "__main__":
    main()
