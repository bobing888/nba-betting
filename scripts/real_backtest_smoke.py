"""真实回测冒烟脚本 —— 用 Kaggle 2025-26 真实数据跑 walk-forward。

用法：
    cd /tmp/nba-wt-task13/CODE/nba-betting && \
        /usr/bin/python3 scripts/real_backtest_smoke.py > /tmp/t13-smoke.log 2>&1

## 目的

验证整条链路（数据 -> 特征 -> 训练 -> 预测 -> 指标）在真实数据上跑得通，
并给出**诚实的**数字 —— 难看也照实写。

## 数据口径

`tests/fixtures/kaggle_2025-26.zip`（1,315 场，含 close_total / close_over_prob /
total_result）。收盘线概率 `close_over_prob` 作为 CLV 的**市场基准**。

## 一个必须说清楚的口径限制

CLV 需要「模型下注时刻的概率」与「收盘概率」比较。
Kaggle 数据只有**收盘**快照 —— 没有开盘/下注时刻的快照。

所以这里算的是：
```
CLV = 模型在[收盘前用历史数据训练出的]概率 - 收盘 no-vig 概率
```
即「模型仅凭球队历史特征能否比收盘线更准」。
这**不是**完整的 CLV（真正的 CLV 要比「下注时刻的市场价」），但方向一致：
若这个数 <= 0，说明模型对「收盘线 vs 实际结果」没有增量信息。

## 模型选型

用**岭回归**而不是 LightGBM，原因：
1. 本脚本的目的是**验证回测框架**，不是证明模型有效性
2. 岭回归的闭式解没有随机性 —— 每次跑出来的数字完全一致，可复现
3. 透明：一眼能看懂系数，不会「黑箱输出无法解释」

模型学的是**概率残差**（不是总分残差）：
```
残差 = 实际 over/under 结果 - 收盘 no-vig over 概率
预测概率 = 收盘 no-vig 概率 + 预测残差
```
这样模型的输出天然锚定在市场共识上，只需要学「市场哪里错了」，
且**单位一致**（都是概率），不需要任何 CDF 近似。
"""

from __future__ import annotations

