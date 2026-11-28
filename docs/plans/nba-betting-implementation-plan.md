# NBA 大小分盘口分析系统 —— 实现计划

> **创建日期**：2026-11-28
> **规格来源**：`docs/design/nba-betting-requirements.md`（554 行）
> **架构来源**：`docs/design/nba-betting-architecture.md`（811 行）
> **决策记录**：`docs/design/decisions-2026-11-28.md`
> **执行方式**：单线程串行（决策 5 选 A），每任务独立 commit

---

## 0. 已锁定的决策（不再讨论）

| # | 决策 | 结论 |
|---|---|---|
| 1 | 盘口数据源 | **免费方案**，不付费。theoddsgap.com + Kaggle + 自建归档 |
| 2 | 盘口范围 | **只做大小分（over/under）**，不做让分/胜负 |
| 3 | 交付形式 | **D = 飞书/钉钉推送 + CLI** |
| 4 | 模型路线 | **C = 混合**（统计算数值 + LLM 只做理由生成 + Judge 校验） |
| 5 | 执行方式 | **A = 串行** |

---

## 1. 环境事实（已实测，2026-11-28）

> **这些是写死的约束，不是假设。违反它们 = 跑不起来。**

| 项 | 实测值 | 约束 |
|---|---|---|
| **解释器** | `/usr/bin/python3` = **Python 3.9.6** | ✅ **必须用它**，不要用 `python3` |
| `python3`（默认） | `/Library/Frameworks/Python.framework/Versions/3.14` | ❌ **禁止使用**（管道下 stdout 被吞） |
| pip | `pip 26.0.1`（`~/Library/Python/3.9/`） | 用 `/usr/bin/python3 -m pip install` |
| sqlite3 | 3.43.2 | ✅ 数据库用 SQLite |
| 已装 | curl_cffi 0.13.0 / sqlalchemy 2.0.41 / fastapi 0.128.8 / pydantic 2.13.5 / pytest 8.4.2 / numpy 2.0.2 / pandas 2.3.0 / scikit-learn 1.6.1 / scipy 1.13.1 / tenacity 9.1.2 / langgraph 0.6.11 / langchain-core 0.3.86 / httpx 0.28.1 / click 8.1.8 / bs4 4.15.0 / python-dateutil 2.9.0.post0 / tzdata 2025.2 | 直接用 |
| **待装** | `typer` `rich` `alembic` `pyarrow` `openai` | 每个任务里装 |
| **磁盘** | **仅剩 12 GiB（94% 已用）** | ⚠️ **数据库 + 归档必须限流**，见 TASK 8 |

### 1.1 解释器陷阱（务必先读）

```bash
# ✅ 正确
/usr/bin/python3 scripts/verify_data_sources.py

# ❌ 错误：管道下 print 无输出但 exit 0
python3 script.py | head -20        # stdout 被吞，看不到任何东西
```

**规则**：所有脚本执行一律用 `/usr/bin/python3`，**不要接管道**；要截断输出就写进文件再 `cat`。
需要 `head`/`grep` 时写成 `> /tmp/out.log 2>&1; cat /tmp/out.log`。

### 1.2 TLS 伪装（所有 HTTP 请求）

```python
from curl_cffi import requests

requests.get(url, headers=H, impersonate="chrome", timeout=30)
```
- `H` 必须含 `Referer: https://www.nba.com/`、`Origin: https://www.nba.com/`、桌面 Chrome UA
- 普通 `urllib`/`requests` 对 `cdn.nba.com` 返回 **403**（已实测）
- `theoddsgap.com` 不需要伪装，但统一走同一封装

---

## 2. 文件清单

```
nba-betting/
├── pyproject.toml                      # 依赖 + pytest 配置 + ruff
├── README.md                           # 快速开始 + 解释器警告
├── .env.example                        # 飞书/钉钉 webhook、DB 路径（无真实值）
├── .gitignore                          # .env / data/ / *.db / .venv
├── scripts/
│   ├── verify_data_sources.py          # ✅ 已存在：24 项数据源断言
│   └── verify_totals_sources.py        # ✅ 已存在：totals 源详情探针
├── data/                               # SQLite DB + 归档（gitignore）
│   ├── nba.db
│   └── archive/                        # theoddsgap CSV 原始快照
├── backend/
│   ├── __init__.py
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py                   # pydantic-settings，读 .env
│   │   ├── db.py                       # SQLAlchemy engine/session 工厂
│   │   ├── logging.py                  # 结构化日志（带 run_id）
│   │   └── timeutil.py                 # UTC 唯一真源，禁 naive datetime
│   ├── collectors/
│   │   ├── __init__.py
│   │   ├── http.py                     # ★ curl_cffi 封装 + 重试 + 403 回归
│   │   ├── base.py                     # Collector Protocol + 统一 dataclass 契约
│   │   ├── nba_cdn.py                  # 比分/boxscore/playbyplay
│   │   ├── oddsgap.py                  # ★ totals: over/under + open/close + Pinnacle
│   │   ├── espn.py                     # 赛程 + 交叉校验 + core odds 备源
│   │   └── scheduler.py                # 轮询编排 + 归档
│   ├── models/                         # SQLAlchemy ORM
│   │   ├── __init__.py
│   │   ├── base.py                     # DeclarativeBase
│   │   ├── game.py                     # Game, Team
│   │   ├── player.py                   # Player, PlayerGameStat
│   │   ├── totals.py                   # ★ TotalLine, OddsSnapshot
│   │   └── recommendation.py           # Recommendation, ValueScore 落库
│   ├── features/
│   │   ├── __init__.py
│   │   ├── team_form.py                # 球队近况/节奏/效率
│   │   ├── player_form.py              # 球员状态 + 预计出场
│   │   ├── script.py                   # 剧本特征（分节/节奏/油漆区/快攻）
│   │   └── market.py                   # ★ 共识线 + 去水 + Pinnacle 基准
│   ├── models_ml/                      # ⚠️ 与 models/ 区分：机器学习模型
│   │   ├── __init__.py
│   │   ├── totals_model.py             # ★ 分位回归（LightGBM + sklearn）
│   │   ├── quarter_model.py            # 分节得分模型
│   │   └── monte_carlo.py              # 蒙特卡洛总分模拟
│   ├── recommend/
│   │   ├── __init__.py
│   │   ├── no_vig.py                   # ★ 去水
│   │   ├── value_score.py              # EV + 价值分 + 门槛 + 排序
│   │   └── service.py                  # 编排：特征 → 模型 → 打分 → 清单
│   ├── ai/
│   │   ├── __init__.py
│   │   ├── graph.py                    # LangGraph 编排
│   │   ├── analyst.py                  # LLM 剧本解读 + 理由生成
│   │   ├── judge.py                    # ★ Judge 校验（数字必须可追溯）
│   │   └── fallback.py                 # LLM 不可用时的模板文案
│   ├── backtest/
│   │   ├── __init__.py
│   │   ├── walk_forward.py             # ★ 时序回测（防前视偏差）
│   │   ├── metrics.py                  # Brier / log loss / CLV / ROI
│   │   └── asof.py                     # ★ as_of 时间戳守卫
│   ├── notify/
│   │   ├── __init__.py
│   │   ├── base.py                     # Notifier Protocol
│   │   ├── feishu.py                   # 飞书机器人
│   │   ├── dingtalk.py                 # 钉钉机器人
│   │   └── renderer.py                 # ★ 纯文本卡片渲染（不依赖链接）
│   ├── api/
│   │   ├── __init__.py
│   │   ├── app.py                      # FastAPI
│   │   └── routes/
│   │       ├── __init__.py
│   │       ├── recommendations.py      # 今日清单
│   │       ├── games.py                # 比赛与盘口
│   │       └── health.py
│   └── cli/
│       ├── __init__.py
│       ├── main.py                     # ★ typer 入口
│       └── commands.py                 # collect/backtest/recommend/notify
├── tests/
│   ├── conftest.py                     # fixtures：tmp db、fake collector
│   ├── test_core/
│   │   ├── test_timeutil.py
│   │   └── test_config.py
│   ├── test_collectors/
│   │   ├── test_http.py                # ★ 403 回归 + 重试 + 超时
│   │   ├── test_oddsgap.py             # ★ 解析真实 CSV 样本
│   │   ├── test_nba_cdn.py
│   │   └── test_espn.py
│   ├── test_models/
│   │   ├── test_totals.py              # ORM 约束
│   │   └── test_game.py
│   ├── test_features/
│   │   ├── test_market.py              # ★ 去水 + 共识线
│   │   ├── test_team_form.py
│   │   └── test_player_form.py
│   ├── test_models_ml/
│   │   ├── test_totals_model.py
│   │   └── test_monte_carlo.py
│   ├── test_recommend/
│   │   ├── test_no_vig.py
│   │   ├── test_value_score.py
│   │   └── test_service.py
│   ├── test_backtest/
│   │   ├── test_asof.py                # ★ 前视偏差守卫
│   │   ├── test_walk_forward.py
│   │   └── test_metrics.py
│   ├── test_ai/
│   │   ├── test_judge.py               # ★ Judge 能拦住幻觉数字
│   │   └── test_fallback.py
│   ├── test_notify/
│   │   ├── test_renderer.py
│   │   └── test_feishu.py
│   └── test_api/
│       └── test_recommendations.py
```

