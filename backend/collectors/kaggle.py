"""Kaggle 采集器 —— 历史训练数据（2025-26 完整赛季 + 2026-27 进行中）。

## 为什么需要它

theoddsgap 免费层只给最近一周，回填后也只有 **43 场**。
做分位回归 43 场严重欠拟合。

Kaggle 上的 `minmaxer` 系列给了完整赛季：

| 数据集 | 场次 | 覆盖 |
|---|---|---|
| `nba-closing-lines-ats-2025-26` | 1,315 | 2025-26 完整赛季 |
| `nba-odds-2026-27` | 248 | 2026-27 进行中（每周更新）|

**下载不需要登录 / API Key**：
`https://www.kaggle.com/api/v1/datasets/download/{owner}/{dataset}` 直接返回 zip。

## CSV 关键列

| 列 | 含义 |
|---|---|
| `date_et` | 比赛日期（ET）—— 直接可用，不用自己换算 |
| `start_time_utc` | 开赛时刻（UTC） |
| `home_team` / `away_team` | 队全名 |
| `home_score` / `away_score` | 比分（标签）|
| `overtime` | 是否加时（`True`/`False`）|
| `open_total` | **开盘总分线** ← 特征 |
| `close_total` | **收盘总分线** ← 特征 |
| `close_over_prob` | 收盘 over 概率（已去水）← 特征 + 标签基准 |
| `total_result` | 大小分结果（`over`/`under`）← 标签 |
| `total_margin` | 实际总分与线的差 ← 标签 |

**注意** `open_total` / `close_total` 是**汇总的共识线**（不是逐家博彩公司），
这正好可以做「市场共识线」特征。
"""

from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

from backend.collectors.http import HttpClient
from backend.core.logging import get_logger
from backend.core.timeutil import optional_parse_iso, parse_iso

logger = get_logger(__name__)

KAGGLE_BASE = "https://www.kaggle.com/api/v1/datasets/download"

DATASETS = {
    "2025-26": "minmaxer/nba-closing-lines-ats-2025-26",
    "2026-27": "minmaxer/nba-odds-2026-27",
}


@dataclass(frozen=True)
class KaggleGame:
    """一场比赛的开收盘盘口与结果。"""

    kaggle_game_id: str
    season: str
    game_date: date  # ET
    start_time_utc: Optional[datetime]
    home_team: str
    away_team: str
    home_score: Optional[int]
    away_score: Optional[int]
    overtime: bool
    open_total: Optional[float]
    close_total: Optional[float]
    close_over_prob: Optional[float]
    total_result: Optional[str]  # "over" | "under"
    total_margin: Optional[float]
    bookmakers: Optional[int]

    @property
    def actual_total(self) -> Optional[int]:
        if self.home_score is None or self.away_score is None:
            return None
        return self.home_score + self.away_score


def _opt_float(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _opt_int(value: Optional[str]) -> Optional[int]:
    f = _opt_float(value)
    return int(f) if f is not None else None


def _opt_bool(value: Optional[str]) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes")


class KaggleCollector:
    """Kaggle 历史盘口数据采集器。"""

    name = "kaggle"

    def __init__(self, http: Optional[HttpClient] = None):
        self.http = http or HttpClient()

    def download(self, dataset: str) -> bytes:
        """下载数据集 zip。dataset 形如 `minmaxer/nba-odds-2026-27`。"""
        return self.http.get_bytes(f"{KAGGLE_BASE}/{dataset}")

    def parse(self, raw: bytes) -> list[KaggleGame]:
        """解析 zip（或裸 CSV）-> KaggleGame 列表。"""
        csv_bytes = self._extract_csv(raw)
        text = csv_bytes.decode("utf-8-sig", errors="replace")

        games: list[KaggleGame] = []
        for record in csv.DictReader(io.StringIO(text)):
            game = self._parse_row(record)
            if game is not None:
                games.append(game)
        return games

    def _extract_csv(self, raw: bytes) -> bytes:
        """zip 里取第一个 CSV；已经是 CSV 就直接返回。"""
        if raw[:2] != b"PK":
            return raw
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
            if not names:
                raise ValueError("zip contains no csv file")
            return archive.read(names[0])

    def _parse_row(self, record: dict[str, str]) -> Optional[KaggleGame]:
        """解析一行。缺关键字段返回 None。"""
        game_date_raw = (record.get("date_et") or "").strip()
        if not game_date_raw:
            return None
        try:
            game_date = date.fromisoformat(game_date_raw)
        except ValueError:
            return None

        start_time = None
        raw_start = (record.get("start_time_utc") or "").strip()
        if raw_start:
            try:
                start_time = parse_iso(raw_start)
            except ValueError:
                start_time = optional_parse_iso(raw_start)

        return KaggleGame(
            kaggle_game_id=(record.get("game_id") or "").strip(),
            season=(record.get("season") or "").strip(),
            game_date=game_date,
            start_time_utc=start_time,
            home_team=(record.get("home_team") or "").strip(),
            away_team=(record.get("away_team") or "").strip(),
            home_score=_opt_int(record.get("home_score")),
            away_score=_opt_int(record.get("away_score")),
            overtime=_opt_bool(record.get("overtime")),
            open_total=_opt_float(record.get("open_total")),
            close_total=_opt_float(record.get("close_total")),
            close_over_prob=_opt_float(record.get("close_over_prob")),
            total_result=(record.get("total_result") or "").strip().lower() or None,
            total_margin=_opt_float(record.get("total_margin")),
            bookmakers=_opt_int(record.get("bookmakers")),
        )

    def fetch_season(self, season: str) -> list[KaggleGame]:
        """拉取并解析一个赛季。"""
        dataset = DATASETS.get(season)
        if dataset is None:
            raise ValueError(f"unknown season {season!r}; known: {list(DATASETS)}")
        games = self.parse(self.download(dataset))
        logger.info("kaggle %s: parsed %s games", season, len(games))
        return games

    def fetch_all(self) -> list[KaggleGame]:
        """拉取所有已知赛季。"""
        games: list[KaggleGame] = []
        for season in DATASETS:
            try:
                games.extend(self.fetch_season(season))
            except Exception as exc:  # noqa: BLE001
                logger.warning("kaggle %s failed: %s", season, exc)
        return games

    def poll(self) -> dict[str, int]:
        """调度器接口。"""
        games = self.fetch_all()
        return {"games": len(games)}
