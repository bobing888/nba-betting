"""Walk-forward 回测 —— 按时间推进的滚动训练/验证。

## 为什么绝不能随机切分

随机切分会让「用未来数据预测过去」：
训练集里有 2026-03 的比赛，验证集里有 2025-11 的比赛。
模型学到的是「未来长什么样」，回测指标虚高 —— 但线上必然亏钱。

**随机切分出的漂亮数字是本项目最贵的自欺。**

所以本模块只有一种切法：按时间。

## 折（Fold）语义

每一折是一个**时间窗口**，不是一组随机索引：

```
|<----- 训练窗口 ----->|<- 验证窗口 ->|
                      ^ 严格边界，不重叠
```

- **扩张窗口**（expanding）：第 k 折的训练集 = 前 k-1 折训练集 + 之前的验证集。
  训练起点固定不动，终点随时间推进。
  理由：早期数据没有理由丢掉 —— NBA 球队风格变化慢，
  老数据依然是有效信息。

- **不重叠验证**：验证窗口互相不重叠，且**每折的验证集都严格晚于该折训练集**。
  这条不变量由 `make_expanding_folds` 保证，并在 `run_walk_forward` 里
  用 `assert_no_future_leakage` **实测**一遍 —— 不信任构造函数的正确性，
  在真实数据上验。

## 与 `models_ml.totals_model.walk_forward_split` 的关系

两者并存，语义不同：

| | `totals_model.walk_forward_split` | 本模块 `make_expanding_folds` |
|---|---|---|
| 返回 | `[(train_idx, test_idx)]` 索引对 | `Fold` 数据类（起止日期） |
| 用途 | 直接喂给 sklearn `train_test_split` | 折级报告、按窗口聚合 |
| 切法 | 同样是按日期边界 | 同样是按日期边界 |

本模块**复用了前者的「按整日切分」原则**，但产出自己的 `Fold` 类型，
因为回测报告需要「这一折训练了哪段时间、验证了哪段时间」。

## 真实回测怎么跑

`run_walk_forward` 接受一个数据库连接、一个特征函数、一个模型工厂，
按折训练并把每折的 out-of-sample 预测汇总成 `BacktestResult`。

关键点：**每折都用当时可得的数据训练**（`as_of_filter` 守卫），
验证集只用来「事后评分」，绝不回流到训练。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Optional

import numpy as np

from backend.backtest.asof import assert_no_future_leakage
from backend.backtest.metrics import (
    BetResult,
    brier_score,
    calibration_error,
    clv,
    log_loss,
    max_drawdown,
    mean_clv,
    roi,
    win_rate,
)


@dataclass(frozen=True)
class Fold:
    """一折的时间窗口。

    Attributes:
        fold_index: 折序号（从 0 开始）。
        train_start: 训练窗口起始日期（含）。
        train_end: 训练窗口结束日期（含）。
        valid_start: 验证窗口起始日期（含）。
        valid_end: 验证窗口结束日期（含）。

    不变量：`train_end < valid_start`（严格小于）。
    """

    fold_index: int
    train_start: date
    train_end: date
    valid_start: date
    valid_end: date

    def contains_train(self, day: date) -> bool:
        """日期是否落在训练窗口内。"""
        return self.train_start <= day <= self.train_end

    def contains_valid(self, day: date) -> bool:
        """日期是否落在验证窗口内。"""
        return self.valid_start <= day <= self.valid_end

    def as_dict(self) -> dict[str, Any]:
        """转成可序列化字典（便于落库/报告）。"""
        return {
            "fold_index": self.fold_index,
            "train_start": self.train_start.isoformat(),
            "train_end": self.train_end.isoformat(),
            "valid_start": self.valid_start.isoformat(),
            "valid_end": self.valid_end.isoformat(),
        }


@dataclass(frozen=True)
class FoldResult:
    """一折的回测结果。

    只包含**验证集**上的 out-of-sample 预测 ——
    训练集上的指标没有意义（模型见过那些数据）。
    """

    fold: Fold
    n_train: int
    n_valid: int
    brier: float
    log_loss: float
    mean_clv: float
    calibration_error: float
    roi: float
    win_rate: float
    max_drawdown: float
    bets: list[BetResult] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """转成可序列化字典。"""
        return {
            "fold_index": self.fold.fold_index,
            "train_start": self.fold.train_start.isoformat(),
            "train_end": self.fold.train_end.isoformat(),
            "valid_start": self.fold.valid_start.isoformat(),
            "valid_end": self.fold.valid_end.isoformat(),
            "n_train": self.n_train,
            "n_valid": self.n_valid,
            "brier": self.brier,
            "log_loss": self.log_loss,
            "mean_clv": self.mean_clv,
            "calibration_error": self.calibration_error,
            "roi": self.roi,
            "win_rate": self.win_rate,
            "max_drawdown": self.max_drawdown,
        }


@dataclass(frozen=True)
class BacktestResult:
    """整个 walk-forward 回测的汇总。

    ## 怎么读

    - `brier` / `log_loss` —— 概率预测质量（越小越好）
    - `mean_clv` —— **核心数字**。> 0 说明模型比收盘市场准。
    - `roi` —— 投注回报。样本量小的时候噪声极大，不要单独下结论。
    - `max_drawdown` —— 最坏连续亏损。
    """

    folds: list[FoldResult] = field(default_factory=list)
    n_samples: int = 0
    brier: float = 0.0
    log_loss: float = 0.0
    mean_clv: float = 0.0
    calibration_error: float = 0.0
    roi: float = 0.0
    win_rate: float = 0.0
    max_drawdown: float = 0.0
    bets: list[BetResult] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        """转成可序列化字典。"""
        return {
            "n_folds": len(self.folds),
            "n_samples": self.n_samples,
            "brier": self.brier,
            "log_loss": self.log_loss,
            "mean_clv": self.mean_clv,
            "calibration_error": self.calibration_error,
            "roi": self.roi,
            "win_rate": self.win_rate,
            "max_drawdown": self.max_drawdown,
            "folds": [f.as_dict() for f in self.folds],
        }

    def report(self) -> str:
        """人类可读的报告。

        刻意**不做任何美化** —— 难看也要照实写。
        """
        lines = [
            "=" * 56,
            "Walk-forward 回测报告",
            "=" * 56,
            f"折数: {len(self.folds)}    样本数: {self.n_samples}",
            "",
            f"Brier score:      {self.brier:.4f}   (越低越好；恒猜 0.5 = 0.2500)",
            f"Log loss:         {self.log_loss:.4f}   (越低越好)",
            f"Calibration err:  {self.calibration_error:.4f}   (0 = 完美校准)",
            f"平均 CLV:         {self.mean_clv:+.4f}   (核心指标；> 0 = 比收盘市场准)",
            f"ROI:              {self.roi:+.4f}   ({self.roi * 100:+.2f}%)",
            f"胜率:             {self.win_rate:.4f}",
            f"最大回撤:         {self.max_drawdown:.4f}   ({self.max_drawdown * 100:.2f}%)",
            "",
        ]
        if self.folds:
            lines.append("逐折明细:")
            lines.append(
                f"{'#':>2} {'训练起':>10} {'训练止':>10} {'验证起':>10} {'验证止':>10} "
                f"{'n':>4} {'CLV':>8} {'Brier':>7} {'ROI':>8}"
            )
            for f in self.folds:
                lines.append(
                    f"{f.fold.fold_index:>2} "
                    f"{str(f.fold.train_start):>10} {str(f.fold.train_end):>10} "
                    f"{str(f.fold.valid_start):>10} {str(f.fold.valid_end):>10} "
                    f"{f.n_valid:>4} {f.mean_clv:>+8.4f} {f.brier:>7.4f} {f.roi:>+8.4f}"
                )
        lines.append("=" * 56)
        return "\n".join(lines)


def make_expanding_folds(
    dates: Sequence[date],
    n_folds: int = 5,
    min_train_games: int = 200,
) -> list[Fold]:
    """构造扩张窗口的 walk-forward 折。

    ## 切法

    1. 按**日期**分组（不是按行）—— 同一天的比赛必须在同一侧。
       按行切会把同一天劈成两半，模型可能「见过」测试样本。
    2. 前若干个「日」累计到 `min_train_games` 条样本，作为初始训练窗口。
    3. 剩余的日子均分成 `n_folds` 个验证窗口。
    4. 第 k 折的训练集 = 初始训练窗口 + 之前所有验证窗口（**扩张**）。

    ## 为什么不按样本数均分验证窗口

    按「日」均分保证每折的时间跨度相近；
    NBA 赛季有全明星周末等长间歇，按样本数均分会让某折跨越 3 个月、
    另一折只跨 10 天，指标不可比。

    Args:
        dates: 每条样本的日期（不要求已排序）。
        n_folds: 折数。
        min_train_games: 最小训练样本数（按条算，不是按天）。

    Returns:
        Fold 列表（按时间递增）。样本不足时返回空列表。

    Raises:
        ValueError: `n_folds < 1` 或 `min_train_games < 1`。
    """
    if n_folds < 1:
        raise ValueError(f"n_folds must be >= 1, got {n_folds}")
    if min_train_games < 1:
        raise ValueError(f"min_train_games must be >= 1, got {min_train_games}")
    if not dates:
        return []

    # 按日期升序分组
    ordered = sorted(dates)
    groups: list[date] = []
    for day in ordered:
        if not groups or groups[-1] != day:
            groups.append(day)

    # 初始训练窗口：累计到 min_train_games 条样本为止的所有日
    counts: dict[date, int] = {}
    for day in ordered:
        counts[day] = counts.get(day, 0) + 1

    min_train_groups = 0
    running = 0
    for day in groups:
        running += counts[day]
        min_train_groups += 1
        if running >= min_train_games:
            break

    if min_train_groups <= 0 or min_train_groups >= len(groups):
        # 样本全部拿去训练都不够，或者没有可验证的数据 -> 无折可做
        return []

    remaining = len(groups) - min_train_groups
    if remaining < n_folds:
        n_folds = remaining
    if n_folds < 1:
        return []

    fold_size = remaining // n_folds
    if fold_size < 1:
        return []

    folds: list[Fold] = []
    for k in range(n_folds):
        valid_group_start = min_train_groups + k * fold_size
        valid_group_end = min(len(groups), valid_group_start + fold_size)
        if valid_group_start >= len(groups):
            break

        train_days = groups[:valid_group_start]
        valid_days = groups[valid_group_start:valid_group_end]
        if not train_days or not valid_days:
            continue

        fold = Fold(
            fold_index=k,
            train_start=train_days[0],
            train_end=train_days[-1],
            valid_start=valid_days[0],
            valid_end=valid_days[-1],
        )
        # 自检：训练窗口必须严格早于验证窗口
        if fold.train_end >= fold.valid_start:
            raise ValueError(
                f"fold {k} has overlapping windows: train_end={fold.train_end} "
                f">= valid_start={fold.valid_start}"
            )
        folds.append(fold)

    return folds


def run_walk_forward(
    db: Any,
    feature_fn: Callable[[Any], Any],
    model_factory: Callable[[], Any],
    n_folds: int = 5,
    min_train_games: int = 200,
    rows: Optional[Sequence[Any]] = None,
    min_edge: float = 0.0,
) -> BacktestResult:
    """跑完整的 walk-forward 回测。

    ## 流程

    ```
    for each fold:
        训练集 = 该折训练窗口内的所有行（as_of 守卫过滤）
        模型   = model_factory()  ->  fit(训练集)
        验证集 = 该折验证窗口内的所有行
        预测   = 模型.predict(验证集)
        记录   = 该折的 out-of-sample 指标
    汇总   = 全部折合并
    ```

    ## 关键不变量

    1. 验证集数据**绝不**回流到训练集 —— 每折都重新训练。
    2. 每折训练前用 `assert_no_future_leakage` 实测时间戳边界，
       不信任构造函数。
    3. 指标只在**验证集**上算（out-of-sample）。

    Args:
        db: 数据库连接（用于 `as_of_filter` 之外的可选扩展）。
        feature_fn: 特征函数，入参是行，返回特征矩阵。
        model_factory: 模型工厂，无参调用返回**未训练**的模型，
            必须支持 `fit(X, y)` 和 `predict(X)`。
        n_folds: 折数。
        min_train_games: 最小训练样本数。
        rows: 待回测的行序列。每行需含 `game_date`（date）与
            `available_at`（aware datetime）。
        min_edge: 下注阈值 —— 只有模型概率比收盘 no-vig 概率高出
            `min_edge` 时才下注。0 表示全下注。

    Returns:
        BacktestResult。

    Raises:
        ValueError: rows 缺少必需字段，或没有可用的折。
    """
    if rows is None:
        rows = _load_rows(db)
    if not rows:
        raise ValueError("no rows to backtest")

    # 提取日期与时间戳
    game_dates: list[date] = []
    for row in rows:
        if not hasattr(row, "game_date"):
            raise ValueError(
                "row is missing 'game_date': walk-forward needs the game date "
                "to build temporal folds"
            )
        game_dates.append(row.game_date)

    folds = make_expanding_folds(
        game_dates, n_folds=n_folds, min_train_games=min_train_games
    )
    if not folds:
        raise ValueError(
            "not enough data to build any fold: "
            f"{len(rows)} rows, min_train_games={min_train_games}"
        )

    fold_results: list[FoldResult] = []
    all_bets: list[BetResult] = []
    all_y_true: list[int] = []
    all_y_prob: list[float] = []
    all_model_probs: list[float] = []
    all_closing_probs: list[float] = []
    equity: list[float] = []

    for fold in folds:
        train_rows = [r for r in rows if fold.contains_train(r.game_date)]
        valid_rows = [r for r in rows if fold.contains_valid(r.game_date)]

        if not train_rows or not valid_rows:
            continue

        # ★ 前视偏差实测守卫：不信任构造函数，实测时间戳
        assert_no_future_leakage(
            _max_available_at(train_rows),
            _min_available_at(valid_rows),
        )

        X_train, y_train = _prepare_xy(train_rows, feature_fn)
        model = model_factory()
        model.fit(X_train, y_train)

        X_valid, y_valid, closing_probs = _prepare_valid(valid_rows, feature_fn)
        probs = np.asarray(model.predict(X_valid), dtype=np.float64).reshape(-1)

        if len(probs) != len(y_valid):
            raise ValueError(
                f"predict returned {len(probs)} values but valid set has "
                f"{len(y_valid)} samples"
            )

        fold_bets: list[BetResult] = []
        for i in range(len(y_valid)):
            p = float(probs[i])
            y = int(y_valid[i])
            closing = closing_probs[i]
            all_y_true.append(y)
            all_y_prob.append(p)
            if closing is not None:
                all_model_probs.append(p)
                all_closing_probs.append(closing)

            # 只在模型比市场更准（且超过阈值）时下注
            if closing is None or clv(p, closing) <= min_edge:
                continue
            odds = _decimal_odds_for(closing)
            if odds is None:
                continue
            won = y == 1
            fold_bets.append(
                BetResult(
                    won=won,
                    odds=odds,
                    model_prob=p,
                    closing_prob=closing,
                )
            )

        # 权益曲线（按验证集顺序累计）—— 用于最大回撤
        running = 1.0
        equity.append(running)
        for bet in fold_bets:
            running += bet.profit / max(len(fold_bets), 1)
            equity.append(running)

        fold_results.append(
            FoldResult(
                fold=fold,
                n_train=len(train_rows),
                n_valid=len(valid_rows),
                brier=brier_score(np.asarray(y_valid), probs),
                log_loss=log_loss(np.asarray(y_valid), probs),
                mean_clv=(
                    mean_clv(
                        [b.model_prob for b in fold_bets if b.model_prob is not None],
                        [b.closing_prob for b in fold_bets if b.closing_prob is not None],
                    )
                    if fold_bets
                    else 0.0
                ),
                calibration_error=calibration_error(np.asarray(y_valid), probs),
                roi=roi(fold_bets),
                win_rate=win_rate(fold_bets),
                max_drawdown=max_drawdown(equity),
                bets=fold_bets,
            )
        )
        all_bets.extend(fold_bets)

    if not fold_results:
        raise ValueError("no fold produced a usable result")

    y_true_arr = np.asarray(all_y_true, dtype=np.float64)
    y_prob_arr = np.asarray(all_y_prob, dtype=np.float64)

    return BacktestResult(
        folds=fold_results,
        n_samples=len(all_y_true),
        brier=brier_score(y_true_arr, y_prob_arr),
        log_loss=log_loss(y_true_arr, y_prob_arr),
        mean_clv=(
            mean_clv(all_model_probs, all_closing_probs)
            if all_model_probs
            else 0.0
        ),
        calibration_error=calibration_error(y_true_arr, y_prob_arr),
        roi=roi(all_bets),
        win_rate=win_rate(all_bets),
        max_drawdown=max_drawdown(equity),
        bets=all_bets,
    )


# ── 内部工具 ───────────────────────────────────────────────────


def _load_rows(db: Any) -> list[Any]:
    """从数据库加载待回测的行。

    期望表结构包含 `game_date` 和 `available_at`。
    具体表名可通过 `db.nba_backtest_rows` 属性覆盖（测试用）。
    """
    rows = getattr(db, "nba_backtest_rows", None)
    if rows is not None:
        return list(rows)
    raise ValueError(
        "db does not expose 'nba_backtest_rows': provide rows explicitly via "
        "the rows= argument"
    )


def _max_available_at(rows: Sequence[Any]) -> Any:
    """训练集的最大 available_at。"""
    from backend.backtest.asof import max_timestamp

    return max_timestamp(rows)


def _min_available_at(rows: Sequence[Any]) -> Any:
    """验证集的最小 available_at。"""
    from backend.backtest.asof import min_timestamp

    return min_timestamp(rows)


def _prepare_xy(
    rows: Sequence[Any],
    feature_fn: Callable[[Any], Any],
) -> tuple[np.ndarray, np.ndarray]:
    """构建训练矩阵和标签。

    标签口径：`target_result == "over"` -> 1，`"under"` -> 0。
    """
    X = feature_fn(list(rows))
    X_arr = np.asarray(X, dtype=np.float64)
    if X_arr.ndim == 1:
        X_arr = X_arr.reshape(1, -1)

    labels: list[int] = []
    for row in rows:
        result = getattr(row, "target_result", None)
        if result == "over":
            labels.append(1)
        elif result == "under":
            labels.append(0)
        else:
            raise ValueError(
                f"row {getattr(row, 'game_id', '?')} has no target_result "
                f"(got {result!r}); walk-forward needs labelled validation data"
            )
    return X_arr, np.asarray(labels, dtype=np.float64)


def _prepare_valid(
    rows: Sequence[Any],
    feature_fn: Callable[[Any], Any],
) -> tuple[np.ndarray, np.ndarray, list[Optional[float]]]:
    """构建验证矩阵、标签和收盘 no-vig 概率。"""
    X = feature_fn(list(rows))
    X_arr = np.asarray(X, dtype=np.float64)
    if X_arr.ndim == 1:
        X_arr = X_arr.reshape(1, -1)

    labels: list[int] = []
    closing: list[Optional[float]] = []
    for row in rows:
        result = getattr(row, "target_result", None)
        if result == "over":
            labels.append(1)
        elif result == "under":
            labels.append(0)
        else:
            raise ValueError(
                f"row {getattr(row, 'game_id', '?')} has no target_result "
                f"(got {result!r}); walk-forward needs labelled validation data"
            )
        closing.append(getattr(row, "close_over_prob", None))

    return X_arr, np.asarray(labels, dtype=np.float64), closing


def _decimal_odds_for(no_vig_prob: float) -> Optional[float]:
    """由 no-vig 概率反推「公平十进制赔率」。

    用于在没有真实赔率时估算 ROI。真实回测里应该优先用真实赔率 ——
    公平赔率**不含水**，所以算出来的 ROI 是乐观上界。
    """
    if no_vig_prob <= 0.0 or no_vig_prob >= 1.0:
        return None
    return 1.0 / no_vig_prob