---

## 3. 任务分解（16 个任务，每个独立可测可提交）

### 依赖关系

```
TASK 1 ──┬─→ TASK 2 ──┬─→ TASK 4 ──┐
          │            ├─→ TASK 5 ──┼─→ TASK 7 ──→ TASK 9 ──┬─→ TASK 10 ──→ TASK 12 ──┐
          └─→ TASK 3 ──┘            │                         ├─→ TASK 11 ──┘             │
                                     └─→ TASK 6 ───────────────┘                             │
                                     ┌─→ TASK 8 ─────────────────────────────────────────────┤
                                                                          TASK 13 ←───────────┘
                                                                              ↓
                                                            TASK 14 → TASK 15 → TASK 16
```

---

### TASK 1：项目骨架 + 配置 + 依赖固化

**目的**：把「解释器选哪个」「依赖有哪些」写死，后面每个任务不再纠结。

**文件**：
- `pyproject.toml` — 依赖清单 + `[tool.pytest.ini_options]` + `[tool.ruff]`
- `.gitignore` — `.env` / `data/` / `*.db` / `.venv/` / `__pycache__/`
- `.env.example` — 所有配置项占位（无真实值）
- `backend/__init__.py`、`backend/core/__init__.py`
- `backend/core/config.py` — pydantic-settings 配置类
- `backend/core/timeutil.py` — UTC 时间工具
- `backend/core/logging.py` — 结构化日志
- `tests/test_core/test_timeutil.py`、`tests/test_core/test_config.py`

**步骤 1：写失败测试**

`tests/test_core/test_timeutil.py`：
- 测试名：`test_utc_now_returns_timezone_aware_utc`
  - 断言：`utc_now().tzinfo` 是 `timezone.utc`，且 `utcoffset() == timedelta(0)`
- 测试名：`test_to_utc_rejects_naive_datetime`
  - 断言：传 naive datetime 给 `to_utc()` 必须抛 `ValueError`，消息含 "naive"
- 测试名：`test_to_utc_converts_offset_datetime`
  - 断言：`to_utc(datetime(2026,1,1,12,0,tzinfo=timezone(timedelta(hours=8))))` == `2026-01-01 04:00:00+00:00`

`tests/test_core/test_config.py`：
- 测试名：`test_settings_defaults_to_local_sqlite`
  - 断言：`Settings().database_url` 以 `"sqlite:///"` 开头
- 测试名：`test_settings_reads_env_overrides`
  - 断言：设环境变量 `NBA_DATABASE_URL` 后 `Settings().database_url` 等于该值
- 测试名：`test_settings_rejects_invalid_poll_interval`
  - 断言：`Settings(poll_interval_seconds=0)` 必须抛 `ValidationError`

**步骤 2：跑测试确认失败**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_core/ -v
```
期望：`ModuleNotFoundError: No module named 'backend'`（2 个文件都 ImportError）

**步骤 3：实现**

`backend/core/timeutil.py`：
- `utc_now() -> datetime`：返回 `datetime.now(timezone.utc)`
- `to_utc(dt: datetime) -> datetime`：naive → 抛 `ValueError("naive datetime not allowed")`；aware → `dt.astimezone(timezone.utc)`
- `parse_iso(s: str) -> datetime`：解析 ISO8601 字符串为 aware UTC；无时区后缀则视为 UTC
- `game_date_utc(dt: datetime) -> date`：`dt.astimezone(timezone(timedelta(hours=-5))).date()`（NBA 官方用 ET，本项目统一 ET 转当地日期）

`backend/core/config.py`：
- pydantic-settings `BaseSettings`，`env_prefix="NBA_"`
- 字段：`database_url`（默认 `sqlite:///./data/nba.db`）、`poll_interval_seconds`（默认 600，`gt=0`）、`llm_api_key`（默认 None）、`llm_model`（默认 `"gpt-4o-mini"`）、`feishu_webhook`（默认 None）、`dingtalk_webhook`（默认 None）、`http_timeout_seconds`（默认 30，`gt=0`）、`http_max_retries`（默认 3，`ge=0`）

`backend/core/logging.py`：
- `setup_logging(level: str = "INFO") -> None`：配置 root logger
- `get_logger(name: str) -> logging.Logger`
- 格式含 `run_id`（每次进程启动生成 uuid4 hex 前 8 位）

`pyproject.toml`：
```toml
[project]
name = "nba-betting"
version = "0.1.0"
requires-python = ">=3.9,<3.13"
dependencies = [
  "curl_cffi>=0.13", "sqlalchemy>=2.0", "fastapi>=0.128", "pydantic>=2.13",
  "pydantic-settings>=2.0", "numpy>=2.0", "pandas>=2.3", "scikit-learn>=1.6",
  "lightgbm>=4.5", "scipy>=1.13", "tenacity>=9.1", "langgraph>=0.6",
  "langchain-core>=0.3", "typer>=0.12", "rich>=13.0", "click>=8.1",
  "httpx>=0.28", "python-dateutil>=2.9", "tzdata>=2025.2", "pyarrow>=16.0",
]
[project.optional-dependencies]
llm = ["openai>=1.40"]
dev = ["pytest>=8.4", "ruff>=0.6"]
[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-v --strict-markers"
pythonpath = ["."]
[tool.ruff]
line-length = 100
target-version = "py39"
```

**步骤 4：装依赖**
```bash
/usr/bin/python3 -m pip install --user "pydantic-settings>=2.0" "lightgbm>=4.5" "typer>=0.12" "rich>=13.0" "pyarrow>=16.0" "openai>=1.40" "ruff>=0.6" 2>&1 | tail -5
```
期望：`Successfully installed ...`（注意 `--user`，因为系统 Python 无 sudo）