import csv
import io
import sys
import warnings
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.backtest.asof import assert_no_future_leakage  # noqa: E402
from backend.backtest.metrics import (  # noqa: E402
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
from backend.backtest.walk_forward import make_expanding_folds  # noqa: E402
from backend.features.builder import FEATURE_COLUMNS, build_training_set  # noqa: E402

FIXTURE = (
    Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "kaggle_2025-26.zip"
)


@dataclass
class SmokeRow:
    """回测用的一行。"""

    game_id: str
    game_date: date
    available_at: datetime
    target_result: str
    close_over_prob: float
    features: dict


class RidgeResidualModel:
    """岭回归：学「概率残差」。

    为什么学残差而不是原始标签：
    收盘线本身是**很强的预测器**（市场的信息已经在里面）。
    让模型从零学「over 的概率」，等于让它重新发现「大概五五开」，
    却丢掉最有信息量的输入。改成学残差后，模型只需学「市场哪里错了」。
    """

    def __init__(self, alpha: float = 10.0) -> None:
        self.alpha = alpha
        self.w: np.ndarray = np.zeros(0)
        self.col_means: np.ndarray = np.zeros(0)

    def _impute(self, X: np.ndarray) -> np.ndarray:
        """把 NaN 替换成列均值。

        为什么需要：赛季初的比赛没有「近 10 场」历史特征（全是 NaN）。
        不处理的话 Gram 矩阵含 NaN -> 系数全 NaN -> 整条链路产出 NaN。

        列均值用**训练集**的均值 —— 用全量会泄漏验证集信息。
        """
        if len(X) == 0:
            return X
        # 全 NaN 的列会触发 "Mean of empty slice" 警告 ——
        # numpy 的这类警告不走 errstate，要用 warnings 模块显式压制。
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            means = np.nanmean(X, axis=0)
        means = np.where(np.isnan(means), 0.0, means)
        out = X.copy()
        nan_mask = np.isnan(out)
        if nan_mask.any():
            out[nan_mask] = np.take(means, np.where(nan_mask)[1])
        return out

    def fit(self, X: np.ndarray, y: np.ndarray, base: np.ndarray) -> RidgeResidualModel:
        """训练：y 是 0/1 实际结果，base 是收盘 no-vig 概率。"""
        X_arr = np.asarray(X, dtype=np.float64)
        y_arr = np.asarray(y, dtype=np.float64)
        base_arr = np.asarray(base, dtype=np.float64)

        n_features = X_arr.shape[1]
        self.w = np.zeros(n_features)
        if len(y_arr) == 0:
            return self

        residual = y_arr - base_arr
        X_clean = self._impute(X_arr)
        # 岭回归闭式解：(X'X + alpha*I)^-1 X'y
        gram = X_clean.T @ X_clean + self.alpha * np.eye(n_features)
        self.w = np.linalg.solve(gram, X_clean.T @ residual)
        return self

    def predict(self, X: np.ndarray, base: np.ndarray) -> np.ndarray:
        """预测 over 概率 = 收盘概率 + 预测残差。"""
        X_clean = self._impute(np.asarray(X, dtype=np.float64))
        base_arr = np.asarray(base, dtype=np.float64)
        probs = base_arr + X_clean @ self.w
        # 概率必须落在 [eps, 1-eps] —— log loss 会用到
        return np.clip(probs, 0.001, 0.999)


MARKET_COLUMNS = {
    "close_total",
    "consensus_line",
    "market_p_over",
    "market_p_under",
    "market_prob_delta",
    "sharp_deviation",
    "n_books",
}


def history_columns_for() -> list[str]:
    """返回**不含市场收盘类**的特征列。

    为什么排除：模型如果看到 `close_total` / `market_p_over`，
    它就只是在「复述收盘线」—— CLV 必然接近 0，整个回测没有意义。

    模型应该看到的是「开盘线 + 球队历史」，收盘线只作为**基准**。
    """
    return [c for c in FEATURE_COLUMNS if c not in MARKET_COLUMNS]


def load_rows() -> tuple[list[SmokeRow], list[dict]]:
    """读 Kaggle fixture，返回回测行和原始比赛 dict。"""
    with zipfile.ZipFile(FIXTURE) as z:
        name = z.namelist()[0]
        raw = list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8"))))

    games: list[dict] = []
    rows: list[SmokeRow] = []

    for r in raw:
        try:
            game_date = date.fromisoformat(r["date_et"])
            home_score = int(r["home_score"])
            away_score = int(r["away_score"])
            close_total = float(r["close_total"])
            close_over_prob = float(r["close_over_prob"])
        except (ValueError, KeyError):
            continue

        if not (0.0 < close_over_prob < 1.0):
            continue

        game_id = r["game_id"]
        total = home_score + away_score
        result = "over" if total > close_total else "under"

        games.append(
            {
                "game_id": game_id,
                "game_date": game_date,
                "home_team": r["home_team"],
                "away_team": r["away_team"],
                "home_score": home_score,
                "away_score": away_score,
                "close_total": close_total,
                "open_total": float(r["open_total"]) if r["open_total"] else None,
                "close_over_prob": close_over_prob,
                "overtime": (
                    r["overtime"].lower() == "true" if r.get("overtime") else False
                ),
            }
        )

        # available_at = 比赛日当天 23:59 UTC（收盘时刻之后）
        rows.append(
            SmokeRow(
                game_id=game_id,
                game_date=game_date,
                available_at=datetime(
                    game_date.year,
                    game_date.month,
                    game_date.day,
                    23,
                    59,
                    tzinfo=timezone.utc,
                ),
                target_result=result,
                close_over_prob=close_over_prob,
                features={},
            )
        )

    return rows, games


def main() -> None:
    rows, games = load_rows()
    print(f"原始行数: {len(rows)}")
    print(f"日期范围: {rows[0].game_date} .. {rows[-1].game_date}")

    training_set = build_training_set(games)
    print(f"训练集样本: {len(training_set)}  特征总数: {len(training_set.columns)}")

    for sample, row in zip(training_set.samples, rows):
        row.features = sample.features

    # 只用**不含收盘线**的历史型特征 —— 否则模型就是「复述收盘线」，
    # CLV 必然接近 0，整个回测失去意义。
    #
    # 这是**刻意的口径选择**，看报告时务必注意：
    # 模型看到的是「开盘线 + 球队历史」，收盘线只作为基准。
    history_columns = history_columns_for()
    print(
        f"历史型特征数（已排除市场收盘类 {len(MARKET_COLUMNS)} 个）: "
        f"{len(history_columns)}"
    )

    def feature_fn(rs):
        return np.asarray(
            [
                [r.features.get(c, float("nan")) for c in history_columns]
                for r in rs
            ],
            dtype=np.float64,
        )

    folds = make_expanding_folds(
        [r.game_date for r in rows], n_folds=5, min_train_games=200
    )
    print(f"\n折数: {len(folds)}")
    for f in folds:
        print(
            f"  fold {f.fold_index}: train {f.train_start}..{f.train_end} | "
            f"valid {f.valid_start}..{f.valid_end}"
        )

    all_y: list[int] = []
    all_p: list[float] = []
    all_base: list[float] = []
    all_bets: list[BetResult] = []
    equity = [1.0]
    fold_rows = []

    for fold in folds:
        train = [r for r in rows if fold.contains_train(r.game_date)]
        valid = [r for r in rows if fold.contains_valid(r.game_date)]
        if not train or not valid:
            continue

        # ★ 前视偏差实测守卫
        assert_no_future_leakage(
            max(r.available_at for r in train),
            min(r.available_at for r in valid),
        )

        X_tr = feature_fn(train)
        X_va = feature_fn(valid)
        base_tr = np.asarray([r.close_over_prob for r in train], dtype=np.float64)
        base_va = np.asarray([r.close_over_prob for r in valid], dtype=np.float64)
        y_tr = np.asarray(
            [1 if r.target_result == "over" else 0 for r in train], dtype=np.float64
        )
        y_va = np.asarray(
            [1 if r.target_result == "over" else 0 for r in valid], dtype=np.float64
        )

        model = RidgeResidualModel(alpha=10.0)
        model.fit(X_tr, y_tr, base_tr)
        probs = model.predict(X_va, base_va)

        fold_bets: list[BetResult] = []
        for i in range(len(y_va)):
            p = float(probs[i])
            y = int(y_va[i])
            c = float(base_va[i])
            all_y.append(y)
            all_p.append(p)
            all_base.append(c)
            if clv(p, c) <= 0.0:
                continue
            odds = 1.0 / c
            fold_bets.append(
                BetResult(won=(y == 1), odds=odds, model_prob=p, closing_prob=c)
            )

        running = 1.0
        equity.append(running)
        for b in fold_bets:
            running += b.profit / max(len(fold_bets), 1)
            equity.append(running)

        all_bets.extend(fold_bets)
        fold_rows.append(
            (
                fold,
                len(train),
                len(valid),
                brier_score(y_va, probs),
                log_loss(y_va, probs),
                fold_bets,
                probs,
                y_va,
            )
        )

    y_arr = np.asarray(all_y, dtype=np.float64)
    p_arr = np.asarray(all_p, dtype=np.float64)
    base_arr = np.asarray(all_base, dtype=np.float64)

    print("\n" + "=" * 62)
    print("真实回测结果（Kaggle 2025-26）")
    print("=" * 62)
    print(f"样本数: {len(y_arr)}")
    print("")
    print(f"{'指标':<22}{'模型':>14}{'市场基线':>14}")
    print("-" * 62)
    print(
        f"{'Brier score':<22}{brier_score(y_arr, p_arr):>14.4f}"
        f"{brier_score(y_arr, base_arr):>14.4f}"
    )
    print(
        f"{'Log loss':<22}{log_loss(y_arr, p_arr):>14.4f}"
        f"{log_loss(y_arr, base_arr):>14.4f}"
    )
    print(
        f"{'Calibration error':<22}{calibration_error(y_arr, p_arr):>14.4f}"
        f"{calibration_error(y_arr, base_arr):>14.4f}"
    )
    print("")

    if all_bets:
        bet_mp = [b.model_prob for b in all_bets]
        bet_cp = [b.closing_prob for b in all_bets]
        print(f"下注数（CLV > 0）: {len(all_bets)} / {len(all_y)}")
        print(f"平均 CLV (下注样本): {mean_clv(bet_mp, bet_cp):+.4f}")
    print(f"平均 CLV (全样本):   {mean_clv(all_p, all_base):+.4f}   <- 核心指标")
    print(f"ROI:      {roi(all_bets):+.4f} ({roi(all_bets) * 100:+.2f}%)")
    print(f"胜率:     {win_rate(all_bets):.4f}")
    print(f"最大回撤: {max_drawdown(equity):.4f} ({max_drawdown(equity) * 100:.2f}%)")

    print("\n逐折:")
    print(
        f"  {'fold':<6}{'n_train':>8}{'n_valid':>9}{'brier':>9}{'logloss':>10}"
        f"{'CLV':>9}{'ROI':>9}{'bets':>7}"
    )
    for fold, n_tr, n_va, b, ll, fb, _probs, _y_va in fold_rows:
        clv_fold = (
            mean_clv(
                [x.model_prob for x in fb if x.model_prob is not None],
                [x.closing_prob for x in fb if x.closing_prob is not None],
            )
            if fb
            else 0.0
        )
        print(
            f"  {fold.fold_index:<6}{n_tr:>8}{n_va:>9}{b:>9.4f}{ll:>10.4f}"
            f"{clv_fold:>+9.4f}{roi(fb):>+9.4f}{len(fb):>7}"
        )

    print("\n结论（诚实版）:")
    print(
        f"  市场基线 Brier {brier_score(y_arr, base_arr):.4f} -> "
        f"模型 Brier {brier_score(y_arr, p_arr):.4f}"
    )
    if brier_score(y_arr, p_arr) < brier_score(y_arr, base_arr):
        print("  模型在概率预测上**优于**收盘线基线。")
    else:
        print("  模型在概率预测上**不优于**收盘线基线（没有增量信息）。")

    avg_clv = mean_clv(all_p, all_base)
    print(f"  平均 CLV {avg_clv:+.4f}")
    if avg_clv > 0:
        print(
            "  ⚠️ CLV 为正，但**这不等于模型有价值** —— 还要看随机对照的显著性。\n"
            "     跑 `scripts/backtest_diagnostics.py` 验证：把训练标签打乱后，\n"
            "     如果随机对照的 CLV 也在 0 附近、且真实 CLV 落在其 95% 区间内，\n"
            "     则这个正值是**噪声**而非 edge。"
        )
    else:
        print("  CLV <= 0 —— 模型没有比收盘市场更准的价值。")


if __name__ == "__main__":
    main()