**步骤 5：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_core/ -v
```
期望：**5 passed**（3 timeutil + 3 config = 6 个测试全绿）

**步骤 6：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && git commit -m "feat(nba-betting): 项目骨架 + 配置 + UTC 时间工具（TASK 1）"
```

---

### TASK 2：HTTP 层 + curl_cffi 封装

**目的**：把 TLS 伪装、重试、超时、403 回归测试固化在一个地方。

**文件**：
- `backend/collectors/http.py` — `HttpClient` 类
- `tests/test_collectors/test_http.py`

**步骤 1：写失败测试**

`tests/test_collectors/test_http.py`：
- 测试名：`test_default_headers_include_referer_and_origin`
  - 断言：`HttpClient().headers["Referer"] == "https://www.nba.com/"`，`headers["Origin"] == "https://www.nba.com/"`
- 测试名：`test_get_returns_json_on_success`
  - 断言：用 `monkeypatch` 替换内部 `_request` 返回 `{"a": 1}`，`client.get_json("https://x")` == `{"a": 1}`
- 测试名：`test_get_raises_http_error_on_403`
  - 断言：mock 返回 403 → 抛 `HttpStatusError`，`.status_code == 403`
- 测试名：`test_get_raises_after_max_retries`
  - 断言：mock 每次抛 `TimeoutException` → `get_json` 最终抛 `TimeoutException` 且调用次数 == `http_max_retries + 1`
- 测试名：`test_retries_are_not_applied_to_4xx_except_429`
  - 断言：mock 返回 404 → 只调用 1 次（不重试）
- 测试名：`test_real_nba_cdn_request_succeeds_with_impersonation`
  - 断言（**集成测试，默认 skip，可用 `RUN_NETWORK_TESTS=1` 打开**）：真实请求 `cdn.nba.com` 的 scoreboard，HTTP 200 且 JSON 可解析
  - **关键**：这个测试必须有**对照组** —— 断言普通 `urllib` 请求同一 URL 返回 403

**步骤 2：跑测试确认失败**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_collectors/test_http.py -v
```
期望：`ImportError: cannot import name 'HttpClient'`

**步骤 3：实现**

`backend/collectors/http.py`：
```python
class HttpStatusError(Exception):
    def __init__(self, url: str, status_code: int, body: str):
        self.url, self.status_code, self.body = url, status_code, body
        super().__init__(f"HTTP {status_code} for {url}")

class HttpClient:
    def __init__(self, timeout: int = 30, max_retries: int = 3, impersonate: str = "chrome"):
        ...
    @property
    def headers(self) -> dict: ...
    def get_text(self, url, params=None) -> str
    def get_json(self, url, params=None) -> Any
    def get_bytes(self, url, params=None) -> bytes
```
- 用 `tenacity` 的 `retry` 装饰器：`stop=stop_after_attempt(max_retries + 1)`、`retry=retry_if_exception_type((TimeoutException, ConnectionError))`、`wait=wait_exponential(multiplier=1, min=1, max=8)`
- 4xx（除 429）**不重试**，直接抛 `HttpStatusError`
- 所有方法走 `curl_cffi.requests.get(..., impersonate=self.impersonate)`

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_collectors/test_http.py -v
```
期望：**6 passed**

**步骤 5：验证真实网络**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && RUN_NETWORK_TESTS=1 /usr/bin/python3 -m pytest tests/test_collectors/test_http.py -v -k "real_nba_cdn"
```
期望：**1 passed**（证明 curl_cffi 能过，普通 urllib 被 403）

**步骤 6：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && git commit -m "feat(nba-betting): HTTP 层 + curl_cffi TLS 伪装封装（TASK 2）"
```

---

### TASK 3：ORM 模型 + 迁移

**文件**：
- `backend/models/base.py` — `Base = declarative_base()`
- `backend/models/game.py` — `Game`, `Team`
- `backend/models/player.py` — `Player`, `PlayerGameStat`
- `backend/models/totals.py` — `TotalLine`, `OddsSnapshot`
- `backend/models/recommendation.py` — `Recommendation`
- `backend/core/db.py` — engine/session 工厂
- `tests/test_models/test_totals.py`、`tests/test_models/test_game.py`

**步骤 1：写失败测试**

`tests/test_models/test_totals.py`：
- 测试名：`test_total_line_requires_side_in_over_under`
  - 断言：`TotalLine(side="spread")` 插入后 `IntegrityError`（用 `CheckConstraint`）
- 测试名：`test_total_line_unique_on_game_source_book_line_side`
  - 断言：插入完全相同的 `(game_id, source, book, line, side)` 两次 → 第二次 `IntegrityError`
- 测试名：`test_odds_snapshot_is_append_only`
  - 断言：同一 `(game_id, book)` 不同 `captured_at` 可以插多行；查询返回 2 行
- 测试名：`test_game_id_is_unique`
  - 断言：重复 `game_id` → `IntegrityError`

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

ORM 字段严格按架构文档 §3.2：
- `Game`: `game_id`(str, PK), `season`, `game_date`(Date), `home_team_id`(FK→Team.team_id), `away_team_id`, `home_score`, `away_score`, `status`, `commence_time`(DateTime UTC)
- `Team`: `team_id`(int, PK), `tricode`(unique), `city`, `name`, `conference`
- `Player`: `person_id`(int, PK), `team_id`(FK nullable), `first_name`, `last_name`
- `PlayerGameStat`: `game_id`(FK), `person_id`(FK), `minutes`, `points`, `field_goals_attempted/made`, `three_pointers_attempted/made`, `free_throws_attempted/made`, `assists`, `rebounds_total`, `rebounds_offensive`, `turnovers`, `steals`, `blocks`, `plus_minus`, `starter`, `points_in_paint`, `points_second_chance`, `points_fast_break`；复合 PK `(game_id, person_id)`
- `TotalLine`: `id`(PK autoincr), `game_id`(FK), `source`, `book`, `line`(Float), `side`(CheckConstraint in over/under), `open_odds`, `open_ts`, `close_odds`, `close_ts`, `movement_pp`, `is_pinnacle_open`(Bool default False)；UniqueConstraint `(game_id, source, book, line, side)`
- `OddsSnapshot`: `id`(PK), `game_id`(FK), `captured_at`(DateTime UTC, index), `source`, `book`, `line`(Float nullable), `opening_line`, `odds`, `opening_odds`, `trend`
- `Recommendation`: `id`(PK), `game_id`, `created_at`, `model_total`, `p10`, `p25`, `p50`, `p75`, `p90`, `consensus_line`, `no_vig_over_prob`, `no_vig_under_prob`, `implied_prob`, `edge`, `ev`, `value_score`, `side`, `line`, `odds`, `book`, `decision`(enum: bet/pass), `reason`(Text), `llm_narrative`(Text nullable)

`backend/core/db.py`：
- `get_engine(url: str | None = None) -> Engine`（`sqlite:///...` 时开 `check_same_thread=False` + `PRAGMA journal_mode=WAL` + `PRAGMA foreign_keys=ON`）
- `get_session_factory(engine)` → `sessionmaker`
- `init_db(engine)` → `Base.metadata.create_all(engine)`

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_models/ -v
```
期望：**4+ passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): ORM 模型 + 约束 + DB 工厂（TASK 3）"
```

---

### TASK 4：NBA CDN 采集器（比分 / boxscore / playbyplay）

**文件**：
- `backend/collectors/base.py` — `Collector` Protocol + dataclass 契约
- `backend/collectors/nba_cdn.py` — `NbaCdnCollector`
- `tests/test_collectors/test_nba_cdn.py`

**步骤 1：写失败测试**（用 `scripts/verify_data_sources.py` 里已验证的真实 JSON 做 fixture）

`tests/test_collectors/test_nba_cdn.py`：
- 测试名：`test_parse_boxscore_returns_player_stats_for_both_teams`
  - 断言：喂真实 boxscore JSON 样本 → `len(result.home_players) == len(result.away_players)`，且总数 == 30（NBA 两队各 15 人上限内）
- 测试名：`test_parse_boxscore_maps_iso8601_minutes_to_float`
  - 断言：`"PT45M15.10S"` → `45.25`（分钟数）
- 测试名：`test_parse_boxscore_extracts_script_fields`
  - 断言：某球员统计含 `pointsInThePaint` → 解析结果 `points_in_paint` 等于该值
- 测试名：`test_fetch_scoreboard_returns_todays_games`
  - 断言（网络测试，默认 skip）：真实请求 → HTTP 200 且 `games` 是 list
- 测试名：`test_fetch_boxscore_rejects_missing_game`
  - 断言：请求不存在的 gameId → 抛 `HttpStatusError`（404）

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

`backend/collectors/base.py`：
```python
@dataclass(frozen=True)
class PlayerStat:
    person_id: int
    team_id: int
    minutes: float
    points: int
    field_goals_attempted: int
    field_goals_made: int
    three_pointers_attempted: int
    three_pointers_made: int
    free_throws_attempted: int
    free_throws_made: int
    assists: int
    rebounds_total: int
    rebounds_offensive: int
    turnovers: int
    steals: int
    blocks: int
    plus_minus: float
    starter: bool
    points_in_paint: int
    points_second_chance: int
    points_fast_break: int

@dataclass(frozen=True)
class BoxScore:
    game_id: str
    home_team_id: int
    away_team_id: int
    home_score: int | None
    away_score: int | None
    home_players: tuple[PlayerStat, ...]
    away_players: tuple[PlayerStat, ...]
```
- `parse_iso_duration(s: str) -> float`：`PT45M15.10S` → `45.251666...`（秒精度保留）
  - 实现：正则 `PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?`，返回 `h*3600 + m*60 + s` **秒**，调用方 `/60` 得分钟
  - ⚠️ **注意**：`minutesCalculated` 是 `PT45M`（更准，用它优先）

`backend/collectors/nba_cdn.py`：
- `NbaCdnCollector(http: HttpClient)`
- `fetch_scoreboard() -> list[dict]`
- `fetch_boxscore(game_id: str) -> BoxScore`
- `fetch_playbyplay(game_id: str) -> list[dict]`
- `CDN_BASE = "https://cdn.nba.com/static/json/liveData"`
- 端点：`{CDN_BASE}/scoreboard/todaysScoreboard_00.json`、`{CDN_BASE}/boxscore/boxscore_{game_id}.json`、`{CDN_BASE}/playbyplay/playbyplay_{game_id}.json`

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_collectors/test_nba_cdn.py -v
```
期望：**5 passed**（网络测试 skip）

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): NBA CDN 采集器（比分/boxscore/pbp）（TASK 4）"
```

---

### TASK 5：TheOddsGap 采集器（★ totals 主源）

**文件**：
- `backend/collectors/oddsgap.py` — `OddsGapCollector`
- `tests/test_collectors/test_oddsgap.py`
- `tests/fixtures/oddsgap_sample.csv` — 真实 CSV 前 50 行（gitignore 不含）

**步骤 1：写失败测试**

`tests/test_collectors/test_oddsgap.py`：
- 测试名：`test_parse_totals_rows_filters_to_total_market`
  - 断言：喂混合 `ml`/`spread`/`total` 的 CSV → 只返回 `market == "total"` 的行
- 测试名：`test_parse_totals_rows_extracts_over_and_under_sides`
  - 断言：结果含 `side` ∈ {`over`, `under`}，且同一 `line` 下两种 side 都存在
- 测试名：`test_parse_totals_rows_maps_pinnacle_open_fields`
  - 断言：`pinn_open_line=220.5` → 结果中 `pinnacle_open_line == 220.5`
- 测试名：`test_parse_totals_rows_parses_timestamps_as_utc`
  - 断言：`"2026-09-28T15:00:24Z"` → aware datetime 且 tzinfo 是 UTC
- 测试名：`test_parse_totals_rows_handles_empty_string_movement`
  - 断言：`movement_pp == ""` → `movement_pp is None`（不抛异常）
- 测试名：`test_parse_totals_rows_reads_int_american_odds`
  - 断言：`"-115"` → `-115.0`（负号保留）
- 测试名：`test_download_returns_bytes`
  - 断言（网络测试，默认 skip）：真实下载 → 字节数 > 1,000,000 且含表头 `pinn_open_line`

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

`backend/collectors/oddsgap.py`：
```python
@dataclass(frozen=True)
class TotalLineRow:
    game_id: str
    source: str            # "theoddsgap"
    book: str
    line: float
    side: str              # "over" | "under"
    open_odds: float | None
    open_ts: datetime | None
    close_odds: float | None
    close_ts: datetime | None
    movement_pp: float | None
    pinnacle_open_line: float | None
    pinnacle_open_price: float | None
    pinnacle_open_ts: datetime | None
    close_best_flag: bool
    away: str
    home: str
    commence_time: datetime

class OddsGapCollector:
    CSV_URL = "https://theoddsgap.com/api/odds-history.csv"
    def __init__(self, http: HttpClient, sport: str = "basketball_nba"): ...
    def download(self) -> bytes                      # params={"sport": self.sport}
    def parse(self, raw: bytes) -> list[TotalLineRow]
    def fetch_totals(self) -> list[TotalLineRow]      # download + parse
```
- `parse` 用 `csv.DictReader(io.StringIO(raw.decode("utf-8")))`
- 空字符串 → `None` 的字段：`earliest_american_odds` / `close_american_odds` / `movement_pp` / `pinn_open_line` / `pinn_open_price` / `pinn_open_ts` / `line`
- 时间戳统一 `parse_iso` → aware UTC
- **只保留 `market == "total"`**（ml/spread 丢弃，因为不做让分）

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_collectors/test_oddsgap.py -v
```
期望：**7 passed**

**步骤 5：真实数据冒烟**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -c "
from backend.collectors.http import HttpClient
from backend.collectors.oddsgap import OddsGapCollector
rows = OddsGapCollector(HttpClient()).fetch_totals()
print('rows =', len(rows))
print('games =', len({r.game_id for r in rows}))
print('books =', len({r.book for r in rows}))
print('sample =', rows[0])
" > /tmp/t5.log 2>&1; cat /tmp/t5.log
```
期望：`rows = 7514`，`books = 20`

**步骤 6：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): TheOddsGap totals 采集器 + Pinnacle 开盘基准（TASK 5）"
```

---

### TASK 6：ESPN 采集器（赛程 + 交叉校验）

**文件**：
- `backend/collectors/espn.py`
- `tests/test_collectors/test_espn.py`

**步骤 1：写失败测试**
- `test_fetch_team_schedule_returns_all_games`（网络）：OKC 2025 赛季 → `len(events) >= 70`
- `test_parse_schedule_extracts_game_id_and_teams`：断言 game_id 形如 `"40170xxxx"`，`home_team_id` 是 int
- `test_fetch_scoreboard_has_no_odds_field`（网络）：断言 `competitions[0].get("odds")` 为 None（印证文档论断）
- `test_core_odds_endpoint_returns_provider`（网络）：`sports.core.api.espn.com/.../odds` → HTTP 200 且 `provider.name` 非空
- `test_core_odds_items_may_include_total_market`（网络）：断言 `items` 中若有 `market` 字段，其取值集合 ⊆ {`moneyline`, `spread`, `total`}（**这条不预设 total 一定存在** —— 待验证）

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**
```python
class EspnCollector:
    SITE_BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
    CORE_BASE = "https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba"
    def fetch_team_schedule(self, tricode: str, season: int) -> list[dict]
    def fetch_scoreboard(self, date: str, limit: int = 100) -> list[dict]
    def fetch_core_odds(self, event_id: str, competition_id: str) -> dict | None
    def fetch_boxscore(self, event_id: str) -> dict
```
- `CORE_BASE` 用**不同 Host**（`sports.core.api.espn.com`），不是 `site.api.espn.com` —— 端点不同

**步骤 4：验证** → `pytest tests/test_collectors/test_espn.py -v` 期望 **5 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): ESPN 采集器 + core API 实时盘口备源（TASK 6）"
```

---

### TASK 7：归档调度器 + 自建实时盘口快照

**文件**：
- `backend/collectors/scheduler.py`
- `tests/test_collectors/test_scheduler.py`

**步骤 1：写失败测试**
- `test_scheduler_polls_configured_sources`：mock collector → 断言每个源都被调用一次
- `test_scheduler_snapshots_odds_with_captured_at_utc`：断言写入的 `OddsSnapshot.captured_at` 是 aware UTC
- `test_scheduler_does_not_duplicate_snapshot_same_instant`：同一秒两次轮询 → 只写 1 行（去重）
- `test_scheduler_continues_after_one_source_fails`：源 A 抛异常 → 源 B 仍被调用，且记录错误日志

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**
```python
class ArchiveScheduler:
    def __init__(self, collectors: list[Collector], session_factory, poll_interval_seconds: int = 600): ...
    def poll_once(self) -> dict[str, int]      # {"nba_cdn": 12, "oddsgap": 43}
    def run_forever(self) -> None              # while True: poll_once(); sleep(interval)
```
- **append-only**：`OddsSnapshot` 每次插新行
- 去重：同 `(game_id, book, captured_at 秒级)` 已存在则跳过
- **磁盘保护**：`poll_once` 前检查 `data/` 剩余空间 < 2 GiB → 警告并跳过归档（不影响采集）

**步骤 4：验证** → 期望 **4 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): 归档调度器 + append-only 实时盘口快照（TASK 7）"
```

---

### TASK 8：历史回填脚本（theoddsgap + Kaggle + CDN boxscore）

**文件**：
- `backend/collectors/backfill.py`
- `scripts/backfill_history.py`
- `tests/test_collectors/test_backfill.py`

**步骤 1：写失败测试**
- `test_backfill_oddsgap_persists_total_lines`：喂 fixture CSV → DB 里 `TotalLine` 行数 == fixture 中 total 行数
- `test_backfill_maps_theoddsgap_game_id_to_nba_game_id`：断言 `nba-2026-10-20-bostonceltics-detroitpistons` 能通过 `away`/`home`/`commence_time` 匹配到 `Game.game_id`（NBA 官方 `0022600123` 形式）
- `test_backfill_is_idempotent`：跑两次 → `TotalLine` 行数不变（唯一约束生效）
- `test_backfill_skips_unmatched_games`：无法匹配的 game_id → 记入 `skipped` 计数，不报错
- `test_backfill_respects_disk_space_limit`：磁盘不足 → 抛 `InsufficientDiskSpace`，不写任何行

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**
```python
class HistoryBackfiller:
    def backfill_oddsgap(self, raw: bytes) -> dict[str, int]   # {"inserted": n, "skipped": m}
    def backfill_kaggle(self, csv_path: Path) -> dict[str, int]
    def backfill_boxscores(self, game_ids: list[str]) -> dict[str, int]
```
- **game_id 映射是关键难点**：
  - theoddsgap: `nba-2026-10-20-bostonceltics-detroitpistons` → 拆出日期 + 队名 slug
  - NBA 官方: `0022600123` → 赛季 `00226` + 场次 `00123`
  - **映射策略**：先用「日期 + 主队 tricode」建索引匹配；匹配不上再走 ESPN 赛程用日期 + 队名匹配
- **磁盘保护**：写库前 `shutil.disk_usage()` 检查 < 2 GiB 直接抛错
- **Kaggle 导入**：
  - 优先尝试 `kaggle datasets download -d minmaxer/nba-closing-lines-ats-2025-26 -p data/kaggle/`
  - 失败则提示手动下载（文档已记录直连 API 404）

**步骤 4：验证** → `pytest tests/test_collectors/test_backfill.py -v` 期望 **5 passed**

**步骤 5：真实执行**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 scripts/backfill_history.py --source oddsgap --limit-games 43 > /tmp/backfill.log 2>&1; cat /tmp/backfill.log
```
期望：`inserted` > 0，`skipped` 有值（说明映射有未匹配项，正常）

**步骤 6：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): 历史回填 + game_id 映射 + 磁盘保护（TASK 8）"
```

---

### TASK 9：特征层（TeamForm / PlayerForm / Script / Market）

**文件**：
- `backend/features/market.py` — ★ 去水 + 共识线
- `backend/features/team_form.py`
- `backend/features/player_form.py`
- `backend/features/script.py`
- `tests/test_features/test_market.py` 等

**步骤 1：写失败测试**

`tests/test_features/test_market.py`：
- 测试名：`test_implied_prob_no_vig_returns_5050_for_equal_odds`
  - 断言：`implied_prob_no_vig(1.91, 1.91)` → `(0.5, 0.5)`（浮点误差 < 1e-9）
- 测试名：`test_implied_prob_no_vig_preserves_ratio`
  - 断言：`implied_prob_no_vig(2.00, 1.80)` → over 概率 > under 概率，且两者和 == 1.0
- 测试名：`test_implied_prob_no_vig_removes_vig`
  - 断言：`implied_prob_no_vig(1.91, 1.91)` 的 over 概率 **小于** `1/1.91`（证明水位被去掉）
- 测试名：`test_consensus_total_line_uses_median`
  - 断言：`consensus_total_line([220.5, 221.0, 221.5])` == `221.0`
- 测试名：`test_consensus_total_line_ignores_outlier`
  - 断言：`consensus_total_line([220.5, 221.0, 221.5, 250.0])` == `221.0`（中位数抗离群）
- 测试名：`test_market_features_include_pinnacle_reference`
  - 断言：构造含 Pinnacle 的行 → `MarketFeatures.pinnacle_open_line` 被正确填充
- 测试名：`test_edge_calculation_is_direction_aware`
  - 断言：模型 P(over)=0.55，市场 no-vig P(over)=0.50 → `edge_over > 0`；反之 `edge_under > 0`

`tests/test_features/test_team_form.py`：
- `test_pace_is_points_per_100_possessions`：断言给定 possessions 计算正确
- `test_offensive_rating_uses_rolling_window`：只取最近 N 场

`tests/test_features/test_player_form.py`：
- `test_expected_availability_flags_missing_player`：近 7 场出场 7 次但今天不在 roster → `expected_minutes` 打折
- `test_player_form_uses_only_prior_games`：断言特征不含本场数据（防前视偏差）

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

`backend/features/market.py`：
```python
def implied_prob_no_vig(odds_over: float, odds_under: float) -> tuple[float, float]:
    """博彩公司水位去除。odds 为十进制（如 1.91）。"""
    if odds_over <= 1.0 or odds_under <= 1.0:
        raise ValueError("odds must be > 1.0")
    raw_over = 1.0 / odds_over
    raw_under = 1.0 / odds_under
    overround = raw_over + raw_under
    return raw_over / overround, raw_under / overround

def consensus_total_line(lines: Sequence[float]) -> float:
    """市场共识总分线：中位数（对离群值鲁棒）"""
    if not lines:
        raise ValueError("lines must not be empty")
    return statistics.median(lines)

@dataclass(frozen=True)
class MarketFeatures:
    consensus_line: float
    no_vig_over_prob: float
    no_vig_under_prob: float
    pinnacle_open_line: float | None
    pinnacle_open_price: float | None
    line_movement_pp: float | None
    n_books: int
```

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_features/ -v
```
期望：**≥ 12 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): 特征层（去水 + 共识线 + 球队/球员/剧本）（TASK 9）"
```

---

### TASK 10：TotalsModel（分位回归）

**文件**：
- `backend/models_ml/totals_model.py`
- `tests/test_models_ml/test_totals_model.py`

**步骤 1：写失败测试**
- `test_predict_returns_quantiles_for_each_game`：断言输出含 `p10/p25/p50/p75/p90` 且 `p10 <= p25 <= p50 <= p75 <= p90`
- `test_predict_median_is_close_to_mean_on_constant_data`：构造恒定 220 的训练集 → `p50` 落在 215-225
- `test_quantile_intervals_have_positive_width`：断言 `p90 - p10 > 0`
- `test_fit_rejects_insufficient_rows`：少于 30 行 → 抛 `InsufficientTrainingData`
- `test_model_is_deterministic_with_fixed_seed`：两次 fit 同数据 → 预测完全相同

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**
```python
class TotalsModel:
    """总分分位回归：LightGBM quantile objective + sklearn fallback。"""
    def __init__(self, quantiles: tuple[float, ...] = (0.10, 0.25, 0.50, 0.75, 0.90), seed: int = 42): ...
    def fit(self, X: pd.DataFrame, y: np.ndarray) -> "TotalsModel"
    def predict(self, X: pd.DataFrame) -> pd.DataFrame   # 列 = p10,p25,p50,p75,p90
    def feature_importance(self) -> pd.Series
```
- LightGBM `objective="quantile", alpha=q` 逐分位训练 5 个模型
- LightGBM 不可用时 fallback 到 `sklearn.ensemble.GradientBoostingRegressor(loss="quantile", alpha=q)`
- `random_state=seed` 保证确定性

**步骤 4：验证** → 期望 **5 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): TotalsModel 分位回归（TASK 10）"
```

---

### TASK 11：QuarterModel + 蒙特卡洛

**文件**：
- `backend/models_ml/quarter_model.py`
- `backend/models_ml/monte_carlo.py`
- `tests/test_models_ml/test_monte_carlo.py`

**步骤 1：写失败测试**
- `test_simulate_total_returns_distribution_within_bounds`：模拟 10,000 次 → 均值在真实均值 ±5
- `test_simulate_total_is_seed_reproducible`：同 seed 两次 → 结果数组完全相同
- `test_simulate_respects_quarter_sum`：模拟总分 ≈ 4 个分节之和（容差 0.5）
- `test_quarter_model_predicts_four_quarters`：输出 4 个分节得分
- `test_quarter_predictions_sum_equals_total_prediction`：分位模型 p50 ≈ 分节模型之和（容差 3 分）

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**
```python
class QuarterModel:
    """分节得分模型：基于 playbyplay 的分节统计 + 回归。"""
    def fit(self, X, y) -> "QuarterModel"      # y 形状 (n, 4)
    def predict(self, X) -> np.ndarray          # 形状 (n, 4)

def simulate_total(quarter_means: np.ndarray, quarter_stds: np.ndarray,
                   n_sims: int = 10000, seed: int = 42) -> np.ndarray:
    """蒙特卡洛模拟总分分布（正态近似分节得分后求和）。"""
```
- 用 `np.random.default_rng(seed)` 保证可复现
- 分节均值来自 `QuarterModel`，标准差来自历史残差

**步骤 4：验证** → 期望 **5 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): QuarterModel + 蒙特卡洛总分模拟（TASK 11）"
```

---

### TASK 12：ValueScore + 门槛 + 排序

**文件**：
- `backend/recommend/no_vig.py`
- `backend/recommend/value_score.py`
- `backend/recommend/service.py`
- `tests/test_recommend/test_no_vig.py`、`test_value_score.py`、`test_service.py`

**步骤 1：写失败测试**

`test_no_vig.py`：
- `test_no_vig_module_matches_features_market`：两处实现结果一致（防重复实现漂移）
- `test_no_vig_handles_american_odds_input`：`implied_prob_from_american(-115)` → 十进制 1.8696

`test_value_score.py`：
- `test_ev_positive_when_model_prob_exceeds_market`：模型 0.55 vs 市场 0.50，赔率 1.91 → `ev > 0`
- `test_ev_formula_matches_manual_calc`：断言 `ev == model_prob * odds - 1`（误差 < 1e-9）
- `test_decision_is_pass_when_ev_below_threshold`：EV=0.02 < 3% 门槛 → `decision == "pass"`
- `test_decision_is_bet_when_ev_above_threshold`：EV=0.05 → `decision == "bet"`
- `test_bet_requires_edge_threshold`：模型优势 < 1% → 即使 EV 高也 `pass`
- `test_only_over_or_under_side_emitted`：断言 `side` ∈ {`over`, `under`}，无 `spread`

`test_service.py`：
- `test_service_renders_todays_recommendations`：给定固定输入 → 输出条数正确，每条含 `game_id` / `side` / `line` / `odds` / `ev` / `reason`
- `test_service_includes_rejected_candidates_with_reason`：EV 不足的也返回，但 `decision == "pass"` 且 `reason` 说明原因
- `test_service_sorts_by_value_score_desc`：断言按 `value_score` 降序

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

`backend/recommend/no_vig.py`：
- `implied_prob_from_american(odds: float) -> float`：`-115` → `1/1.869565...`
  - 正数 `+130` → `1 + 100/130`
- `implied_prob_no_vig(...)` —— **从 `features/market.py` 导入**，不重复实现

`backend/recommend/value_score.py`：
```python
@dataclass(frozen=True)
class ValueScore:
    game_id: str
    side: str              # "over" | "under"
    line: float
    odds: float            # 十进制
    book: str
    model_prob: float
    market_prob: float     # no-vig
    edge: float
    ev: float
    value_score: float
    decision: str          # "bet" | "pass"
    reason: str

def compute_ev(model_prob: float, decimal_odds: float) -> float:
    return model_prob * decimal_odds - 1.0

def score_candidate(...) -> ValueScore
```
- **硬门槛**：`ev >= 0.03` **且** `edge >= 0.01` 才 `decision == "bet"`
- `value_score` = `edge / max(stdev_of_model_prob, 1e-6)`（类似 Kelly 的标准化优势）

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_recommend/ -v
```
期望：**≥ 11 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): ValueScore + EV 门槛 + 排序（只做 over/under）（TASK 12）"
```

---

### TASK 13：Walk-forward 回测 + CLV

**文件**：
- `backend/backtest/asof.py` — ★ 前视偏差守卫
- `backend/backtest/walk_forward.py`
- `backend/backtest/metrics.py`
- `tests/test_backtest/test_asof.py`、`test_walk_forward.py`、`test_metrics.py`

**步骤 1：写失败测试**

`test_asof.py`：
- `test_asof_filter_excludes_future_rows`：给 3 行（2 行未来）→ 只返回 1 行
- `test_asof_raises_on_naive_timestamp`：naive datetime → `ValueError`
- `test_asof_filter_uses_inclusive_boundary`：`as_of == row.available_at` → 该行**包含**（<=）

`test_walk_forward.py`：
- `test_fold_never_trains_on_future_games`：构造数据 → 断言训练集最大日期 < 验证集最小日期
- `test_folds_are_chronological`：断言 fold 的起止日期递增
- `test_fold_uses_expanding_window`：第 2 折训练集比第 1 折大

`test_metrics.py`：
- `test_brier_score_is_zero_for_perfect_predictions`：全对 → 0.0
- `test_brier_score_known_value`：手算值匹配
- `test_log_loss_handles_probability_zero`：`p=0` → 返回 `inf` 不抛异常
- `test_clv_compares_closing_prob_to_market`：模型概率 0.55 vs 收盘 no-vig 0.50 → CLV > 0
- `test_roi_from_bets`：`win_rate=0.55, odds=1.91` → ROI 计算正确

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

`backend/backtest/asof.py`：
```python
def as_of_filter(rows: Sequence[Row], as_of: datetime) -> list[Row]:
    """只保留 available_at <= as_of 的行。as_of 必须是 aware UTC。"""
    to_utc(as_of)  # 校验
    return [r for r in rows if r.available_at <= as_of]

def assert_no_future_leakage(train_max_ts: datetime, valid_min_ts: datetime) -> None:
    if train_max_ts >= valid_min_ts:
        raise LookAheadError(...)
```
- 关键：**每个特征行必须带 `available_at`** —— 这是防前视偏差的地基

`backend/backtest/metrics.py`：
```python
def brier_score(y_true: np.ndarray, y_prob: np.ndarray) -> float
def log_loss(y_true: np.ndarray, y_prob: np.ndarray, eps: float = 1e-15) -> float
def clv(model_prob: float, closing_no_vig_prob: float) -> float   # model_prob - closing_prob
def roi(bets: Sequence[BetResult]) -> float
```

`backend/backtest/walk_forward.py`：
```python
@dataclass
class Fold:
    fold_index: int
    train_start: date
    train_end: date
    valid_start: date
    valid_end: date

def make_expanding_folds(dates: Sequence[date], n_folds: int = 5,
                         min_train_games: int = 200) -> list[Fold]
def run_walk_forward(db, feature_fn, model_factory, n_folds: int = 5) -> BacktestResult
```
- 严格按时间切分，**绝不打乱**（`train_end < valid_start`）

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_backtest/ -v
```
期望：**≥ 11 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): walk-forward 回测 + CLV + 前视偏差守卫（TASK 13）"
```

---

### TASK 14：LangGraph + LLM Analyst + Judge

**文件**：
- `backend/ai/graph.py`
- `backend/ai/analyst.py`
- `backend/ai/judge.py`
- `backend/ai/fallback.py`
- `tests/test_ai/test_judge.py`、`test_fallback.py`

**步骤 1：写失败测试**

`test_judge.py`（★ 核心）：
- `test_judge_rejects_number_not_in_source_data`：LLM 输出 "总分会到 245 分"，但源数据里没有 245 → `judge` 判定失败，返回 `verdict="reject"`
- `test_judge_accepts_number_present_in_source_data`：源数据含 221.5 → 通过
- `test_judge_detects_probability_out_of_range`：输出 "概率 120%" → 拒绝
- `test_judge_detects_line_mismatch`：LLM 说 218.5 但源数据是 221.5 → 拒绝
- `test_judge_returns_reasons_list`：拒绝时 `reasons` 非空且可读

`test_fallback.py`：
- `test_fallback_template_contains_required_sections`：LLM 不可用 → 模板文案含「结论/盘口/模型/风险」
- `test_fallback_does_not_contain_placeholder_text`：断言无 "TODO" / "None" / "N/A"

`test_analyst.py`：
- `test_analyst_output_never_contains_numeric_forecasts`：断言 LLM 输出里不含「预计 XXX 分」类断言（LLM 只描述，不预测）

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

`backend/ai/judge.py`：
```python
@dataclass(frozen=True)
class JudgeVerdict:
    ok: bool
    reasons: tuple[str, ...]

class Judge:
    """校验 LLM 生成的文案：所有数字必须能在 source_data 里找到。"""
    def __init__(self, source_data: dict): ...
    def check(self, narrative: str) -> JudgeVerdict
```
- 提取 narrative 里所有数字（含小数），逐一在 `source_data` 的**扁平化值集合**里找
- 允许的白名单：常识性小数（0.5 的倍数百分比等）—— 但**保守起见默认全部必须可追溯**
- 百分比要能还原成小数再匹配
- 概率必须 ∈ [0, 1]

`backend/ai/analyst.py`：
```python
class Analyst:
    """LLM 只做剧本解读和理由生成，绝不产出数字。"""
    def generate_narrative(self, features: dict, value_score: ValueScore) -> str
```
- Prompt 明确：「你只能引用给定数据中的数字，不得引入任何新数字」
- `llm_api_key` 缺失 → 直接用 `fallback.render_template()`

`backend/ai/fallback.py`：
```python
def render_template(features: dict, value_score: ValueScore) -> str:
    """LLM 不可用时的确定性文案。"""
```
- 模板含：结论（买/不买）、盘口（over/under X @赔率）、模型（分位区间）、理由（3 条）、风险提示

**步骤 4：验证** → `pytest tests/test_ai/ -v` 期望 **≥ 8 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): LLM Analyst + Judge 数字校验 + 模板降级（TASK 14）"
```

---

### TASK 15：FastAPI + CLI

**文件**：
- `backend/api/app.py`
- `backend/api/routes/recommendations.py`、`games.py`、`health.py`
- `backend/cli/main.py`、`backend/cli/commands.py`
- `tests/test_api/test_recommendations.py`

**步骤 1：写失败测试**

`test_recommendations.py`：
- `test_health_returns_ok`：`GET /api/health` → 200 且 `{"status": "ok"}`
- `test_recommendations_returns_empty_list_when_no_data`：`GET /api/recommendations` → 200 且 `[]`
- `test_recommendations_returns_bet_and_pass`：塞 2 条数据 → 返回 2 条，字段齐全
- `test_recommendations_only_exposes_over_under`：断言所有条目 `side` ∈ {`over`,`under`}
- `test_game_detail_includes_totals_lines`：`GET /api/games/{id}` → 含 `total_lines` 数组

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

`backend/api/app.py`：
```python
app = FastAPI(title="NBA Totals Betting API", version="0.1.0")
app.include_router(health.router, prefix="/api", tags=["health"])
app.include_router(recommendations.router, prefix="/api", tags=["recommendations"])
app.include_router(games.router, prefix="/api", tags=["games"])
```
- 响应模型用 pydantic（`RecommendationOut`），字段与推送层共用 → 保证推送和 API 输出**一致**

`backend/cli/main.py`（typer）：
```python
app = typer.Typer(name="nba-betting")
@app.command()
def collect(source: str = "all", limit_games: int = 0): ...
@app.command()
def backfill(source: str = "oddsgap", limit_games: int = 0): ...
@app.command()
def recommend(as_of: str = "today"): ...
@app.command()
def notify(date: str = "today", target: str = "feishu"): ...
@app.command()
def verify(): ...   # 跑 scripts/verify_data_sources.py
```
- **`recommend` 必须落一份本地文件**（决策 3 选 D：CLI 是一等公民）
  - 输出 `data/recommendations/YYYY-MM-DD.json` + `data/recommendations/YYYY-MM-DD.txt`

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_api/ -v
```
期望：**5 passed**

**步骤 5：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): FastAPI + CLI（TASK 15）"
```

---

### TASK 16：推送集成（飞书 / 钉钉）

**文件**：
- `backend/notify/base.py`
- `backend/notify/renderer.py`
- `backend/notify/feishu.py`
- `backend/notify/dingtalk.py`
- `tests/test_notify/test_renderer.py`、`test_feishu.py`

**步骤 1：写失败测试**

`test_renderer.py`：
- `test_render_card_contains_all_required_sections`：断言含「盘口」「模型」「理由」「风险」「CLV」关键词
- `test_render_card_is_self_contained`：断言不含 `http://` / `https://`（决策 3 要求自包含，不依赖点链接）
- `test_render_card_contains_game_pair`：断言含 "客队 @ 主队"
- `test_render_card_handles_empty_recommendations`：空清单 → 明确文案「今日无满足门槛的盘口」

`test_feishu.py`：
- `test_build_feishu_payload_returns_text_message`：断言 payload 结构 `{"msg_type": "text", "content": {"text": ...}}`
- `test_feishu_notifier_posts_to_webhook`（mock http）：断言调用了 `HttpClient.post`
- `test_feishu_notifier_skips_when_webhook_missing`：无 webhook → 返回 `False`，不抛异常

**步骤 2：跑测试确认失败** → `ImportError`

**步骤 3：实现**

`backend/notify/base.py`：
```python
class Notifier(Protocol):
    def send(self, card: str) -> bool: ...
```

`backend/notify/renderer.py`：
```python
def render_card(recommendations: list[RecommendationOut], generated_at: datetime) -> str:
    """纯文本卡片，自包含，不含外链。"""
```
- 结构：
```
🏀 NBA 大小分推荐 · 2026-11-28
生成时间：2026-11-28 11:00 UTC

────────────
1. Celtics @ Pistons
   盘口：大 218.5 @ -110 (DraftKings)
   模型：P10 208 / P50 221 / P90 234
   市场（去水后）：P(大) 51.2%
   优势：+3.8%   EV：+6.2%   结论：✅ 值得买
   理由：
     · ...
   风险：...
   CLV：...
```

`backend/notify/feishu.py` / `dingtalk.py`：
- `Notifier` 实现，`send(card)` → POST webhook
- **webhook 未配置时返回 `False` 且不抛异常**（本地开发友好）
- 飞书用 `msg_type: "text"`，钉钉用 `msgtype: "text"`

**步骤 4：验证**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m pytest tests/test_notify/ -v
```
期望：**≥ 6 passed**

**步骤 5：端到端冒烟**
```bash
cd /Users/hahaha/Desktop/CODE/nba-betting && /usr/bin/python3 -m backend.cli.main recommend --as-of today > /tmp/reco.log 2>&1; cat /tmp/reco.log
```
期望：生成 `data/recommendations/<today>.json` 和 `.txt`

**步骤 6：提交**
```bash
cd /Users/hahaha/Desktop && git add CODE/nba-betting && \
  git commit -m "feat(nba-betting): 飞书/钉钉推送 + 自包含卡片渲染（TASK 16）"
```

---

## 4. 端到端验收

全部 16 个任务完成后，必须跑通：

```bash
cd /Users/hahaha/Desktop/CODE/nba-betting

# 1. 数据源健康检查
/usr/bin/python3 scripts/verify_data_sources.py > /tmp/v1.log 2>&1; cat /tmp/v1.log
# 期望：24 passed, 0 failed

# 2. 全量测试
/usr/bin/python3 -m pytest -v > /tmp/v2.log 2>&1; tail -20 /tmp/v2.log
# 期望：0 failed

# 3. 真实采集
/usr/bin/python3 scripts/backfill_history.py --source oddsgap --limit-games 43 > /tmp/v3.log 2>&1; cat /tmp/v3.log
# 期望：inserted > 0

# 4. 回测 + CLV
/usr/bin/python3 -m backend.cli.main backtest --folds 5 > /tmp/v4.log 2>&1; cat /tmp/v4.log
# 期望：输出 Brier / log loss / CLV / ROI 数字

# 5. 出今日清单
/usr/bin/python3 -m backend.cli.main recommend --as-of today > /tmp/v5.log 2>&1; cat /tmp/v5.log
# 期望：生成 data/recommendations/<date>.json + .txt
```

**验收标准**：
- ✅ 全部测试 0 failed
- ✅ 数据源验证 24 passed
- ✅ 回测产出**真实的数字**（即使 CLV 为负也要诚实报告）
- ✅ 能出今日推荐清单

---

## 5. 自检清单

- [x] **规格覆盖**：需求文档 §3 的 5 个能力层（采集/建模/AI/推荐/验证）都有对应任务
- [x] **步骤扫描**：无「待定」「适当」「相关处理」等含糊词 —— 每个步骤都给了文件名、签名、断言
- [x] **类型一致性**：`TotalLineRow` / `PlayerStat` / `BoxScore` / `ValueScore` / `MarketFeatures` 在各任务间命名统一
- [x] **审查重点**：
  - 前视偏差 → TASK 13 `asof.py` + `assert_no_future_leakage`
  - LLM 幻觉 → TASK 14 `Judge.check()` 数字追溯
  - 水位侵蚀 → TASK 9 `implied_prob_no_vig`
  - 403 → TASK 2 回归测试
  - 磁盘满 → TASK 7/8 磁盘检查
  - 重复实现 → TASK 12 `no_vig.py` 从 `features/market.py` 导入
- [x] **任务独立**：每个 TASK 有自己的 commit，互不阻塞（依赖顺序已标注）
- [x] **时间预算**：每任务 < 1 小时工作量

---

## 6. 执行方式

**决策 5 选 A：单线程串行。**

- 全部在 `CODE/nba-betting/` 推进，**不切分支**（避免冲突）
- 每个 TASK 结束提交一次 commit
- 每个 TASK 跑测试 → 拿证据 → 才进下一个
- 若某任务连续 2 次失败 → 停下回到根因分析（`.cursor/rules/debugging.mdc`）

---

## 7. 风险与预案

| 风险 | 触发时机 | 预案 |
|---|---|---|
| **磁盘只剩 12 GiB** | TASK 8 回填后 | 归档只存 `theoddsgap` 原始 CSV 快照（3.6MB/周），boxscore 精简字段；随时 `rm data/archive/*.csv.gz` |
| theoddsgap 免费层只有 1 周 | TASK 13 回测 | 样本量不足 → 叠加 Kaggle 1,315 场；若仍不足则**诚实报告样本量**，不编造数字 |
| Kaggle 直连 404 | TASK 8 | 走 `kaggle` CLI；失败则手动下载并放 `data/kaggle/` |
| game_id 映射失败率高 | TASK 8 | 三级回退：日期+tricode → 日期+队名 slug → ESPN 赛程交叉匹配；无法匹配记 `skipped` |
| LightGBM 装不上 | TASK 10 | fallback 到 sklearn `GradientBoostingRegressor(loss="quantile")` |
| model 与 features/ 命名冲突 | TASK 10 | 已用 `models_ml/` 区分（`models/` = ORM） |
| LLM 无 API key | TASK 14 | `fallback.render_template()` 模板文案，不阻塞出单 |

---

## 8. 下一步

**TASK 1 开始**。执行顺序严格按依赖图：

```
TASK 1 → TASK 2 → TASK 3 → TASK 4/5/6 → TASK 7 → TASK 8
       → TASK 9 → TASK 10/11 → TASK 12 → TASK 13 → TASK 14 → TASK 15 → TASK 16
```
